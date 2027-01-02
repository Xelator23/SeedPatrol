"""Explicit per-indexer searches with verified, opt-in post-search imports."""

from collections import OrderedDict, defaultdict
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
from pathlib import Path, PurePosixPath
import secrets
import threading
import time

from . import library_tags, srrdb
from .clients import ClientError, RadarrClient
from .history import _SECRETS, _text, record_history, sanitize_candidate_verification, update_search_history
from .qui_batch import validate_batch_movie_ids
from .qui_search_client import MAX_RATE_RETRIES, QuiRateLimitError, QuiSearchClient
from .candidate_files import kind_of
from .series_scope import in_scope, pack_in_scope, validate_series_scope
from .series_search import SeriesSearch, episode_numbers
from .sonarr import SonarrClient
from .srrdb_repair import verified_replacement
from .scanner import _Cancelled, _check_cancel, _has_movie_file, _path_key, _radarr_file
from .torrent_meta import parse_torrent
from .torrent_verify import verify_candidate


logger = logging.getLogger(__name__)
MAX_CANDIDATES = 100
MAX_JOB_CANDIDATES = 1000
MAX_JOB_BYTES = 4 * 1024 * 1024
MAX_REF_BYTES = 4 * 1024 * 1024


def _now():
    return datetime.now(timezone.utc).isoformat()


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


class QuiSearchManager:
    PREVIEW_SECONDS = 300
    DOWNLOAD_SECONDS = 24 * 60 * 60
    _pin_movie_hash = False
    _history_title = 'Cross-Seed-Suche'
    _history_failure = 'Das Suchergebnis bleibt gespeichert. Die History konnte nicht geschrieben werden. Die Suche wurde angehalten.'

    def __init__(self, config, store, worker, imports=None):
        self.config, self.store, self.worker = config, store, worker
        self.imports = imports
        self._active_proof = None
        self.thread = None
        self._stop = threading.Event()
        self._preview = None
        self._refs = OrderedDict()
        self._load()

    def _scope(self, *, library_specific=True):
        scope = [self.config.qui_url.rstrip('/'), self.config.qui_instance_id]
        if library_specific and hasattr(self.store, 'active_instance'):
            for library in ('radarr', 'sonarr'):
                identity = self.store.active_instance(library)
                if identity != 'default':
                    scope.append([library, identity])
        return _digest(scope)

    def _binding(self):
        return _digest([self.config.qui_url, self.config.qui_api_key, self.config.qui_instance_id,
                        self.config.radarr_url, self.config.radarr_api_key, self.config.movie_root,
                        getattr(self.config, 'sonarr_url', ''), getattr(self.config, 'sonarr_api_key', ''),
                        getattr(self.config, 'series_root', '')])

    def _key(self, suffix):
        # Indexer mappings belong to Qui. Search receipts contain local Arr IDs.
        return 'qui_search_' + suffix + ':' + self._scope(library_specific=suffix != 'mappings')

    def _safe(self, value, maximum=240):
        return _text(value, maximum, [getattr(self.config, key, '') for key in _SECRETS])

    def _load(self):
        with self.store.lock:
            value = self.store._get(self._key('job'))
        self._job = value if isinstance(value, dict) and isinstance(value.get('movies'), list) else None
        if self._job and self._job.get('running'):
            self._job.update(running=False, status='interrupted',
                             error='Suche durch Neustart unterbrochen. Weitere Suchanfragen wurden nicht gestartet.')
            self._job.pop('series_progress', None)
            self._job.pop('series_phase', None)
            self._job.pop('rate_limit', None)
            for movie in self._job['movies']:
                if movie.get('status') in {'searching', 'checking'}:
                    movie.update(status='interrupted', complete=False,
                                 message='Suchergebnis nach Neustart nicht bestätigt.')
                    self._cancel_candidates(movie, 'Dateiprüfung durch Neustart unterbrochen.')
            self._job['verification_progress'] = None
            self._archive_pending_results()
            self._save()
        auto = self._job.get('auto_import') if self._job else None
        if isinstance(auto, dict) and auto.get('status') in {'armed', 'running'}:
            auto.update(status='cancelled', reason='Automatische Übernahme durch Neustart unterbrochen. Keine erneute Ausführung.')
            for movie in self._job['movies']:
                for candidate in movie.get('candidates', []):
                    if candidate.get('auto_import', {}).get('status') in {'pending', 'running'}:
                        candidate['auto_import'] = self._auto_outcome('cancelled', auto['reason'])
            self._save()

    def _save(self):
        self._job['updated_at'] = _now()
        if len(json.dumps(self._job, ensure_ascii=False, allow_nan=False).encode()) > MAX_JOB_BYTES:
            raise ClientError('Die Suchergebnisse überschreiten die begrenzte Speicherung.')
        with self.store.lock, self.store.db:
            self.store._put(self._key('job'), self._job)

    def reconfigure(self, config):
        with self.worker.lock:
            if self.worker.state.get('running') or self.thread and self.thread.is_alive():
                raise ClientError('Zuerst den laufenden Vorgang abschließen.')
            self.config = config
            self._preview = None
            self._active_proof = None
            self._refs.clear()
            self._load()

    def _configured(self):
        if (not self.config.qui_url or not self.config.qui_api_key
                or type(self.config.qui_instance_id) is not int or self.config.qui_instance_id <= 0):
            raise ClientError('Zuerst Qui-Adresse, API-Schlüssel und Zielinstanz konfigurieren.')

    @contextmanager
    def _reservation(self):
        with self.worker.lock:
            self._configured()
            if self.worker.state.get('running') or self.thread and self.thread.is_alive():
                raise ClientError('Es läuft bereits ein Vorgang. Bitte dessen Abschluss abwarten.')
            previous = deepcopy(self.worker.state)
            state = dict(running=True, kind='qui_search_prepare', phase='qui_search_prepare',
                         current=0, total=0, detail='Ausgewählte Tracker und Dateien werden geprüft.',
                         error=None, cancellable=False, cancel_requested=False)
            self.worker.state = state
        try:
            yield
        finally:
            with self.worker.lock:
                if self.worker.state is state:
                    self.worker.state = previous

    def _groups(self):
        groups = self.store.list_trackers()
        return {row['id']: row for row in groups if isinstance(row, dict)
                and isinstance(row.get('id'), str) and not row.get('ignored')}

    def _mappings(self):
        with self.store.lock:
            value = self.store._get(self._key('mappings'), {})
        if not isinstance(value, dict):
            return {}
        return {key: list(ids) for key, ids in value.items() if isinstance(key, str)
                and isinstance(ids, list) and ids and len(ids) <= 1000
                and all(type(identity) is int and identity > 0 for identity in ids)
                and len(set(ids)) == len(ids)}

    @staticmethod
    def _catalog(client):
        rows = client.indexers()
        if not isinstance(rows, list) or len(rows) > 1000:
            raise ClientError('Qui meldet keinen eindeutigen Indexer-Katalog.')
        result = {}
        for row in rows:
            if (not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] <= 0
                    or row['id'] in result or type(row.get('enabled')) is not bool):
                raise ClientError('Qui meldet keinen eindeutigen Indexer-Katalog.')
            result[row['id']] = deepcopy(row)
        return result

    def _public_indexers(self, catalog):
        return [dict(id=row['id'], name=self._safe(row.get('name')) or f"Indexer {row['id']}",
                     enabled=row['enabled']) for row in catalog.values()]

    def indexers(self):
        with self._reservation():
            client = QuiSearchClient(self.config)
            try:
                catalog = self._catalog(client)
                groups = self._groups()
                return dict(indexers=self._public_indexers(catalog),
                            mappings={key: ids for key, ids in self._mappings().items() if key in groups})
            finally:
                client.close()

    def save_mappings(self, mappings):
        if not isinstance(mappings, dict) or len(mappings) > 1000:
            raise ClientError('Tracker-Zuordnungen müssen ein begrenztes Objekt sein.')
        groups = self._groups()
        for key, ids in mappings.items():
            if (not isinstance(key, str) or key not in groups or not isinstance(ids, list)
                    or not 1 <= len(ids) <= 1000 or any(type(identity) is not int or identity <= 0 for identity in ids)
                    or len(set(ids)) != len(ids)):
                raise ClientError('Jedem bekannten aktiven Tracker eindeutige Indexer-Kennungen zuordnen.')
        with self._reservation():
            client = QuiSearchClient(self.config)
            try:
                catalog = self._catalog(client)
                if any(identity not in catalog or not catalog[identity]['enabled']
                       for ids in mappings.values() for identity in ids):
                    raise ClientError('Die Zuordnung enthält unbekannte oder deaktivierte Qui-Indexer.')
                with self.worker.lock, self.store.lock, self.store.db:
                    self.store._put(self._key('mappings'), deepcopy(mappings))
                    self._preview = None
                    self._refs.clear()
                return dict(indexers=self._public_indexers(catalog), mappings=deepcopy(mappings))
            finally:
                client.close()

    def _selection(self, movie_ids, tracker_ids, library='radarr', series_scope=None, episode_only=None, packs_only=False,
                   *, verified_pack=False):
        movie_ids = validate_batch_movie_ids(movie_ids)
        if series_scope is not None:
            series_scope = validate_series_scope(series_scope)
        if episode_only is None:
            episode_only = library == 'sonarr' and series_scope is None and len(movie_ids) == 1
        if (type(episode_only) is not bool or type(packs_only) is not bool
                or episode_only and (len(movie_ids) != 1 or series_scope or packs_only)
                or library != 'sonarr' and (series_scope or episode_only or packs_only)):
            raise ClientError('Ungültige Kombination von Bibliothek und Suchbereich.')
        if (not isinstance(tracker_ids, list) or not 1 <= len(tracker_ids) <= 1000
                or any(not isinstance(value, str) or not 1 <= len(value) <= 256 for value in tracker_ids)
                or len(set(tracker_ids)) != len(tracker_ids)):
            raise ClientError('Eine nichtleere, eindeutige Tracker-Auswahl ist erforderlich.')
        groups, mappings = self._groups(), self._mappings()
        if any(identity not in groups or identity not in mappings for identity in tracker_ids):
            raise ClientError('Für jeden ausgewählten aktiven Tracker zuerst die Qui-Indexer zuordnen.')
        if library == 'sonarr' and not self.config.public()['sonarr_configured']:
            raise ClientError('Sonarr ist nicht vollständig eingerichtet oder der Serienordner ist nicht erreichbar.')
        snapshot = self.store.snapshot(library) if library == 'sonarr' else self.store.snapshot()
        old = defaultdict(list)
        for row in (snapshot or {}).get('movies', []):
            if isinstance(row, dict) and type(row.get('id')) is int:
                old[row['id']].append(row)
        if any(len(old[identity]) != 1 or not old[identity][0].get('path') for identity in movie_ids):
            raise ClientError('Jede ausgewählte Videodatei muss eindeutig in der Auswertung vorhanden sein.')
        if series_scope:
            rows = [old[identity][0] for identity in movie_ids]
            valid = pack_in_scope(rows, series_scope) if verified_pack else all(in_scope(row, series_scope) for row in rows)
            if not valid:
                raise ClientError('Die Auswahl enthält Folgen außerhalb der gewählten Serie oder Staffel.')
        scanned = defaultdict(list)
        if library == 'sonarr' and not episode_only:
            shows = {old[identity][0]['series_id'] for identity in movie_ids}
            for entries in old.values():
                for row in entries:
                    if row.get('series_id') in shows:
                        scanned[row['series_id']].append({k: row.get(k) for k in
                            ('id', 'series_id', 'tvdb_id', 'season', 'episodes', 'path')})
        return dict(movie_ids=movie_ids, tracker_ids=list(tracker_ids), library=library,
                    series_scope=series_scope, episode_only=episode_only, packs_only=packs_only,
                    scanned_series=scanned,
                    groups=[deepcopy(groups[identity]) for identity in tracker_ids],
                    mappings={identity: mappings[identity] for identity in tracker_ids},
                    saved={identity: old[identity][0] for identity in movie_ids})

    def _movie(self, raw, saved):
        record, path = _radarr_file(raw)
        series = 'series_id' in saved
        if series and any(raw.get(k) != saved.get(k) for k in ('series_id', 'tvdb_id', 'season', 'episodes')):
            raise ClientError('Folgenzuordnung in Sonarr geändert. Bitte die Serien erneut scannen.')
        if (not _has_movie_file(raw, record) or not isinstance(path, str)
                or _path_key(path) != _path_key(saved['path'])):
            raise ClientError('Eine ausgewählte Datei fehlt oder wurde geändert. Zuerst normal scannen.')
        try:
            root = Path(self.config.series_root if series else self.config.movie_root).absolute()
            video = Path(path).absolute()
            if (not video.is_relative_to(root) or video == root or video.resolve(strict=True) != video
                    or not video.is_file()):
                raise ValueError()
            current = video.stat()
            if current.st_size <= 0:
                raise ValueError()
        except (OSError, ValueError, RuntimeError):
            raise ClientError('Eine ausgewählte Datei ist nicht sicher erreichbar.') from None
        evidence = [str(video), current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns, current.st_ctime_ns]
        return dict(raw=deepcopy(raw), saved=deepcopy(saved), evidence=evidence,
                    title=self._safe(raw.get('title') or saved.get('title') or f"Film {raw['id']}"))

    def _proof(self, selection, client, *, cancel=None):
        catalog = self._catalog(client)
        if cancel is not None:
            _check_cancel(cancel)
        ids = list(dict.fromkeys(identity for group in selection['tracker_ids'] for identity in selection['mappings'][group]))
        if any(identity not in catalog or not catalog[identity]['enabled'] for identity in ids):
            raise ClientError('Ein zugeordneter Qui-Indexer fehlt oder wurde deaktiviert.')
        selected = {identity: catalog[identity] for identity in ids}
        series = selection['library'] == 'sonarr'
        source = SonarrClient(self.config) if series else RadarrClient(self.config)
        try:
            if series:
                # Fetch each selected series once. No unrelated Sonarr directories are searched.
                shows = dict.fromkeys(row['series_id'] for row in selection['saved'].values())
                library = []
                for show in shows:
                    if cancel is not None:
                        _check_cancel(cancel)
                    library.extend(source.series_files(show))
            else:
                library = source.movies()
        finally:
            source.close()
        live = defaultdict(list)
        for row in library:
            if isinstance(row, dict) and type(row.get('id')) is int:
                live[row['id']].append(row)
        movies = []
        for identity in selection['movie_ids']:
            if cancel is not None:
                _check_cancel(cancel)
            if len(live[identity]) != 1:
                raise ClientError('Eine ausgewählte Datei ist nicht mehr eindeutig in der Bibliothek vorhanden.')
            movies.append(self._movie(live[identity][0], selection['saved'][identity]))
        claims = dict(binding=self._binding(), library=selection['library'], trackers=selection['groups'], mappings=selection['mappings'],
                      series_scope=selection['series_scope'], episode_only=selection['episode_only'], packs_only=selection['packs_only'],
                      skip_pack_seasons=selection.get('skip_pack_seasons', []),
                      indexers=selected, movies=[dict(id=row['raw']['id'], evidence=row['evidence'],
                          query={key: row['raw'].get(key) for key in ('title', 'originalTitle', 'year', 'imdbId', 'tmdbId',
                                                                   'series_id', 'series_title', 'series_title_de',
                                                                   'tvdb_id', 'season', 'episodes')})
                          for row in movies])
        return dict(selection=selection, indexers=selected, movies=movies, digest=_digest(claims))

    @staticmethod
    def _indexer_binding(proof):
        selection = proof['selection']
        return _digest([selection['groups'], selection['mappings'], proof['indexers']])

    def _prepare_search(self, selection, retry_job_id):
        # A retry is a fresh, smaller search. Never inherit download references
        # or automatic import permission from the previous receipt.
        if retry_job_id is not None:
            job = self._job or {}
            remaining = [row for row in job.get('movies', []) if row.get('complete') is False]
            if (not retry_job_id or job.get('job_id') != retry_job_id or job.get('running') is not False
                    or job.get('_binding') != self._binding() or job.get('library') != selection['library']
                    or [row['movie_id'] for row in remaining] != selection['movie_ids']
                    or [row['id'] for row in job.get('trackers', [])] != selection['tracker_ids']
                    or job.get('series_scope') != selection['series_scope']
                    or job.get('episode_only', False) != selection['episode_only']
                    or job.get('packs_only', False) != selection['packs_only']):
                raise ClientError('Suchauftrag, offene Dateien oder Tracker haben sich geändert. Ergebnisse neu laden.')
            if selection['library'] == 'sonarr' and not selection['packs_only']:
                seasons, need_pack = set(), set()
                for row in remaining:
                    saved = selection['saved'][row['movie_id']]
                    key = saved['series_id'], saved['season']
                    if key != (row.get('series_id'), row.get('season')):
                        raise ClientError('Die Staffelzuordnung hat sich geändert. Bitte eine neue Suche starten.')
                    seasons.add(key)
                    # Older receipts recorded the failed phase only in the notice.
                    if not (job.get('retry_episodes_only') or row.get('incomplete_kinds') == ['episode'] or (
                            'incomplete_kinds' not in row and row.get('message', '').startswith('Einzelfolge · '))):
                        need_pack.add(key)
                selection['skip_pack_seasons'] = sorted(seasons - need_pack)
                selection['retry_episodes_only'] = not need_pack
        client = QuiSearchClient(self.config)
        try:
            proof = self._proof(selection, client)
        finally:
            client.close()
        if retry_job_id is not None:
            indexers = [{key: row[key] for key in ('id', 'name')} for row in self._public_indexers(proof['indexers'])]
            if (job.get('indexers') != indexers or
                    '_indexer_binding' in job and job['_indexer_binding'] != self._indexer_binding(proof)):
                raise ClientError('Die Qui-Zuordnung hat sich geändert. Bitte eine neue Suche starten.')
        return proof

    def preview(self, movie_ids, tracker_ids, library='radarr', *, series_scope=None, episode_only=None,
                packs_only=False, retry_job_id=None):
        selection = self._selection(movie_ids, tracker_ids, library, series_scope, episode_only, packs_only)
        with self._reservation():
            proof = self._prepare_search(selection, retry_job_id)
            now = time.time()
            preview = dict(preview_id=secrets.token_urlsafe(24), mode='search', library=library,
                movie_ids=list(selection['movie_ids']), movies=[dict(id=row['raw']['id'], title=row['title']) for row in proof['movies']],
                trackers=[dict(id=row['id'], name=self._safe(row.get('name') or row['id'])) for row in selection['groups']],
                indexers=[{key: row[key] for key in ('id', 'name')} for row in self._public_indexers(proof['indexers'])],
                total=len(proof['movies']), expires_at=datetime.fromtimestamp(now + self.PREVIEW_SECONDS, timezone.utc).isoformat(),
                warnings=['Es werden ausschließlich die ausgewählten Tracker über ihre zugeordneten Qui-Indexer durchsucht.',
                          'Die Suche prüft die verfügbaren Torrent-Dateien gegen deine vorhandenen Dateien.',
                          'Für die Übernahme bestätigst du einen Importplan oder aktivierst den automatischen Import für diese Suche.',
                          'Nach einem Neustart wird keine Suche automatisch fortgesetzt. Downloadfreigaben gelten höchstens 24 Stunden; vor dem Import wird die Zuordnung erneut geprüft.'])
            if retry_job_id is not None:
                preview['retry_job_id'] = retry_job_id
            if library == 'sonarr':
                preview.update(episode_only=selection['episode_only'], series_scope=selection['series_scope'])
                if selection['packs_only']:
                    preview['packs_only'] = True
            with self.worker.lock:
                self._preview = dict(public=preview, proof=proof, expires=time.monotonic() + self.PREVIEW_SECONDS)
            return deepcopy(preview)

    def _prune_refs(self):
        now = time.monotonic()
        self._refs = OrderedDict((key, value) for key, value in self._refs.items() if value['expires'] > now)

    def status(self):
        with self.worker.lock:
            self._prune_refs()
            if not self._job:
                return dict(job_id=None, mode='search', running=False, status='idle', current=0, total=0,
                            movies=[], trackers=[], indexers=[], error=None)
            result = {key: deepcopy(value) for key, value in self._job.items() if not key.startswith('_')}
            if result.get('srrdb_action', {}).get('status') == 'running':
                result.update(running=True, stop_requested=self._stop.is_set())
            for movie in result['movies']:
                for candidate in movie['candidates']:
                    ref = self._refs.get(candidate['id'])
                    candidate['import_available'] = bool(ref and (
                        result.get('library') != 'sonarr' or ref.get('verified_hash')))
                    if ref and ref.get('nfo_signature') and candidate.get('verification', {}).get('nfo_conflict'):
                        candidate['srrdb_available'] = True
            return result

    def _worker_state(self):
        job = self._job
        auto = job.get('auto_import') or {}
        if job['running'] and auto.get('status') == 'running':
            self.worker.state = dict(running=True, library=job.get('library', 'radarr'), kind='qui_search', phase='qui_auto_import',
                current=auto.get('current', 0), total=auto.get('total', 0),
                detail=auto.get('reason') or 'Bestätigte Treffer werden erneut geprüft und übernommen.',
                error=None, cancellable=auto.get('cancellable', True), cancel_requested=self._stop.is_set(),
                movie_id=auto.get('movie_id'), movie_title=auto.get('movie_title'),
                bytes_done=auto.get('bytes_done', 0), bytes_total=auto.get('bytes_total', 0))
            return
        current = next((row for row in job['movies'] if row['status'] in {'searching', 'checking'}), None)
        progress = job.get('verification_progress') or {}
        checking = bool(job['running'] and current and current['status'] == 'checking')
        self.worker.state = dict(running=job['running'], library=job.get('library', 'radarr'),
            kind='qui_search', phase='qui_verify' if checking else 'qui_search',
            current=job['current'], total=job['total'], detail=(
                f"Kandidat {progress.get('current', 0)} / {progress.get('total', 0)} wird anhand der vorhandenen Dateien geprüft."
                if checking else 'Ausgewählte Tracker werden durchsucht.' if job['running'] else 'Tracker-Suche beendet.'),
            error=job.get('error'), cancellable=job['running'], cancel_requested=self._stop.is_set(),
            movie_id=current['movie_id'] if current else None, movie_title=current['title'] if current else None,
            bytes_done=progress.get('bytes_done', 0), bytes_total=progress.get('bytes_total', 0))
        if job['running'] and job.get('series_progress'):
            self.worker.state['series_progress'] = dict(job['series_progress'])
        if job.get('rate_limit'):
            self.worker.state['detail'] = self._limit_detail()

    def _limit_detail(self):
        seconds = self._job['rate_limit']['delay']
        return f'Qui-Suchlimit erreicht. Die Suche pausiert für {seconds} s und läuft dann automatisch weiter.'

    def _wait_for_limit(self, retry_after, attempt):
        delay = max(1, retry_after) if retry_after is not None else 30 * 2 ** (attempt - 1)
        with self.worker.lock:
            _check_cancel(self._stop)
            self._job['rate_limit'] = dict(attempt=attempt, maximum=MAX_RATE_RETRIES, delay=delay,
                retry_at=datetime.fromtimestamp(time.time() + delay, timezone.utc).isoformat())
            self._worker_state()
        try:
            # Keep status and cancellation available throughout the pause.
            self._stop.wait(delay)
            _check_cancel(self._stop)
        finally:
            with self.worker.lock:
                self._job.pop('rate_limit', None)
                self._worker_state()

    def _new_job(self, proof):
        selection = proof['selection']
        job = dict(job_id=secrets.token_urlsafe(24), mode='search', running=True, status='running',
            library=selection['library'], current=0, total=len(proof['movies']), error=None,
            verification_progress=None, created_at=_now(), updated_at=_now(), _binding=self._binding(),
            _indexer_binding=self._indexer_binding(proof),
            movies=[dict(movie_id=row['raw']['id'], title=row['title'], status='pending', complete=False,
                         message='Noch nicht durchsucht.', candidates=[]) for row in proof['movies']])
        if selection['library'] == 'sonarr':
            job.update(episode_only=selection['episode_only'], series_scope=selection['series_scope'])
            if selection['packs_only']:
                job['packs_only'] = True
            if selection.get('retry_episodes_only'):
                job['retry_episodes_only'] = True
            if selection['episode_only'] or selection.get('retry_episodes_only'):
                total = sum(len(episode_numbers(row['raw'])) for row in proof['movies'])
                job['series_progress'] = dict(kind='episode', current=0, total=total)
            else:
                total = len({(row['raw']['series_id'], row['raw']['season']) for row in proof['movies']})
                total -= len(selection.get('skip_pack_seasons', []))
                job['series_progress'] = dict(kind='pack', current=0, total=total)
            for movie, planned in zip(job['movies'], proof['movies']):
                row = planned['raw']
                movie.update(series_id=row['series_id'], series_title=self._safe(row['series_title']),
                             season=row['season'], episode_numbers=[ep['number'] for ep in row['episodes']])
        return job

    def start(self, preview_id):
        with self.worker.lock:
            if self._job and self._job.get('_preview_id') == preview_id:
                return self.status()
            preview = self._preview
            if (not isinstance(preview_id, str) or not preview or time.monotonic() >= preview['expires']
                    or not hmac.compare_digest(preview['public']['preview_id'].encode(), preview_id.encode())):
                raise ClientError('Suchvorschau abgelaufen. Auswahl und Tracker erneut prüfen.')
            public = deepcopy(preview['public'])
        selection = self._selection(public['movie_ids'], [row['id'] for row in public['trackers']], public['library'],
                                    public.get('series_scope'), public.get('episode_only'), public.get('packs_only', False))
        with self._reservation():
            proof = self._prepare_search(selection, public.get('retry_job_id'))
            if proof['digest'] != preview['proof']['digest']:
                raise ClientError('Dateien, Zuordnungen oder Qui-Indexer wurden geändert. Eine neue Vorschau bestätigen.')
            with self.worker.lock:
                previous = self._job
                self._job = self._new_job(proof)
                self._job.update(_preview_id=preview_id, trackers=public['trackers'], indexers=public['indexers'])
                try:
                    self._save()  # A durable receipt always precedes the first search.
                except Exception:
                    self._job = previous
                    raise
                self._preview = None
                self._active_proof = proof
                self._refs.clear()
                self._stop.clear()
                self._worker_state()
                self.thread = threading.Thread(target=self._run, args=(proof,), daemon=True, name='linkcheck-qui-search')
                self.worker.thread = self.thread
                try:
                    self.thread.start()
                except Exception:
                    self.thread = None
                    self.worker.thread = None
                    self._job.update(running=False, status='failed', error='Der Suchworker konnte nicht gestartet werden. Keine Suche wurde gesendet.')
                    self._job.pop('series_progress', None)
                    try:
                        self._save()
                    finally:
                        self._worker_state()
                    raise ClientError(self._job['error']) from None
                return self.status()

    @staticmethod
    def _path_claim(result):
        if (not isinstance(result, dict) or result.get('source') not in {'category', 'qui_tracker'}
                or not isinstance(result.get('save_path'), str) or not result['save_path']):
            return None
        return {key: result.get(key) for key in ('source', 'save_path', 'category', 'tracker_name', 'connection_id')}

    def _auto_outcome(self, status, reason=''):
        return dict(status=status, reason=self._safe(reason, 600), checked_at=_now())

    def _auto_rules(self, proof, category, tags, connection_id):
        options = self.imports.options()
        if (options.get('import_preferences', {}).get('connection_id') != connection_id
                or category not in {row['name'] for row in options.get('categories', [])}
                or set(tags) - set(options.get('tags', []))):
            raise ClientError('Kategorie, Tags oder Torrent-Verbindung sind nicht mehr aktuell. Optionen neu laden.')
        client = QuiSearchClient(self.config)
        try:
            self._unchanged_indexers(proof, client)
            rules = {}
            for group in proof['selection']['groups']:
                try:
                    rule = self.imports.path_suggestion(category, connection_id, groups=[group])
                    rules[group['id']] = self._path_claim(rule)
                except ClientError:
                    rules[group['id']] = None
        finally:
            client.close()
        return rules

    def _arm_imports(self, requested, rules, binding):
        self._job.update(auto_import=dict(enabled=True, status='armed', **requested,
            current=0, total=0, added=0, already_exists=0, skipped=0, failed=0, needs_review=0,
            reason=('Nach der vollständigen Suche werden bestätigte Pakete zuerst übernommen, dann noch fehlende Einzelfolgen.'
                    if self._job['library'] == 'sonarr' and not self._job.get('episode_only') and not self._job.get('packs_only')
                    else 'Nach vollständigem Suchabschluss werden ausschließlich bestätigte Kandidaten übernommen.'),
            unresolved_trackers=sum(rule is None for rule in rules.values())),
            _auto_rules=rules, _auto_binding=binding, _auto_attempts={}, _auto_successes=[], _auto_blocked_movies={})

    def configure_auto_import(self, job_id, category, tags, connection_id):
        if (not isinstance(job_id, str) or not job_id or not isinstance(category, str) or not 1 <= len(category) <= 255
                or any(ord(char) < 32 or ord(char) == 127 for char in category)
                or not isinstance(tags, list) or len(tags) > 100
                or any(not isinstance(tag, str) or not 1 <= len(tag) <= 128 or ',' in tag
                       or any(ord(char) < 32 or ord(char) == 127 for char in tag) for tag in tags)
                or len(set(tags)) != len(tags) or not isinstance(connection_id, str)
                or len(connection_id) != 64 or any(char not in '0123456789abcdef' for char in connection_id)):
            raise ClientError('Einen Suchauftrag, eine Kategorie und eindeutige Tags der aktuellen Verbindung auswählen.')
        with self.worker.lock:
            if self.imports is None or not self._job or self._job['job_id'] != job_id:
                raise ClientError('Für diesen Suchauftrag ist keine automatische Übernahme verfügbar.')
            tags = library_tags.import_tags(self.worker, self._job['library'], tags)
            requested = dict(category=category, tags=list(tags), connection_id=connection_id)
            old = self._job.get('auto_import')
            if isinstance(old, dict) and old.get('enabled'):
                if all(old.get(key) == value for key, value in requested.items()):
                    return self.status()  # Never re-arm or repeat an old attempt.
                raise ClientError('Die Übernahmeoptionen dieses Suchauftrags sind bereits festgelegt.')
            proof, config = self._active_proof, self.config
            if (proof is None or self._job.get('_binding') != self._binding()
                    or proof['selection']['library'] != self._job.get('library')):
                raise ClientError('Die Suchfreigabe ist nicht mehr aktuell. Eine neue Suche starten.')
            if self._job['running']:
                if self._job['status'] != 'running' or self.worker.state.get('kind') != 'qui_search':
                    raise ClientError('Dieser Suchauftrag wird bereits beendet oder verarbeitet.')
            elif (self._job['status'] != 'completed' or not all(row['complete'] for row in self._job['movies'])
                    or self.worker.state.get('running') or self.thread and self.thread.is_alive()):
                raise ClientError('Nur eine vollständig abgeschlossene Suche ohne laufenden Vorgang kann automatisch übernommen werden.')
            if not self._job['running'] and not any(
                    candidate.get('verification', {}).get('status') == 'matched'
                    and candidate['verification'].get('film_complete') is True
                    and candidate['id'] in self._refs and self._refs[candidate['id']]['expires'] > time.monotonic()
                    and (self._job['library'] != 'sonarr' or self._refs[candidate['id']].get('verified_hash'))
                    for movie in self._job['movies'] for candidate in movie['candidates']):
                raise ClientError('Keine bestätigten Kandidaten mit aktueller Downloadfreigabe vorhanden. Eine neue Suche starten.')
            binding = self.imports._binding()
        rules = self._auto_rules(proof, category, tags, connection_id)
        with self.worker.lock:
            if (self.config is not config or self._active_proof is not proof or not self._job
                    or self._job['job_id'] != job_id or self._job.get('_binding') != self._binding()
                    or binding != self.imports._binding()):
                raise ClientError('Suchauftrag oder Torrent-Verbindung wurde während der Freigabe geändert.')
            if self._job.get('auto_import', {}).get('enabled'):
                old = self._job['auto_import']
                if all(old.get(key) == value for key, value in requested.items()):
                    return self.status()
                raise ClientError('Die Übernahmeoptionen dieses Suchauftrags sind bereits festgelegt.')
            running = self._job['running']
            if ((running and (self._job['status'] != 'running' or self._stop.is_set()))
                    or (not running and (self._job['status'] != 'completed' or not all(row['complete'] for row in self._job['movies'])
                        or self.worker.state.get('running') or self.thread and self.thread.is_alive()))):
                raise ClientError('Die Suche ist nicht mehr für diese Freigabe verfügbar.')
            self.store.set_import_preferences(connection_id, category)
            previous = deepcopy(self._job)
            self._arm_imports(requested, rules, binding)
            try:
                self._save()
            except Exception:
                self._job = previous
                raise
            if not running:
                self._stop.clear()
                self._job['running'] = True
                self._job['auto_import']['status'] = 'running'
                try:
                    self._save()
                    self._worker_state()
                    self.thread = threading.Thread(target=self._run_auto_only, args=(proof,), daemon=True,
                                                   name='linkcheck-auto-import')
                    self.worker.thread = self.thread
                    self.thread.start()
                except Exception:
                    self.thread = None
                    self.worker.thread = None
                    self._job['running'] = False
                    self._job['auto_import'].update(status='blocked', reason='Der Importworker konnte nicht sicher gestartet werden. Keine automatische Wiederholung.')
                    try:
                        self._save()
                    except Exception:
                        pass  # The persisted armed intent is never resumed after restart.
                    finally:
                        self._worker_state()
                    raise ClientError(self._job['auto_import']['reason']) from None
            return self.status()

    def _assert_auto(self, job_id, proof):
        with self.worker.lock:
            if (not self._job or self._job['job_id'] != job_id or self._active_proof is not proof
                    or self._job.get('_binding') != self._binding()
                    or self._job.get('_auto_binding') != self.imports._binding()):
                raise ClientError('Suchauftrag oder Zielverbindung ist nicht mehr für die automatische Übernahme freigegeben.')

    def _auto_progress(self, update):
        # After add starts, a stop request means finish observing this import,
        # then stop the queue. Never interrupt the safety/recovery protocol here.
        with self.worker.lock:
            auto = self._job['auto_import']
            auto['reason'] = self._safe(update.get('detail'), 600) or 'Automatische Übernahme wird geprüft.'
            auto['phase'] = self._safe(update.get('phase'), 64)
            if type(update.get('cancellable')) is bool:
                auto['cancellable'] = update['cancellable']
            for key in ('bytes_done', 'bytes_total'):
                value = update.get(key)
                if type(value) is int and 0 <= value <= (1 << 63) - 1:
                    auto[key] = value
            self._worker_state()

    def _auto_target(self, proof, movie, candidate, covered, linked):
        """Resolve only server-side references, never the displayed pack title or release name."""
        selection = proof['selection']
        groups = [group for group in selection['groups']
                  if candidate['indexer_id'] in selection['mappings'][group['id']]]
        if len(groups) != 1:
            raise ClientError('Treffer ist keinem eindeutigen Tracker zugeordnet.')
        group = groups[0]
        rule = self._job['_auto_rules'].get(group['id'])
        if rule is None:
            raise ClientError('Kein bestätigter automatischer Zielpfad verfügbar.')
        ref = self._refs.get(candidate['id'])
        if (not ref or ref['proof'] is not proof or ref['movie_id'] != movie['movie_id']
                or ref['expires'] <= time.monotonic()):
            raise ClientError('Die Torrent-Downloadfreigabe ist nicht mehr verfügbar.')
        series = selection['library'] == 'sonarr'
        ids = ref.get('episode_files') if series else [movie['movie_id']]
        if series:
            scope = ref.get('series_scope')
            if (not ref.get('verified_hash') or not ids or len(ids) != candidate['verification'].get('video_count')
                    or (len(ids) > 1) != bool(scope) or scope and selection['episode_only']
                    or not scope and ids != [movie['movie_id']]):
                raise ClientError('Die bestätigte Sonarr-Zuordnung fehlt oder ist nicht mehr eindeutig.')
        if any(str(i) in self._job['_auto_blocked_movies'] for i in ids):
            raise ClientError('Für eine enthaltene Folge muss zuerst ein offener Import geprüft werden.'
                              if series else 'Für diesen Film muss zuerst ein unklarer Import manuell geprüft werden.')
        if not covered[group['id']].isdisjoint(ids):
            raise ClientError('Mindestens eine enthaltene Folge wurde für diesen Tracker bereits übernommen oder gefunden.'
                              if series else 'Für diesen Film und Tracker wurde bereits ein Torrent übernommen oder gefunden.')
        if series and all(linked.get(i, set()).intersection(group['hosts']) for i in ids):
            raise ClientError('Alle enthaltenen Folgen sind für diesen Tracker bereits verknüpft.')
        return ref, group, rule, ids

    @staticmethod
    def _eligible(candidate):
        verification = candidate.get('verification', {})
        return verification.get('status') == 'matched' and verification.get('film_complete') is True

    def _run_auto_queue(self, proof, client):
        with self.worker.lock:
            auto = self._job.get('auto_import')
            if not auto or not auto.get('enabled') or auto.get('status') not in {'armed', 'running'}:
                return
            if self._stop.is_set() or self._job['status'] != 'completed' or not all(row['complete'] for row in self._job['movies']):
                auto.update(status='cancelled' if self._stop.is_set() else 'ineligible',
                            reason='Keine automatische Übernahme: Die gesamte Suche wurde nicht vollständig abgeschlossen.')
                self._save()
                return
            job_id = self._job['job_id']
            queue = [(movie, candidate) for movie in self._job['movies'] for candidate in movie['candidates']
                     if self._eligible(candidate)]
            series = proof['selection']['library'] == 'sonarr'
            covered, linked = defaultdict(set), {}
            if series:
                # The search groups hits by episode, so a later row can hold a
                # package even when the first row contains individual hits.
                queue.sort(key=lambda pair: pair[1]['verification'].get('video_count', 0), reverse=True)
                snapshot = self.store.snapshot('sonarr') or {}
                linked = {row['id']: {host for host, status in row.get('statuses', {}).items()
                                      if status.get('status') in ('linked', 'shared')}
                          for row in snapshot.get('movies', [])}
            auto.update(status='running', total=len(queue), current=0, cancellable=True)
            for movie, candidate in queue:
                candidate['auto_import'] = self._auto_outcome('pending', 'Wartet auf erneute Importprüfung.')
            self._save()
            self._worker_state()
        try:
            for movie, candidate in queue:
                _check_cancel(self._stop)
                self._assert_auto(job_id, proof)
                try:
                    with self.worker.lock:
                        ref, group, rule, ids = self._auto_target(proof, movie, candidate, covered, linked)
                except ClientError as error:
                    self._auto_done(candidate, 'skipped', str(error))
                    continue
                self._unchanged_indexers(proof, client)

                def guard():
                    _check_cancel(self._stop)
                    self._assert_auto(job_id, proof)
                    self._assert_reference(job_id, candidate['id'], ref)
                    self._unchanged_indexers(proof, client)
                    current = self.imports.path_suggestion(auto['category'], auto['connection_id'], groups=[group])
                    if self._path_claim(current) != rule:
                        raise ClientError('Der freigegebene Zielpfad oder seine Tracker-Regel wurde geändert. Automatische Übernahme angehalten.')
                    # The schedule may have been revoked during the remote path lookup.
                    self._assert_auto(job_id, proof)
                guard()
                try:
                    data, metadata = self._download_reference(client, job_id, candidate['id'], ref, cancel=self._stop)
                    identity = metadata['infohash']
                    if ref.get('verified_hash') and identity != ref['verified_hash']:
                        raise ClientError('Der Sonarr-Torrent wurde seit der Inhaltsprüfung geändert. Bitte erneut suchen.'
                                          if series else 'Der Torrent wurde seit der Inhaltsprüfung geändert. Bitte erneut suchen.')
                except _Cancelled:
                    raise
                except ClientError as error:
                    self._auto_done(candidate, 'failed', str(error))
                    continue
                with self.worker.lock:
                    if identity in self._job['_auto_attempts']:
                        self._auto_done(candidate, 'skipped', 'Dieser Torrent-Hash wurde in diesem Auftrag bereits verarbeitet; keine Wiederholung.')
                        continue
                    self._job['_auto_attempts'][identity] = dict(movie_id=ids[0], candidate_id=candidate['id'], status='reserved')
                    candidate['auto_import'] = self._auto_outcome('running', 'Dateien und Ziel werden vor der Übernahme erneut geprüft.')
                    title = movie.get('pack_title') if len(ids) > 1 else movie['title']
                    auto.update(movie_id=ids[0], movie_title=title or movie['title'], candidate_id=candidate['id'],
                                reason=candidate['auto_import']['reason'], cancellable=True, bytes_done=0, bytes_total=0)
                    self._save()  # Manual receipts persist attempts. Scheduled runs never resume.
                    self._worker_state()
                try:
                    options = dict(library='sonarr', series_scope=ref.get('series_scope'),
                                   verified_hash=ref['verified_hash'], episode_files=list(ids)) if series else {}
                    result = self.imports.execute_automatic(None if len(ids) > 1 else ids[0], data, rule['save_path'],
                        auto['category'], list(auto['tags']), self._auto_progress, self._stop,
                        self._job['_auto_binding'], prewrite_guard=guard, **options)
                except _Cancelled:
                    raise
                except Exception as error:
                    reason = str(error) if isinstance(error, ClientError) else 'Die Übernahme konnte nicht sicher abgeschlossen werden.'
                    if (getattr(error, 'safe_to_continue', False) is True
                            and getattr(error, 'movie_blocked', False) is True
                            and getattr(error, 'uncertain', False) is True
                            and getattr(error, 'blocked', True) is False):
                        # The import service guarantees a durable, isolated journal.
                        # The uncertainty affects all files in this torrent, across trackers.
                        with self.worker.lock:
                            for file_id in ids:
                                self._job['_auto_blocked_movies'][str(file_id)] = self._safe(reason, 600)
                            self._job['_auto_attempts'][identity].update(status='needs_review', reason=self._safe(reason, 600))
                            self._auto_done(candidate, 'needs_review', reason)
                            update_search_history(self.store, movie, self.config)
                        continue
                    self._auto_done(candidate, 'failed', reason)
                    if (getattr(error, 'safe_to_continue', False) is True
                            and not getattr(error, 'uncertain', False) and not getattr(error, 'blocked', False)
                            and not getattr(error, 'movie_blocked', False)):
                        continue
                    raise
                if not isinstance(result, dict):
                    raise ClientError('Der Import wurde nicht eindeutig bestätigt. Keine automatische Wiederholung.')
                if result.get('status') == 'cancelled':
                    raise _Cancelled()
                if result.get('status') == 'already_exists':
                    outcome, reason = 'already_exists', 'Dieser Torrent ist bereits vorhanden; es wurden keine Dateien oder Torrents geändert.'
                elif (result.get('status') == 'imported' and result.get('verified') is True
                        and result.get('started') is True and result.get('stopped') is False):
                    outcome, reason = 'added', 'Torrent erneut geprüft, übernommen und gestartet.'
                else:
                    raise ClientError('Der Import wurde nicht eindeutig bestätigt. Keine automatische Wiederholung.')
                with self.worker.lock:
                    covered[group['id']].update(ids)
                    self._job['_auto_successes'].extend([file_id, group['id']] for file_id in ids)
                    self._job['_auto_attempts'][identity]['status'] = outcome
                    self._auto_done(candidate, outcome, reason)
                if result.get('halt_queue') is True or result.get('history_saved') is False:
                    raise ClientError('Übernahme abgeschlossen, aber der Verlauf konnte nicht bestätigt werden. Weitere Übernahmen wurden angehalten.')
            with self.worker.lock:
                review = auto['needs_review'] or (series and auto['failed'])
                auto.update(status='completed_with_errors' if review else 'completed',
                            reason='Automatische Übernahme beendet. Bitte die betroffenen Importe in der History prüfen.'
                            if review else 'Automatische Übernahme beendet.')
                self._save()
        except _Cancelled:
            with self.worker.lock:
                auto.update(status='cancelled', reason='Automatische Übernahme angehalten. Keine weiteren Torrents werden hinzugefügt.')
        except Exception as error:
            with self.worker.lock:
                auto.update(status='blocked', reason=self._safe(str(error), 600) if isinstance(error, ClientError)
                            else 'Automatische Übernahme angehalten. Zustand und Importjournal prüfen; keine Wiederholung.')
        finally:
            with self.worker.lock:
                for movie, candidate in queue:
                    if candidate.get('auto_import', {}).get('status') in {'pending', 'running'}:
                        old_status = candidate['auto_import']['status']
                        candidate['auto_import'] = self._auto_outcome('cancelled' if auto['status'] == 'cancelled'
                            else 'failed' if old_status == 'running' else 'skipped', auto['reason'])
                for status in ('added', 'already_exists', 'skipped', 'failed', 'cancelled', 'needs_review'):
                    auto[status] = sum(candidate.get('auto_import', {}).get('status') == status
                                       for _, candidate in queue)
                auto['current'] = sum(auto[status] for status in ('added', 'already_exists', 'skipped', 'failed', 'cancelled', 'needs_review'))
                try:
                    for movie in self._job['movies']:
                        if any('auto_import' in candidate for candidate in movie['candidates']):
                            update_search_history(self.store, movie, self.config)
                except Exception:
                    auto.update(status='blocked', reason='Die Übernahmeergebnisse konnten nicht im Suchverlauf gesichert werden. Keine Wiederholung.')
                self._job['status'] = 'completed'  # The search remains complete even when importing stops.
                self._save()
                self._worker_state()

    def _auto_done(self, candidate, status, reason):
        with self.worker.lock:
            candidate['auto_import'] = self._auto_outcome(status, reason)
            auto = self._job['auto_import']
            auto['current'] += 1
            auto[{'added': 'added', 'already_exists': 'already_exists', 'skipped': 'skipped', 'failed': 'failed',
                  'needs_review': 'needs_review'}[status]] += 1
            self._save()
            self._worker_state()

    def _run_auto_only(self, proof):
        client = None
        try:
            client = QuiSearchClient(self.config)
            self._run_auto_queue(proof, client)
        except Exception:
            with self.worker.lock:
                self._job['auto_import'].update(status='blocked', reason='Automatische Übernahme konnte nicht sicher gestartet werden. Keine Wiederholung.')
        finally:
            try:
                if client:
                    client.close()
            except Exception:
                with self.worker.lock:
                    self._job['auto_import'].update(status='blocked', reason='Die Verbindung konnte nicht sauber beendet werden. Keine Wiederholung.')
            finally:
                with self.worker.lock:
                    self._job['running'] = False
                    try:
                        self._save()
                    except Exception:
                        self._job['auto_import'].update(status='blocked', reason='Übernahmezustand konnte nicht gesichert werden. Keine Wiederholung.')
                    self._worker_state()

    def stop(self, job_id):
        with self.worker.lock:
            if not self._job or not isinstance(job_id, str) or self._job['job_id'] != job_id:
                raise ClientError('Suchauftrag nicht gefunden.')
            if self._job.get('srrdb_action', {}).get('status') == 'running':
                self._stop.set()
                self.worker.state['cancel_requested'] = True
            elif self._job['running']:
                self._stop.set()
                self._job['status'] = 'stopping'
                self._job.pop('series_progress', None)
                self._save()
                self._worker_state()
            return self.status()

    def _unchanged_indexers(self, proof, client):
        selection = proof['selection']
        groups, mappings = self._groups(), self._mappings()
        if ([groups.get(identity) for identity in selection['tracker_ids']] != selection['groups']
                or {identity: mappings.get(identity) for identity in selection['tracker_ids']} != selection['mappings']
                or self._job['_binding'] != self._binding()):
            raise ClientError('Die bestätigte Tracker-Zuordnung wurde geändert. Suche mit neuer Vorschau starten.')
        catalog = self._catalog(client)
        if any(catalog.get(identity) != row for identity, row in proof['indexers'].items()):
            raise ClientError('Ein bestätigter Qui-Indexer wurde geändert. Suche mit neuer Vorschau starten.')

    def _candidates(self, response, proof, movie_id, client):
        if not isinstance(response, dict) or not isinstance(response.get('candidates'), list) or type(response.get('complete')) is not bool:
            raise ClientError('Qui hat keine eindeutige Suchantwort geliefert.')
        rows, result = response['candidates'], []
        count = sum(len(movie['candidates']) for movie in self._job['movies'])
        existing = next((len(item['candidates']) for item in self._job['movies'] if item['movie_id'] == movie_id), 0)
        remaining = max(0, min(MAX_CANDIDATES - existing, MAX_JOB_CANDIDATES - count))
        complete = response['complete'] and len(rows) <= remaining
        self._prune_refs()
        seen = set()
        for raw in rows[:remaining]:
            if not isinstance(raw, dict) or type(raw.get('indexer_id')) is not int or raw['indexer_id'] not in proof['indexers']:
                raise ClientError('Qui lieferte einen Treffer außerhalb der bestätigten Indexer-Auswahl.')
            identity = (raw['indexer_id'], raw.get('guid'), raw.get('download_url'))
            if any(value is not None and not isinstance(value, (str, int)) for value in identity):
                raise ClientError('Qui lieferte eine ungültige Trefferkennung.')
            if not raw.get('guid') and not raw.get('download_url'):
                identity = (raw['indexer_id'], self._safe(raw.get('title')),
                            raw.get('size') if type(raw.get('size')) is int else None)
            if identity in seen:
                continue
            seen.add(identity)
            token = secrets.token_urlsafe(24)
            indexer = proof['indexers'][raw['indexer_id']]
            candidate = dict(id=token, title=self._safe(raw.get('title')) or 'Unbenannter Treffer',
                indexer_id=raw['indexer_id'], indexer_name=self._safe(indexer.get('name')),
                size=raw.get('size') if type(raw.get('size')) is int and raw['size'] >= 0 else None,
                seeders=raw.get('seeders') if type(raw.get('seeders')) is int and raw['seeders'] >= 0 else None)
            candidate['verification'] = self._verification('pending', 'Dateiprüfung steht noch aus.')
            result.append(candidate)
            if client.can_download(raw, indexer):
                hosts = sorted({host for group in proof['selection']['groups']
                    if raw['indexer_id'] in proof['selection']['mappings'][group['id']] for host in group.get('hosts', [])})
                ref = dict(job_id=self._job['job_id'], movie_id=movie_id, raw=deepcopy(raw), indexer=deepcopy(indexer),
                    hosts=hosts, binding=self._binding(), proof=proof, expires=time.monotonic() + self.DOWNLOAD_SECONDS)
                # The shared proof is not serialized: only private candidate URLs count toward this RAM cap.
                size = len(json.dumps(raw, ensure_ascii=False, allow_nan=False).encode())
                if size <= 64 * 1024 and sum(value['bytes'] for value in self._refs.values()) + size <= MAX_REF_BYTES:
                    ref['bytes'] = size
                    self._refs[token] = ref
        message = self._safe(response.get('message'), 600)
        if not complete:
            message = 'Suche unvollständig oder Ergebnisgrenze erreicht. ' + message
        elif not result:
            message = 'Keine Suchkandidaten bei den ausgewählten Indexern gefunden.'
        else:
            message = 'Ein Suchkandidat gefunden.' if len(result) == 1 else f'{len(result)} Suchkandidaten gefunden.'
        return result, complete, message

    def _verification(self, status, reason='', **fields):
        value = dict(status=status, reason=reason, checked_at=None,
                     verified_bytes=0, missing_nfo_count=0, missing_subtitle_count=0,
                     film_complete=False, complete=False)
        value.update(fields)
        if status not in {'pending', 'checking'}:
            value['checked_at'] = _now()
        secrets = [getattr(self.config, key, '') for key in _SECRETS]
        if value.get('nfo_conflict'):
            secrets.extend(self.store.instance_secrets())
        return sanitize_candidate_verification(value, secrets)

    def _cancel_candidates(self, movie, reason='Dateiprüfung abgebrochen; keine Übereinstimmung bestätigt.'):
        for candidate in movie.get('candidates', []):
            if candidate.get('verification', {}).get('status') in {'pending', 'checking'}:
                candidate['verification'] = self._verification('cancelled', reason)

    def _verification_progress(self, movie, candidate, number, phase, data=None):
        _check_cancel(self._stop)
        data = data if isinstance(data, dict) else {}
        numbers = {key: data.get(key) if type(data.get(key)) is int
                   and 0 <= data[key] <= (1 << 63) - 1 else 0 for key in ('bytes_done', 'bytes_total')}
        numbers['bytes_done'] = min(numbers['bytes_done'], numbers['bytes_total'])
        with self.worker.lock:
            self._job['verification_progress'] = dict(movie_id=movie['movie_id'], candidate_id=candidate['id'],
                current=number, total=len(movie['candidates']), phase=phase, **numbers)
            self._worker_state()

    def _verification_library(self, planned):
        _check_cancel(self._stop)
        series_id = planned['saved'].get('series_id')
        source = SonarrClient(self.config) if series_id else RadarrClient(self.config)
        try:
            library = source.series_files(series_id) if series_id else source.movies()
        finally:
            source.close()
        _check_cancel(self._stop)
        rows = [row for row in library if isinstance(row, dict) and row.get('id') == planned['raw']['id']]
        if len(rows) != 1:
            raise ClientError('Die gewählte Datei ist in der Bibliothek nicht mehr eindeutig vorhanden.')
        fresh = self._movie(rows[0], planned['saved'])
        if fresh['evidence'] != planned['evidence']:
            raise ClientError('Die Videodatei wurde seit der Suchfreigabe geändert. Erneut scannen und suchen.')
        return rows[0], library

    def _download_reference(self, client, job_id, candidate_id, ref, *, cancel=None):
        self._assert_reference(job_id, candidate_id, ref)
        if cancel is not None:
            _check_cancel(cancel)
        data = client.download(deepcopy(ref['raw']), deepcopy(ref['indexer']), cancel=cancel)
        if cancel is not None:
            _check_cancel(cancel)
        metadata = parse_torrent(data)
        hosts = set(metadata['tracker_domains'])
        if not hosts or not hosts.issubset(set(ref['hosts'])):
            raise ClientError('Der Torrent enthält Tracker außerhalb der bestätigten Zuordnung oder keine prüfbaren Tracker.')
        self._assert_reference(job_id, candidate_id, ref)
        return data, metadata

    def _verify_candidates(self, movie, planned, proof, client, *, batch=None, search=None, pack=None):
        """Sequential source-only checks, inside the existing search reservation."""
        if batch is None:
            batch = movie['candidates']
        if not batch:
            return True
        with self.worker.lock:
            movie['status'] = 'checking'
            self._save()
            self._worker_state()
        try:
            raw, library = self._verification_library(planned)
        except _Cancelled:
            raise
        except Exception as error:
            reason = str(error) if isinstance(error, ClientError) else 'Die aktuellen Bibliotheksdateien konnten nicht sicher gelesen werden.'
            with self.worker.lock:
                for candidate in batch:
                    candidate['verification'] = self._verification('unverifiable', reason)
                self._save()
            return True
        # Sonarr groups distinct episodes by file. A confirmed pack can include
        # files outside the filtered selection, so use the live series we verify.
        episode_counts = {row['id']: len(row['episodes']) for row in library} if search else {}
        for candidate in batch:
            _check_cancel(self._stop)
            with self.worker.lock:
                number = movie['candidates'].index(candidate) + 1
                candidate['verification'] = self._verification('checking', 'Torrent-Metadaten werden geladen.')
                self._save()
                ref = self._refs.get(candidate['id'])
                job_id = self._job['job_id']
            self._verification_progress(movie, candidate, number, 'metadata')
            try:
                if ref is None:
                    raise ClientError('Für diesen Treffer ist kein sicherer automatischer Torrent-Download verfügbar.')
                self._unchanged_indexers(proof, client)
                _check_cancel(self._stop)
                if self._movie(raw, planned['saved'])['evidence'] != planned['evidence']:
                    raise ClientError('Die Videodatei wurde während der Suche geändert. Erneut scannen und suchen.')
                data, metadata = self._download_reference(client, job_id, candidate['id'], ref, cancel=self._stop)
                options = {}
                if search:
                    videos = sum(kind_of(PurePosixPath(item['relative_path'])) == 'video'
                                 for item in metadata['files'])
                    # Indexers can return both kinds for either request. Never read
                    # a whole pack on a click that requested just one local file.
                    if videos and (videos > 1) != bool(pack):
                        with self.worker.lock:
                            movie['candidates'].remove(candidate)
                            self._refs.pop(candidate['id'], None)
                        continue
                    if pack:
                        options.update(series_scope=pack['scope'], selected_ids=pack['selected'],
                                       scanned_series=proof['selection']['scanned_series'][raw['series_id']])
                self._verification_progress(movie, candidate, number, 'content')
                series = proof['selection']['library'] == 'sonarr'
                if series:
                    options['series'] = True
                verdict = verify_candidate(self.config, data, raw, library, planned['saved']['path'],
                    lambda update: self._verification_progress(movie, candidate, number, 'content', update), self._stop,
                    **options)
                _check_cancel(self._stop)
                self._assert_reference(job_id, candidate['id'], ref)
                if self._movie(raw, planned['saved'])['evidence'] != planned['evidence']:
                    raise ClientError('Die Videodatei wurde während der Dateiprüfung geändert. Ergebnis nicht bestätigt.')
                if (not isinstance(verdict, dict) or verdict.get('status') not in {'matched', 'mismatch', 'unverifiable'}
                        or any(type(verdict.get(key)) is not int or not 0 <= verdict[key] <= (1 << 63) - 1
                               for key in ('verified_bytes', 'missing_nfo_count', 'missing_subtitle_count'))
                        or any(type(verdict.get(key)) is not bool for key in ('film_complete', 'complete'))
                        or verdict['status'] == 'matched' and verdict['film_complete'] is not True):
                    raise ClientError('Die Dateiprüfung hat kein eindeutiges Ergebnis geliefert.')
                if series and verdict['status'] == 'matched':
                    # The row that triggered a pack search may itself be missing
                    # from the pack. Bind the actual verified files to this ref.
                    ids = verdict.get('episode_files') if pack else [movie['movie_id']]
                    if (not isinstance(ids, list) or not ids or any(type(i) is not int or i <= 0 for i in ids)
                            or len(set(ids)) != len(ids) or len(ids) != videos or verdict.get('video_count') != videos
                            or pack and not pack['selected'].intersection(ids)):
                        raise ClientError('Die Episodendateien sind dem Suchtreffer nicht eindeutig zugeordnet.')
                verification = self._verification(verdict['status'], verdict.get('reason', ''),
                    diagnostics=verdict.get('diagnostics'),
                    nfo_conflict=verdict.get('nfo_conflict'),
                    srrdb_release=metadata['name'],
                    video_count=verdict.get('video_count') if series else None,
                    season_count=verdict.get('season_count') if series else None,
                    **{key: verdict[key] for key in ('verified_bytes', 'missing_nfo_count', 'missing_subtitle_count',
                                                   'film_complete', 'complete')})
            except (_Cancelled, QuiRateLimitError):
                raise
            except Exception as error:
                reason = str(error) if isinstance(error, ClientError) else 'Der Kandidat konnte nicht sicher anhand der Dateien geprüft werden.'
                verification = self._verification('unverifiable', reason)
            with self.worker.lock:
                candidate['verification'] = verification
                if ref and verification['status'] == 'matched' and (series or self._pin_movie_hash):
                    ref['verified_hash'] = metadata['infohash']
                if (ref and proof['selection']['library'] == 'radarr'
                        and (verification.get('nfo_conflict') or verification['status'] == 'matched')
                        and verdict.get('_nfo_signature')):
                    ref['nfo_signature'] = verdict['_nfo_signature']
                    if verification.get('nfo_conflict'):
                        ref['conflict_hash'] = metadata['infohash']
                if proof['selection']['library'] == 'sonarr':
                    if verification['status'] != 'matched':
                        self._refs.pop(candidate['id'], None)
                    elif ref:
                        ref['episode_files'] = ids
                        if all(episode_counts.get(i) for i in ids):
                            candidate['episode_count'] = sum(episode_counts[i] for i in ids)
                        if pack:
                            ref['series_scope'] = pack['scope']
                            search.record(candidate['indexer_id'], metadata['tracker_domains'], ids)
                self._save()
        return True

    def _history(self, movie):
        cancelled = movie['status'] == 'cancelled'
        report = dict(status='cancelled' if cancelled else 'completed' if movie['complete'] else 'partial' if movie['status'] == 'partial' else 'failed',
            complete=movie['complete'], candidate_count=len(movie['candidates']),
            candidates=[{key: row[key] for key in ('title', 'indexer_name', 'size', 'seeders', 'verification')
                         if key in row} for row in movie['candidates']])
        if movie.get('pack_title'):
            report['pack_title'] = movie['pack_title']
        return record_history(self.store, dict(kind='qui', status='cancelled' if cancelled else 'success' if movie['complete'] else 'error',
            library=self._job.get('library'), title=self._history_title,
            movie_id=movie['movie_id'], movie_title=movie.get('pack_title') or movie['title'], summary=movie['message'],
            details=dict(stage='scan', scope='movie', matches_found=len(movie['candidates']), qui_search_result=report)), self.config)

    def _search_series_step(self, client, planned, proof, movie, search, pack):
        """Verify one pack query or the remaining episode query for one file."""
        row = planned['raw']
        indexers = pack['indexers'] if pack else search.remaining(row['id'])
        season_name = f"{row['series_title']} · Staffel {row['season']}"
        answered = set()
        for show, targets in search.queries(row, indexers):
            targets = [i for i in targets if i not in answered]
            if not targets:
                continue
            _check_cancel(self._stop)
            self._unchanged_indexers(proof, client)
            with self.worker.lock:
                phase = ('Staffelpack suchen · ' + season_name if pack else
                         'Einzelfolge suchen · ' + planned['title'])
                if search.episode_only or len(proof['selection']['scanned_series']) == 1:
                    label = self._safe(show['title']) if 'title' in show else f"TVDB-ID {show['tvdbId']}"
                    queries = self._job.setdefault('series_queries', [])
                    if label not in queries:
                        queries.append(label)
                self._job.update(series_phase=self._safe(phase), verification_progress=None)
                movie.update(status='searching', message=self._safe(phase))
                self._worker_state()
            response = search.query(client, row, show, targets, self._stop, packs=bool(pack))
            _check_cancel(self._stop)
            with self.worker.lock:
                batch, complete, message = self._candidates(response, proof, row['id'], client)
                if not complete:
                    answered.update(targets)
                    self._mark_incomplete(movie, 'pack' if pack else 'episode')
                    search.notices[row['id']].append(('Staffelpack' if pack else 'Einzelfolge') + ' · ' + message)
                previous = len(movie['candidates'])
                # Both searches may attach candidates to the same episode file.
                for candidate in batch:
                    candidate['search_kind'] = 'pack' if pack else 'episode'
                movie['candidates'].extend(batch)
                if pack and batch:
                    movie['pack_title'] = self._safe(season_name)
            if batch:
                self._verify_candidates(movie, planned, proof, client, batch=batch, search=search, pack=pack)
                # Verification drops singles from pack results and vice versa.
                # Only a retained candidate makes a title fallback redundant.
                answered.update(c['indexer_id'] for c in movie['candidates'][previous:])
        with self.worker.lock:
            if pack:
                if search.packs_only:
                    movie['pack_title'] = self._safe(season_name)
                elif not movie['candidates']:
                    movie.pop('pack_title', None)
                if any(c['verification'].get('season_count', 0) > 1 for c in movie['candidates']):
                    movie['pack_title'] = self._safe(row['series_title'] + ' · Serie')
                if 'series_progress' in self._job:
                    self._job['series_progress']['current'] = len(search.searched)
                if not search.packs_only:
                    movie.update(status='pending', message='Paketprüfung beendet. Einzelsuche bei Bedarf.')
                    self._job['verification_progress'] = None
                    self._job.pop('series_phase', None)
                    self._save()
                    self._worker_state()
                    return
            count = len(movie['candidates'])
            notices = search.notices.get(row['id'])
            message = ('Durch ein bestätigtes Paket abgedeckt. Keine Einzelsuche nötig.' if not indexers else
                       f'{count} Suchkandidaten.' if count else 'Keine passenden Suchkandidaten gefunden.')
            if notices:
                message = ' '.join(dict.fromkeys(notices))
            if search.packs_only:
                message = 'Nur Staffelpacks geprüft. ' + message
            movie.update(complete=not notices, message=self._safe(message, 600))

    @staticmethod
    def _mark_incomplete(movie, kind):
        kinds = movie.setdefault('incomplete_kinds', [])
        if kind not in kinds:
            kinds.append(kind)

    def _archive_pending_results(self):
        # A pack pass can end before the episode pass writes its History rows.
        for row in self._job['movies']:
            if not row['candidates'] or row.get('history_id'):
                continue
            if row['status'] == 'pending':
                row.update(status='cancelled', message='Suche vor der Einzelsuche beendet.')
            identity = self._history(row)
            if type(identity) is not int or identity <= 0:
                self._job.update(status='failed', error=self._history_failure)
                break
            row['history_id'] = identity

    def _finish_limited(self, search, pack, error):
        # A persistent 429 applies to the whole queue. Don't spend another
        # retry budget for each of the thousands of remaining files.
        self._job.update(status='partial', rate_limit_exhausted=True)
        if search and pack:
            search.resolve_coverage()
        for movie in self._job['movies']:
            if movie['status'] not in {'pending', 'searching', 'checking'}:
                continue
            identity = movie['movie_id']
            if search:
                season = movie['series_id'], movie['season']
                pack_done = not pack or (identity not in pack['selected'] and
                                         (season in search.searched or season in search.skip_packs))
                if pack_done and identity not in search.notices and (search.packs_only or not search.remaining(identity)):
                    movie.update(status='completed', complete=True, message='Paketprüfung abgeschlossen.')
                    continue
                self._mark_incomplete(movie, 'episode' if pack_done else 'pack')
            self._cancel_candidates(movie, 'Dateiprüfung wegen des Suchlimits unterbrochen.')
            movie.update(status='partial', complete=False, message=str(error))

    def _run(self, proof):
        client = pack = None
        search = SeriesSearch(proof) if proof['selection']['library'] == 'sonarr' else None
        try:
            client = QuiSearchClient(self.config)
            client.on_rate_limit = self._wait_for_limit
            steps = (search.steps(proof['movies']) if search else
                     ((index, planned, None) for index, planned in enumerate(proof['movies'])))
            for index, planned, pack in steps:
                with self.worker.lock:
                    if self._stop.is_set():
                        break
                if not search:
                    self._unchanged_indexers(proof, client)
                fresh = self._movie(planned['raw'], planned['saved'])
                if fresh['evidence'] != planned['evidence']:
                    raise ClientError('Eine ausgewählte Videodatei wurde geändert. Suche mit neuer Vorschau starten.')
                with self.worker.lock:
                    if self._stop.is_set():
                        break
                    movie = self._job['movies'][index]
                    if search and pack:
                        # A multi-season pack can account for intervening
                        # seasons without a separate query for each one.
                        self._job['series_progress']['current'] = len(search.searched) - 1
                    elif search and search.packs_only:
                        # The season was already searched, or a confirmed
                        # multi-season release covers it. Never query singles.
                        self._job['series_progress']['current'] = len(search.searched)
                        movie.update(status='completed', complete=True, message='Nur Staffelpacks gesucht. Keine Einzelsuche.')
                        self._job['current'] = index + 1
                        self._worker_state()
                        continue
                    elif search and index == 0 and not search.episode_only:
                        # The remaining file set is final only after all packs
                        # have been checked and overlapping releases resolved.
                        total = sum(search.episode_counts.values())
                        if total:
                            self._job['series_progress'] = dict(kind='episode', current=0, total=total)
                        else:
                            self._job['series_progress']['current'] = self._job['series_progress']['total']
                    if (search and not pack and not movie['candidates'] and movie['movie_id'] not in search.notices
                            and movie['movie_id'] not in search.episode_counts):
                        # The pack entry already holds this evidence. Do not flood
                        # History with additional searches that never took place.
                        movie.update(status='completed', complete=True, message='Durch ein bestätigtes Paket abgedeckt.')
                        self._job['current'] = index + 1
                        self._worker_state()
                        continue
                    movie.update(status='searching', message='Ausgewählte Indexer werden durchsucht.')
                    self._save()
                    self._worker_state()
                try:
                    if search:
                        self._search_series_step(client, planned, proof, movie, search, pack)
                        if pack and not search.packs_only:
                            continue
                    else:
                        response = client.search(deepcopy(planned['raw']), list(proof['indexers']))
                        with self.worker.lock:
                            candidates, complete, message = self._candidates(response, proof, movie['movie_id'], client)
                            movie.update(status='completed' if complete else 'partial', complete=complete,
                                         message=message, candidates=candidates)
                        self._verify_candidates(movie, planned, proof, client)
                    _check_cancel(self._stop)
                    with self.worker.lock:
                        movie['status'] = 'completed' if movie['complete'] else 'partial'
                        if movie['candidates']:
                            self._update_verification_counts(movie)
                except _Cancelled:
                    with self.worker.lock:
                        self._cancel_candidates(movie)
                        movie.update(status='cancelled', complete=False,
                                     message='Suche oder Dateiprüfung abgebrochen. Bereits geprüfte Kandidaten bleiben erhalten.')
                except QuiRateLimitError:
                    raise
                except ClientError as error:
                    if pack:
                        raise
                    with self.worker.lock:
                        movie.update(status='error', complete=False, message=self._safe(str(error), 600))
                with self.worker.lock:
                    self._job['verification_progress'] = None
                    self._job.pop('series_phase', None)
                    self._job['current'] = index + 1
                    if search and not pack and 'series_progress' in self._job:
                        self._job['series_progress']['current'] += search.episode_counts.get(movie['movie_id'], 0)
                    self._save()
                    history_id = self._history(movie)
                    if type(history_id) is not int or history_id <= 0:
                        raise ClientError(self._history_failure)
                    movie['history_id'] = history_id
                    self._save()
                    self._worker_state()
            with self.worker.lock:
                self._job['status'] = ('stopped' if self._stop.is_set() else
                    'completed' if all(row['complete'] for row in self._job['movies']) else 'partial')
        except QuiRateLimitError as error:
            with self.worker.lock:
                self._finish_limited(search, pack, error)
        except _Cancelled:
            with self.worker.lock:
                self._job['status'] = 'stopped'
        except Exception as error:
            with self.worker.lock:
                self._job.update(status='failed', error=self._safe(str(error), 600) if isinstance(error, ClientError)
                                 else 'Die gezielte Tracker-Suche konnte nicht sicher fortgesetzt werden.')
                for movie in self._job['movies']:
                    if movie['status'] in {'searching', 'checking'}:
                        self._cancel_candidates(movie, 'Dateiprüfung unterbrochen; kein vollständiges Ergebnis bestätigt.')
                        movie.update(status='error', complete=False, message=self._job['error'])
        finally:
            with self.worker.lock:
                self._job['verification_progress'] = None
                self._job.pop('series_phase', None)
                keep_pack_count = self._job.get('packs_only') and self._job['status'] in {'completed', 'partial'}
                if not keep_pack_count and self._job.pop('series_progress', None) is not None:
                    self._worker_state()
            try:
                if client:
                    client.close()
            except Exception:
                with self.worker.lock:
                    self._job.update(status='failed', error='Die Qui-Verbindung konnte nicht sauber beendet werden.')
            with self.worker.lock:
                auto = self._job.get('auto_import') or {}
                run_auto = auto.get('status') == 'armed' and self._job['status'] == 'completed' and not self._stop.is_set()
                if not run_auto:
                    if auto.get('status') == 'armed':
                        auto.update(status='cancelled' if self._stop.is_set() else 'ineligible',
                                    reason='Keine automatische Übernahme: Die gesamte Suche wurde nicht vollständig abgeschlossen.')
                    self._job['running'] = False
                    if self._job['status'] in {'stopped', 'partial'}:
                        self._archive_pending_results()
                    try:
                        self._save()
                    except Exception:
                        self._job.update(status='failed', error='Suchergebnisse konnten nicht sicher gespeichert werden.')
                    self._worker_state()
            if run_auto:
                self._run_auto_only(proof)  # Keep the existing worker slot reserved through import cleanup.

    @staticmethod
    def _update_verification_counts(movie):
        counts = {status: sum(row['verification']['status'] == status for row in movie['candidates'])
                  for status in ('matched', 'mismatch', 'unverifiable')}
        prefix = movie['message'].partition(' Dateiprüfung:')[0]
        movie['message'] = (f"{prefix} Dateiprüfung: {counts['matched']} passend, {counts['mismatch']} abweichend, "
                            f"{counts['unverifiable']} nicht prüfbar.")

    def _assert_reference(self, job_id, candidate_id, ref):
        with self.worker.lock:
            if (not isinstance(job_id, str) or not isinstance(candidate_id, str) or not self._job
                    or self._job['job_id'] != job_id or not ref or self._refs.get(candidate_id) is not ref
                    or ref['job_id'] != job_id or ref['binding'] != self._binding()
                    or time.monotonic() >= ref['expires']):
                raise ClientError('Trefferfreigabe abgelaufen oder nicht mehr für diesen Suchauftrag gültig. Erneut suchen.')

    def replace_nfo(self, job_id, candidate_id, release, filename, size, crc):
        """One explicit action on a current Radarr conflict, never on a history record."""
        with self.worker.lock:
            if self.worker.state.get('running') or self.thread and self.thread.is_alive():
                raise ClientError('Es läuft bereits ein Vorgang. Bitte dessen Abschluss abwarten.')
            if self.imports is None or not self.config.repair_enabled:
                raise PermissionError('Für den NFO-Austausch müssen die Schreibfunktionen aktiviert sein.')
            self._prune_refs()
            ref = self._refs.get(candidate_id)
            self._assert_reference(job_id, candidate_id, ref)
            job = self._job
            if (job['running'] or job['library'] != 'radarr' or ref['proof'] is not self._active_proof
                    or not ref.get('nfo_signature') or not ref.get('conflict_hash')):
                raise ClientError('Für diesen Treffer ist kein aktueller Radarr-NFO-Konflikt verfügbar.')
            matches = [(movie, candidate) for movie in job['movies'] for candidate in movie['candidates']
                       if movie['movie_id'] == ref['movie_id'] and candidate['id'] == candidate_id]
            if len(matches) != 1:
                raise KeyError
            movie, candidate = matches[0]
            check = candidate['verification']
            nfos = [row for row in check.get('diagnostics', {}).get('files', []) if row['kind'] == 'nfo']
            if (not check.get('nfo_conflict') or len(nfos) != 1 or nfos[0]['length'] != size
                    or not srrdb.valid_download(filename, size, crc)):
                raise ClientError('Die Auswahl passt nicht zur erwarteten NFO dieses Torrents.')
            name = srrdb.corrected_release(check.get('srrdb_release') or candidate['title'], release)
            selection = dict(release=name, filename=filename, size=size, crc=crc)
            self._check_nfo_write(ref)
            self._stop.clear()
            # Keep the in-flight flag transient. A restart must never replay a write.
            job['srrdb_action'] = dict(candidate_id=candidate_id, status='running', bytes_done=0, bytes_total=0,
                                       message='Torrent und NFO werden abgerufen.')
            self.worker.state = dict(running=True, library='radarr', kind='qui_search', phase='qui_verify',
                current=0, total=1, detail=job['srrdb_action']['message'], movie_id=ref['movie_id'],
                movie_title=movie['title'], cancellable=True, cancel_requested=False, error=None)
            self.thread = threading.Thread(target=self._run_nfo, args=(ref, movie, candidate, selection),
                                           daemon=True, name='linkcheck-srrdb-nfo')
            self.worker.thread = self.thread
            try:
                self.thread.start()
            except Exception:
                self.thread = self.worker.thread = None
                job.pop('srrdb_action')
                self._worker_state()
                raise ClientError('Die NFO-Prüfung konnte nicht gestartet werden.') from None
            return self.status()

    def _check_nfo_write(self, ref):
        self.imports._check_enabled(plan=dict(library='radarr', movie_id=ref['movie_id'],
                                              infohash=ref['conflict_hash']))

    def _run_nfo(self, ref, movie, candidate, selection):
        job_id, candidate_id = ref['job_id'], candidate['id']
        action = self._job['srrdb_action']

        def progress(update):
            _check_cancel(self._stop)
            with self.worker.lock:
                counts = dict(bytes_done=update['bytes_done'], bytes_total=update['bytes_total'])
                action.update(message='Alle Torrent-Dateien werden mit der neuen NFO geprüft.', **counts)
                self.worker.state.update(detail=action['message'], **counts)

        status, message = 'failed', 'Die NFO konnte nicht sicher geprüft werden. Bitte erneut suchen.'
        try:
            planned = next(row for row in ref['proof']['movies'] if row['raw']['id'] == ref['movie_id'])
            client = QuiSearchClient(self.config)
            try:
                self._unchanged_indexers(ref['proof'], client)
                raw, library = self._verification_library(planned)
                data, metadata = self._download_reference(client, job_id, candidate_id, ref, cancel=self._stop)
            finally:
                client.close()
            if metadata['infohash'] != ref['conflict_hash']:
                raise ClientError('Der Torrent hat sich seit der Suche geändert. Bitte erneut suchen.')
            with verified_replacement(self.config, data, metadata, raw, library, planned['saved']['path'],
                                      ref['nfo_signature'], selection, progress, self._stop) as (diagnostics, commit):
                self._verification_library(planned)
                with self.worker.lock:
                    self._assert_reference(job_id, candidate_id, ref)
                    self._check_nfo_write(ref)
                    verified = self._verification('matched', 'Alle Torrent-Dateien einschließlich der neuen NFO sind bestätigt.',
                        verified_bytes=metadata['total_length'], film_complete=True, complete=True, diagnostics=diagnostics)
                    cleanup_warning = commit()
                    candidate['verification'] = verified
                    old_signature = ref.pop('nfo_signature')
                    for other in movie['candidates']:
                        sibling = self._refs.get(other['id'])
                        if sibling and sibling.get('nfo_signature') == old_signature:
                            sibling.pop('nfo_signature')
                            other['verification'] = self._verification('unverifiable',
                                'Die zugehörige NFO wurde ausgetauscht. Bitte den Treffer erneut prüfen.')
                    self._update_verification_counts(movie)
                    status = 'success'
                    message = f"Torrent vollständig bestätigt. {selection['filename']} neben dem Film abgelegt."
                    if cleanup_warning:
                        status = 'warning'
                        message += ' ' + cleanup_warning
        except _Cancelled:
            status, message = 'cancelled', 'Prüfung abgebrochen. Die bisherige NFO bleibt erhalten.'
        except ClientError as error:
            message = self._safe(str(error), 500)
        except Exception as error:
            logger.warning('NFO replacement failed (%s)', type(error).__name__)
        finally:
            with self.worker.lock:
                action.update(status=status, message=message)
                try:
                    self._save()
                    if status in ('success', 'warning'):
                        update_search_history(self.store, movie, self.config)
                except Exception:
                    action['message'] += ' Der Status konnte nicht vollständig gespeichert werden.'
                self._worker_state()

    def candidate_torrent(self, job_id, candidate_id):
        with self.worker.lock:
            self._prune_refs()
            ref = self._refs.get(candidate_id) if isinstance(candidate_id, str) else None
            self._assert_reference(job_id, candidate_id, ref)
        with self._reservation():
            self._assert_reference(job_id, candidate_id, ref)
            client = QuiSearchClient(self.config)
            try:
                self._unchanged_indexers(ref['proof'], client)
                scope = ref['proof']['selection']
                if scope['library'] == 'sonarr' and not ref.get('verified_hash'):
                    raise ClientError('Dieser Sonarr-Treffer ist noch nicht bestätigt.')
                selection = self._selection(ref.get('episode_files') or [ref['movie_id']], scope['tracker_ids'],
                                            scope['library'], ref.get('series_scope'), verified_pack=bool(ref.get('series_scope')))
                self._proof(selection, client)
                data, metadata = self._download_reference(client, job_id, candidate_id, ref)
                if scope['library'] == 'sonarr':
                    if ref['verified_hash'] != metadata['infohash']:
                        raise ClientError('Nur der vollständig geprüfte Sonarr-Treffer kann übernommen werden.')
                    if ref.get('series_scope'):
                        return None, data, 'sonarr', dict(ref['series_scope'])
                    return ref['movie_id'], data, 'sonarr'
                return ref['movie_id'], data
            finally:
                client.close()

    @contextmanager
    def candidate_path_context(self, job_id, candidate_id):
        """Validate a private search reference without downloading or inspecting movies."""
        with self.worker.lock:
            self._prune_refs()
            ref = self._refs.get(candidate_id) if isinstance(candidate_id, str) else None
            self._assert_reference(job_id, candidate_id, ref)
            config = self.config
            selection = ref['proof']['selection']

        def validate():
            self._assert_reference(job_id, candidate_id, ref)
            groups, mappings = self._groups(), self._mappings()
            if ([groups.get(identity) for identity in selection['tracker_ids']] != selection['groups']
                    or {identity: mappings.get(identity) for identity in selection['tracker_ids']} != selection['mappings']):
                raise ClientError('Die bestätigte Tracker-Zuordnung wurde geändert. Suche mit neuer Vorschau starten.')

        client = QuiSearchClient(config)
        try:
            catalog = self._catalog(client)
        finally:
            client.close()
        with self.worker.lock:
            validate()
            if any(catalog.get(identity) != row for identity, row in ref['proof']['indexers'].items()):
                raise ClientError('Ein bestätigter Qui-Indexer wurde geändert. Suche mit neuer Vorschau starten.')
            groups = [deepcopy(group) for group in selection['groups']
                      if ref['raw']['indexer_id'] in selection['mappings'][group['id']]]
        yield groups
        with self.worker.lock:
            validate()


class _ScheduledSearch(QuiSearchManager):
    """Run on the scan worker. Only History survives, never a resumable import."""

    _history_title = 'Automatik · Cross-Seed-Suche'
    _pin_movie_hash = True
    _history_failure = 'Die automatische Cross-Seed-Suche wurde angehalten. Die History konnte nicht gespeichert werden.'

    def _load(self):
        # A manual receipt may still have valid download permissions.
        self._job = None
        self._stop = self.worker.cancel

    def _save(self):
        # _run writes each final result through _history, including partial ones.
        pass

    def _worker_state(self):
        job = self._job or {}
        progress = job.get('verification_progress') or {}
        detail = job.get('series_phase') or 'Automatische Cross-Seed-Suche'
        if job.get('rate_limit'):
            detail = self._limit_detail()
        if progress:
            detail += f" · Kandidat {progress['current']} von {progress['total']}"
        self.worker.progress(dict(phase='automation_search', detail=detail, cancellable=True,
            current=self.offset + job.get('current', 0), total=self.total,
            bytes_done=progress.get('bytes_done', 0), bytes_total=progress.get('bytes_total', 0)))

    def _history(self, movie):
        if movie['complete'] and any(c['verification']['status'] == 'unverifiable' for c in movie['candidates']):
            movie.update(complete=False, status='partial')
        return super()._history(movie)

    @staticmethod
    def _batches(proof):
        # Bound retained candidates and private URLs. Keep a series together so
        # a verified multi-season pack can suppress redundant episode requests.
        movies = proof['movies']
        if proof['selection']['library'] == 'sonarr':
            shows = defaultdict(list)
            for row in movies:
                shows[row['raw']['series_id']].append(row)
            yield from shows.values()
        else:
            size = max(1, MAX_JOB_CANDIDATES // MAX_CANDIDATES)
            for start in range(0, len(movies), size):
                yield movies[start:start + size]

    def execute(self, library, movie_ids, tracker_ids, offset, total, pending=None):
        _check_cancel(self._stop)
        self._configured()
        if library not in ('radarr', 'sonarr'):
            raise ClientError('Die automatische Cross-Seed-Suche benötigt Radarr oder Sonarr.')
        if library == 'radarr' and not (self.config.radarr_url and self.config.radarr_api_key):
            raise ClientError('Zuerst Radarr-Adresse und API-Schlüssel konfigurieren.')
        selection = self._selection(movie_ids, tracker_ids, library, episode_only=False)
        self.offset, self.total = offset, total
        self._worker_state()
        _check_cancel(self._stop)
        client = QuiSearchClient(self.config)
        try:
            proof = self._proof(selection, client, cancel=self._stop)
        finally:
            client.close()
        matches = failed = 0
        for rows in self._batches(proof):
            _check_cancel(self._stop)
            batch = dict(proof, movies=rows)
            self._job = self._new_job(batch)
            self._run(batch)
            if pending is not None and self._job['status'] == 'completed':
                pending.collect(batch, self._job, self._refs)
            self._refs.clear()
            _check_cancel(self._stop)
            if self._job.get('rate_limit_exhausted'):
                raise QuiRateLimitError()
            if self._job['status'] == 'failed':
                raise ClientError(self._job['error'] or 'Automatische Cross-Seed-Suche fehlgeschlagen.')
            for movie in self._job['movies']:
                if not movie['complete']:
                    failed += 1
                matches += sum(c['verification']['status'] == 'matched' and c['verification']['film_complete']
                               for c in movie['candidates'])
            self.offset += self._job['current']
        return dict(searched=self.offset - offset, matches=matches, failed=failed)


def run_scheduled_search(config, store, scans, library, movie_ids, tracker_ids, *, offset=0, total=None, pending=None):
    """The caller owns the worker reservation, cancellation and scoped store."""
    return _ScheduledSearch(config, store, scans).execute(library, movie_ids, tracker_ids,
                                                         offset, total or len(movie_ids), pending)
