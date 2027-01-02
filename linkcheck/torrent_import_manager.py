"""Reviewed, one-shot torrent imports using the common scan worker."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hmac
import hashlib
import json
import logging
import secrets
import threading
import time

from . import library_tags
from .clients import ClientError, create_torrent_client as QbitClient
from .history import _text, record_history, worker_event
from .import_path import category_suggestion, tracker_suggestion
from .import_journal import JournalRootMismatch, read_pending_imports, plan_conflicts, journal_identity
from .import_recovery import RECOVERABLE_PHASES, recover_import
from .series_scope import in_scope, pack_in_scope, validate_series_scope
from .torrent_import_plan import _ContentMismatch, prepare_import, series_scope_title
from .torrent_import_fs import ImportError as FilesystemImportError, execute_import
from .torrent_meta import MAX_FILES, parse_torrent
from .scanner import _Cancelled, _check_cancel

logger = logging.getLogger(__name__)


class AutomaticImportError(ClientError):
    """An explicit queue boundary; only stable prewrite mismatches may continue."""
    def __init__(self, message, *, safe_to_continue=False, blocked=False, uncertain=False, movie_blocked=False):
        super().__init__(message)
        self.safe_to_continue = bool(safe_to_continue)
        self.blocked = bool(blocked)
        self.uncertain = bool(uncertain)
        self.movie_blocked = bool(movie_blocked)


class PendingMovieImport(ClientError):
    """A durable unresolved import reserves this movie, hash and its file paths."""
    uncertain = True
    blocked = False
    movie_blocked = True
    safe_to_continue = True

    def __init__(self, message, journal_id):
        super().__init__(message)
        self.journal_id = journal_id


class TorrentImportManager:
    PLAN_SECONDS = 15 * 60

    def __init__(self, config, store, scans, repairs):
        self.config, self.store, self.scans, self.repairs = config, store, scans, repairs
        self._plan = self._result = self._error = None
        self._expires = 0
        self._blocked = False
        self._foreign_journal = None
        self._executing = False
        self._scheduled_instance = None
        self._pending_imports = []
        if config.repair_enabled:
            self._check_journals()

    def _check_journals(self):
        # A live executor owns an intentionally blocking write-ahead journal.
        # It classifies that journal before returning; UI polls must not latch it.
        if self._executing:
            return
        try:
            self._pending_imports = read_pending_imports(self.config)
            self._foreign_journal = None
        except JournalRootMismatch as error:
            # Keep foreign receipts separate from sticky infrastructure failures.
            self._pending_imports = []
            self._foreign_journal = str(error)
        except ClientError as error:
            self._blocked = True
            self._error = str(error)

    def can_switch(self, config, library):
        """Under the scan lock, allow switching *to* the owner of isolated receipts."""
        self._check_journals()
        if self._executing or self._blocked:
            return False
        if not self._foreign_journal:
            return not any(row.get('library', 'radarr') == library for row in self._pending_imports)
        try:
            # Re-read the entire directory against the proposed roots. A mismatch alone
            # is never evidence that the files, paths or torrent connection are safe.
            pending = read_pending_imports(config)
            connection = journal_identity(config, library)['connection_id']
        except ClientError:
            return False
        return bool(pending) and all(row.get('library', 'radarr') == library
                                     and row['connection_id'] == connection for row in pending)

    @contextmanager
    def scheduled(self, config, store):
        """Use the scan's Arr instance without changing the open dashboard or import preview."""
        with self.scans.lock:
            self._check_enabled()
            if self._executing or self._pending_imports or self._plan:
                raise ClientError('Zuerst offene Importe oder Vorschauen abschließen.')
            scoped = TorrentImportManager(config, store, self.scans, self.repairs)
            scoped._scheduled_instance = store.instance
            # Only the scoped executor may inspect the journal during this queue.
            self._executing = True
        try:
            yield scoped
        finally:
            with self.scans.lock:
                self._executing = False
                if scoped._blocked:
                    self._blocked, self._error = True, scoped._error

    def reconfigure(self, config):
        with self.scans.lock:
            if self.scans.state['running']:
                raise ClientError('Einstellungen können erst nach dem laufenden Vorgang geändert werden.')
            self.config = config
            self._plan = self._result = None
            self._expires = 0
            if not self._blocked:
                self._error = None
            if config.repair_enabled or self._foreign_journal:
                self._check_journals()

    def _check_enabled(self, movie_id=None, plan=None):
        if not self.config.repair_enabled:
            raise PermissionError('Torrent-Import ist deaktiviert. REPAIR_ENABLED und den /data-Schreibzugriff aktivieren.')
        if self.repairs.public().get('blocked'):
            raise ClientError('Eine frühere Hardlink-Reparatur muss zuerst geklärt werden.')
        self._check_journals()
        if self._blocked:
            raise ClientError(self._error or 'Ein früherer Torrent-Import muss zuerst geklärt werden.')
        if self._foreign_journal:
            raise ClientError(self._foreign_journal)
        conflicts = plan_conflicts(plan or dict(movie_id=movie_id), self._pending_imports)
        if not conflicts and plan and plan.get('library') == 'sonarr' and plan.get('episode_files'):
            # A pack can include a pending episode even when its primary ID differs.
            conflicts = [row for row in self._pending_imports if row.get('library') == 'sonarr'
                         and row['movie_id'] in plan['episode_files']]
        if conflicts:
            raise PendingMovieImport('Für diese Datei oder diesen Torrent ist ein Import noch ungeklärt. '
                                     + (conflicts[0].get('reason') or 'Den vorhandenen Torrent prüfen.'), conflicts[0]['id'])

    def _isolated_failure(self, error, movie_id, plan=None):
        if (not isinstance(error, (FilesystemImportError, PendingMovieImport))
                or getattr(error, 'movie_blocked', False) is not True
                or getattr(error, 'safe_to_continue', False) is not True
                or getattr(error, 'blocked', False)):
            return False
        self._check_journals()
        if self._blocked or self._foreign_journal:
            return False
        if isinstance(error, PendingMovieImport):
            return any(row['id'] == error.journal_id for row in self._pending_imports)
        return bool(plan_conflicts(plan or dict(movie_id=movie_id), self._pending_imports))

    def _destination(self):
        backend = getattr(self.config, 'torrent_backend', 'qbit')
        return dict(torrent_backend=backend,
                    qui_instance_id=self.config.qui_instance_id if backend == 'qui' else None)

    def _binding(self):
        """Private target identity; no reviewed plan can switch service or instance."""
        config = self.config
        backend = getattr(config, 'torrent_backend', 'qbit')
        connection = ([config.qui_url, config.qui_api_key, config.qui_instance_id] if backend == 'qui'
                      else [config.qbit_url, config.qbit_username, config.qbit_password])
        values = [backend, *connection, config.data_root, config.movie_root, config.torrent_root,
                  getattr(config, 'series_root', ''), getattr(config, 'sonarr_url', ''), getattr(config, 'sonarr_api_key', '')]
        # Keep the original binding for installations without tag rules. A
        # reviewed or armed import must not silently adopt new tag settings.
        for library in ('radarr', 'sonarr'):
            policy = library_tags.binding(self, library)
            if policy:
                values.append([library, policy])
        return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()

    def _assert_binding(self, plan):
        if plan.get('_backend_binding') != self._binding():
            raise ClientError('Torrent-Verbindung oder Zielinstanz wurde seit der Vorschau geändert. Bitte erneut prüfen.')

    @staticmethod
    def _preference_connection(config):
        """Non-secret service scope, stable across credential changes and restarts."""
        backend = getattr(config, 'torrent_backend', 'qbit')
        values = (['v1', backend, config.qui_url.rstrip('/'), config.qui_instance_id]
                  if backend == 'qui' else ['v1', backend, config.qbit_url.rstrip('/')])
        return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()

    def _read_options(self, config):
        client = QbitClient(config)
        try:
            client.login()
            client.import_preflight()
            return client.import_options()
        finally:
            client.close()

    def options(self):
        with self.scans.lock:
            self._check_enabled()
            config = self.config
        result = self._read_options(config)
        with self.scans.lock:
            if self.config is not config:
                raise ClientError('Torrent-Verbindung wurde geändert. Importoptionen neu laden.')
            return dict(result, torrent_root=config.torrent_root, **self._destination(),
                        import_preferences=self.store.import_preferences(self._preference_connection(config)))

    def save_preferences(self, category, connection_id):
        if (not isinstance(category, str) or len(category) > 255
                or any(ord(char) < 32 or ord(char) == 127 for char in category)
                or not isinstance(connection_id, str) or len(connection_id) != 64
                or any(char not in '0123456789abcdef' for char in connection_id)):
            raise ValueError('Kategorie oder Torrent-Verbindung ist ungültig.')
        with self.scans.lock:
            self._check_enabled()
            config = self.config
            if not hmac.compare_digest(connection_id, self._preference_connection(config)):
                raise ClientError('Torrent-Verbindung wurde geändert. Importoptionen neu laden.')
        options = self._read_options(config)
        if category and category not in {row['name'] for row in options['categories']}:
            raise ClientError('Die gewählte Kategorie existiert nicht mehr. Importoptionen neu laden.')
        with self.scans.lock:
            if self.config is not config:
                raise ClientError('Torrent-Verbindung wurde geändert. Importoptionen neu laden.')
            self.store.set_import_preferences(connection_id, category)
            return dict(import_preferences=self.store.import_preferences(connection_id))

    def path_suggestion(self, category, connection_id, *, groups=None, hosts=None):
        if (not isinstance(category, str) or len(category) > 255
                or any(ord(char) < 32 or ord(char) == 127 for char in category)
                or not isinstance(connection_id, str) or len(connection_id) != 64
                or any(char not in '0123456789abcdef' for char in connection_id)):
            raise ValueError('Kategorie oder Torrent-Verbindung ist ungültig.')
        with self.scans.lock:
            self._check_enabled()
            config = self.config
            if not hmac.compare_digest(connection_id, self._preference_connection(config)):
                raise ClientError('Torrent-Verbindung wurde geändert. Importoptionen neu laden.')
        client = QbitClient(config)
        try:
            client.login()
            options = client.import_options()
            result = category_suggestion(config, category, connection_id, options)
            if result is None:
                try:
                    layout = client.import_link_layout() if config.torrent_backend == 'qui' else None
                except ClientError:
                    layout = None  # An unconfirmed Qui layout never supplies a guessed path.
                result = tracker_suggestion(config, category, connection_id, layout, groups=groups, hosts=hosts)
        finally:
            client.close()
        with self.scans.lock:
            if self.config is not config:
                raise ClientError('Torrent-Verbindung wurde geändert. Importoptionen neu laden.')
            return result

    def _validate_qbit(self, plan, *, allow_existing=False):
        service = 'Qui' if getattr(self.config, 'torrent_backend', 'qbit') == 'qui' else 'qBittorrent'
        client = QbitClient(self.config)
        try:
            client.login()
            client.import_preflight()
            options = client.import_options()
            if plan['category'] and plan['category'] not in {row['name'] for row in options['categories']}:
                raise ClientError(f'Die gewählte Kategorie existiert in {service} nicht mehr. Bitte erneut auswählen.')
            if set(plan['tags']) - set(options['tags']):
                raise ClientError(f'Ein gewählter Tag existiert in {service} nicht mehr. Bitte erneut auswählen.')
            if plan.get('infohash') and client.torrent_by_hash(plan['infohash']) is not None:
                if allow_existing:
                    return True
                raise ClientError(f'Dieser Torrent ist bereits in {service} vorhanden. Bitte einen normalen Scan starten.')
            return False
        finally:
            client.close()

    def public(self):
        with self.scans.lock:
            if self.config.repair_enabled:
                self._check_journals()
            if self._plan is not None and time.monotonic() >= self._expires:
                self._plan = None
            plan = None
            if self._plan is not None:
                raw = self._plan
                plan = {key: deepcopy(raw[key]) for key in (
                    'id', 'movie_id', 'torrent_name', 'save_path', 'category', 'tags',
                    'tracker_domains', 'created_at', 'expires_at', 'torrent_backend', 'qui_instance_id')}
                if 'series_scope' in raw:
                    plan['series_scope'] = dict(raw['series_scope'])
                plan.update(title=raw.get('movie_title', ''), library=raw.get('library', 'radarr'),
                            warnings=deepcopy(raw.get('warnings', [])),
                            missing_files=deepcopy(raw.get('missing_files', [])),
                            files=[dict(source=row['source'], target=row['target'], kind=row['kind'],
                                        action='already_linked' if row.get('already_linked') else 'link')
                                   for row in raw['files']])
            secrets_to_hide = [getattr(self.config, key, '') for key in
                               ('radarr_api_key', 'sonarr_api_key', 'qui_api_key', 'qbit_username', 'qbit_password', 'app_password')]
            pending = [dict(id=row['id'], movie_id=row['movie_id'], infohash=row['infohash'],
                            library=row.get('library', 'radarr'),
                            reason=_text(row.get('reason'), 600, secrets_to_hide), phase=row.get('phase', ''))
                       for row in self._pending_imports]
            blocked = self._blocked or bool(self._foreign_journal)
            error = self._error if self._blocked else self._foreign_journal or self._error
            return dict(plan=plan, result=deepcopy(self._result), error=error, blocked=blocked,
                        pending_imports=pending,
                        recovery_warnings=[error] if blocked and error else [])

    def _begin(self, kind, movie_id, title, worker, *args, library='radarr'):
        self.scans.cancel.clear()
        self.scans.state = dict(running=True, phase=kind, kind=kind, current=0, total=0,
                                detail='Torrent-Import wird vorbereitet.', error=None,
                                cancel_requested=False, cancellable=True, bytes_done=0, bytes_total=0,
                                movie_id=movie_id, movie_title=title, library=library)
        self.scans.thread = threading.Thread(target=self._run, args=(worker, *args), daemon=True,
                                            name='linkcheck-import')
        self.scans.thread.start()

    def start_plan(self, movie_id, torrent_bytes, save_path, category, tags, *, library='radarr', series_scope=None):
        with self.scans.lock:
            self._check_enabled(plan=dict(movie_id=movie_id, library=library))
            if self.scans.state['running']:
                return False
            if library == 'sonarr' and not self.config.public()['sonarr_configured']:
                raise ClientError('Sonarr ist nicht vollständig konfiguriert.')
            saved = (self.store.snapshot(library) or {}).get('movies', [])
            if series_scope is not None:
                if library != 'sonarr' or movie_id is not None:
                    raise ClientError('Entweder eine Sonarr-Serie, eine Staffel oder eine einzelne Folge auswählen.')
                series_scope = validate_series_scope(series_scope)
                show = next((row for row in saved if in_scope(row, series_scope) and row.get('path')), None)
                if show is None:
                    raise ClientError('Keine Episodendatei für diese Auswahl im Sonarr-Scan vorhanden.')
                title = series_scope_title(show, series_scope)
            else:
                movie = next((row for row in saved if row.get('id') == movie_id), None)
                if movie is None:
                    raise KeyError(movie_id)
                if not movie.get('path'):
                    raise ClientError('Für diesen Film ist keine lokale Filmdatei hinterlegt.')
                title = movie.get('title')
            self._plan = self._result = self._error = None
            self._begin('import_plan', movie_id, title, self._prepare,
                        movie_id, torrent_bytes, save_path, category, list(tags), library, series_scope, library=library)
            return True

    def start_apply(self, plan_id):
        with self.scans.lock:
            self._check_enabled()
            if self.scans.state['running']:
                return False
            if self._plan is None or time.monotonic() >= self._expires:
                self._plan = None
                raise ClientError('Der Importplan ist abgelaufen. Bitte erneut prüfen.')
            if not hmac.compare_digest(self._plan['id'].encode(), plan_id.encode()):
                raise ClientError('Importplan nicht gefunden. Bitte erneut prüfen.')
            try:
                self._assert_binding(self._plan)
            except ClientError:
                self._plan = None
                self._expires = 0
                raise
            plan = self._plan
            self._check_enabled(plan=plan)
            self._plan = self._result = self._error = None
            self._begin('import_apply', plan['movie_id'], plan.get('movie_title'), self._apply, plan,
                        library=plan.get('library', 'radarr'))
            return True

    def _progress(self, data):
        update = dict(data)
        if update.get('phase') in {'import_commit', 'import_add', 'import_recheck', 'import_start', 'import_cleanup'}:
            update['cancellable'] = False
        self.scans.progress(update)

    def start_recovery(self, journal_id):
        """Reserve the existing worker for one explicitly selected pending import."""
        if (not isinstance(journal_id, str) or len(journal_id) != 32
                or any(char not in '0123456789abcdef' for char in journal_id)):
            raise ValueError('Ein gültiges Importjournal auswählen.')
        with self.scans.lock:
            self._check_enabled()
            if self.scans.state['running']:
                return False
            journal = next((row for row in self._pending_imports if row['id'] == journal_id), None)
            if journal is None:
                raise KeyError(journal_id)
            if journal['phase'] not in RECOVERABLE_PHASES:
                raise ClientError('Dieser Import benötigt zuerst eine manuelle Prüfung; seine gestoppte Torrent-Anlage ist nicht bestätigt.')
            library = journal.get('library', 'radarr')
            if journal['connection_id'] != journal_identity(self.config, library)['connection_id']:
                raise ClientError('Die Torrent-Verbindung stimmt nicht mit dem offenen Import überein.')
            if plan_conflicts(journal, [row for row in self._pending_imports if row['id'] != journal_id]):
                raise ClientError('Ein weiteres Importjournal überschneidet sich mit diesem Torrent oder seinen Dateien.')
            movie = next((row for row in (self.store.snapshot(library) or {}).get('movies', [])
                          if row.get('id') == journal['movie_id']), {})
            plan = dict(deepcopy(journal), movie_title=movie.get('title', ''),
                        _backend_binding=self._binding(), **self._destination())
            self._plan = self._result = self._error = None
            self._begin('import_recover', journal['movie_id'], plan['movie_title'], self._recover, plan, library=library)
            return True

    def _recover(self, plan):
        self._assert_binding(plan)
        result = self._execute_plan(plan, self._progress, self.scans.cancel, recovery=True)
        if isinstance(result, dict) and result.get('cancelled'):
            return False
        if (not isinstance(result, dict) or result.get('verified') is not True
                or result.get('recovered') is not True or result.get('started') is not True
                or result.get('stopped') is not False or result.get('complete') is not True):
            raise FilesystemImportError('Die Wiederaufnahme konnte nicht sicher bestätigt werden. Torrent und Importjournal prüfen.', uncertain=True)
        # Journal files keep their original content proofs, but need not contain
        # old display metadata. Amend only the exact movie file still in the scan.
        with self.store.lock:
            snapshot = self.store.snapshot(plan.get('library', 'radarr')) or {}
            videos = {row.get('path') for row in snapshot.get('movies', [])
                      if plan.get('library') == 'sonarr' or row.get('id') == plan['movie_id']}
            files = [dict(row, kind='video' if row['source'] in videos else 'sidecar')
                     for row in plan['files']]
        display_plan = dict(plan, files=files, tracker_domains=result.get('tracker_domains', []),
                            torrent_name=result.get('torrent_name') or plan['movie_title'])
        public = self._completed_result(display_plan, result)
        public.update(recovered=True, already_started=result.get('already_started') is True)
        with self.scans.lock:
            self._check_journals()
            self._result = public
        return True

    def _fresh_plan(self, movie_id, torrent_bytes, save_path, category, tags, library='radarr', series_scope=None):
        with self.scans.lock:
            self._check_enabled(plan=dict(movie_id=movie_id, library=library))
            tags = library_tags.import_tags(self.scans, library, tags)
        # Fail fast on stale options or incompatible qBit settings before reading a large movie.
        self._validate_qbit(dict(category=category, tags=tags))
        options = {'library': 'sonarr'} if library == 'sonarr' else {}
        if series_scope is not None:
            options['series_scope'] = series_scope
        plan = prepare_import(self.config, self.store, movie_id, torrent_bytes, save_path, category,
                              tags, self._progress, self.scans.cancel, **options)
        if not self.scans.cancel.is_set():
            with self.scans.lock:
                self._check_enabled(plan=plan)
            self._validate_qbit(plan)
        return plan

    def _prepare(self, *args):
        plan = self._fresh_plan(*args)
        with self.scans.lock:
            if self.scans.cancel.is_set():
                return False
            now = time.time()
            plan.update(id=secrets.token_urlsafe(32),
                        created_at=datetime.fromtimestamp(now, timezone.utc).isoformat(),
                        expires_at=datetime.fromtimestamp(now + self.PLAN_SECONDS, timezone.utc).isoformat(),
                        _backend_binding=self._binding(), **self._destination())
            self._expires = time.monotonic() + self.PLAN_SECONDS
            self._plan = plan
            if 'series_scope' in plan:
                self.scans.state['movie_id'] = plan['movie_id']
            return True

    def _apply(self, plan):
        self._assert_binding(plan)
        scope = plan.get('series_scope')
        fresh = self._fresh_plan(None if scope else plan['movie_id'], plan['torrent_bytes'], plan['save_path'],
                                 plan['category'], plan['tags'], plan.get('library', 'radarr'), scope)
        if self.scans.cancel.is_set():
            return False
        keys = ('source', 'target', 'relative_path', 'length', 'kind', 'source_signature', 'sha256', 'already_linked',
                'torrent_anchor')
        def claims(value):
            return [tuple(row.get(key) for key in keys) for row in value.get('files', [])]
        if (claims(fresh) != claims(plan) or fresh.get('missing_files', []) != plan.get('missing_files', [])
                or any(fresh.get(key) != plan.get(key) for key in
                ('infohash', 'tracker_domains', 'save_path', 'category', 'tags', 'library', 'movie_id',
                 'episode_files', 'series_scope', 'series_folder', 'episode_mapping'))):
            raise ClientError('Dateien oder Importangaben haben sich seit der Vorschau geändert. Bitte erneut prüfen.')
        result = self._execute_plan(plan, self._progress, self.scans.cancel)
        if not isinstance(result, dict):
            raise FilesystemImportError('Der Import lieferte keinen bestätigten Abschluss. Torrent und Importjournal prüfen.', uncertain=True)
        if result.get('cancelled'):
            return False
        if result.get('verified') is not True or result.get('started') is not True or result.get('stopped') is not False:
            raise FilesystemImportError('Der Import konnte nicht vollständig bestätigt werden. Bitte den Torrent in der gewählten Verbindung prüfen.', uncertain=True)
        public = self._completed_result(plan, result)
        with self.scans.lock:
            self._result = public
        return True

    def _execute_plan(self, plan, progress, cancel, *, recovery=False):
        with self.scans.lock:
            self._executing = True
        try:
            return (recover_import(self.config, plan['id'], progress, cancel) if recovery
                    else execute_import(self.config, plan, progress, cancel))
        except FilesystemImportError:
            raise
        except Exception as error:
            # Unknown failures can occur even after the client's add/start ACK
            # (for example during connection cleanup). Never treat those as local.
            message = (_text(str(error), 600, [getattr(self.config, key, '') for key in
                       ('radarr_api_key', 'sonarr_api_key', 'qui_api_key', 'qbit_username', 'qbit_password', 'app_password')])
                       if isinstance(error, ClientError) else
                       'Der Importstatus konnte nach der Client-Übergabe nicht sicher bestätigt werden. Verbindung und Import prüfen.')
            raise FilesystemImportError(message, uncertain=True) from None
        finally:
            with self.scans.lock:
                self._executing = False

    def _completed_result(self, plan, result):
        public = {key: deepcopy(result.get(key)) for key in (
            'verified', 'linked_count', 'already_linked_count', 'save_path', 'category', 'tags', 'started', 'stopped',
            'complete', 'progress', 'missing_nfo_count', 'missing_subtitle_count', 'message')}
        public.update(movie_id=plan['movie_id'], title=plan.get('movie_title', ''),
                      library=plan.get('library', 'radarr'),
                      torrent_backend=plan['torrent_backend'], qui_instance_id=plan['qui_instance_id'])
        if 'series_scope' in plan:
            public['series_scope'] = dict(plan['series_scope'])
        try:
            observed = result.get('tracker_domains')
            if not isinstance(observed, list) or not all(isinstance(domain, str) for domain in observed):
                raise ValueError('Missing observed trackers')
            confirmed = sorted(set(observed) & set(plan['tracker_domains']))
            self._update_movie(dict(plan, tracker_domains=confirmed, complete=result.get('complete') is True))
        except Exception as error:
            logger.error('Import snapshot refresh failed (%s)', type(error).__name__)
            public['message'] = 'Videodateien vollständig geprüft und Torrent gestartet. Bitte die Anzeige mit einem normalen Scan aktualisieren.'
        return public

    def _automatic_episodes(self, movie_id, scope, episode_files):
        """Bind the candidate to its exact, previously verified Sonarr file IDs."""
        if not self.config.public()['sonarr_configured']:
            raise ClientError('Sonarr ist nicht vollständig konfiguriert.')
        if (not isinstance(episode_files, list) or not 1 <= len(episode_files) <= MAX_FILES
                or any(type(i) is not int or i <= 0 for i in episode_files)
                or len(set(episode_files)) != len(episode_files)):
            raise ClientError('Die bestätigten Sonarr-Dateien sind nicht eindeutig.')
        if scope is not None:
            scope = validate_series_scope(scope)
            if movie_id is not None:
                raise ClientError('Entweder ein Sonarr-Paket oder eine einzelne Folge auswählen.')
        elif type(movie_id) is not int or episode_files != [movie_id]:
            raise ClientError('Die Einzelfolge stimmt nicht mit der bestätigten Datei überein.')
        ids = set(episode_files)
        saved = (self.store.snapshot('sonarr') or {}).get('movies', [])
        rows = [row for row in saved if row.get('id') in ids]
        if (len(rows) != len(ids) or {row['id'] for row in rows} != ids
                or any(type(row.get('id')) is not int or not row.get('path') for row in rows)
                or scope and not pack_in_scope(rows, scope)):
            raise ClientError('Bestätigte Episodendateien fehlen im Sonarr-Scan oder gehören zu einer anderen Auswahl.')
        return scope, rows

    def execute_automatic(self, movie_id, torrent_bytes, save_path, category, tags,
                          progress, cancel, expected_binding, prewrite_guard=None, *,
                          library='radarr', series_scope=None, verified_hash=None, episode_files=None):
        """One fresh import under the caller's reserved search worker, without a UI plan."""
        started = time.monotonic()
        context = dict(kind='import_plan', movie_id=movie_id, movie_title='', library=library)
        selection = dict(library=library, movie_id=movie_id)
        options = {}
        plan = public = failure = None
        status, message, stage = 'error', None, 'preflight'
        executor_entered = False
        config = self.config

        def guarded_binding():
            with self.scans.lock:
                self._check_enabled(plan=plan or selection)
                if (self.config is not config or not isinstance(expected_binding, str)
                        or expected_binding != self._binding()):
                    raise ClientError('Die freigegebene Importverbindung wurde geändert. Autoimport wurde angehalten.')
                state = self.scans.state
                reserved = (state.get('kind') == 'qui_search' if self._scheduled_instance is None else
                            state.get('kind') == 'scan' and state.get('phase') == 'qui_auto_import'
                            and state.get('scheduled_instance') == self._scheduled_instance
                            and self.store.library == library)
                if not state.get('running') or not reserved or state.get('library', library) != library:
                    raise ClientError('Autoimport benötigt den reservierten Suchvorgang.')

        def report(update):
            update = dict(update)
            if update.get('phase') in {'import_commit', 'import_add', 'import_recheck', 'import_start', 'import_cleanup'}:
                update['cancellable'] = False
            else:
                update.setdefault('cancellable', True)
            (progress or self.scans.progress)(update)

        def passive_result(state, text):
            return dict(status=state, movie_id=context['movie_id'], library=library, title=context['movie_title'],
                        verified=False, started=False, stopped=None, linked_count=0,
                        already_linked_count=0, blocked=False, message=text, **self._destination())

        try:
            guarded_binding()
            _check_cancel(cancel)
            if library == 'sonarr':
                series_scope, episodes = self._automatic_episodes(movie_id, series_scope, episode_files)
                episode_files = sorted(episode_files)
                selection['episode_files'] = episode_files
                context.update(movie_id=episodes[0]['id'], movie_title=series_scope_title(episodes[0], series_scope)
                               if series_scope else episodes[0].get('title') or '')
                options = dict(library=library, series_scope=series_scope)
            elif library == 'radarr' and series_scope is None and verified_hash is None and episode_files is None:
                with self.store.lock:
                    movies = [row for row in (self.store.snapshot() or {}).get('movies', []) if row.get('id') == movie_id]
                if len(movies) == 1:
                    context['movie_title'] = movies[0].get('title') or ''
            else:
                raise ClientError('Die Autoimport-Auswahl passt nicht zur Bibliothek.')
            metadata = parse_torrent(torrent_bytes)
            if library == 'sonarr' and (verified_hash != metadata['infohash'] or not metadata['tracker_domains']):
                raise ClientError('Der Torrent entspricht nicht dem bestätigten Sonarr-Treffer.')
            tags = library_tags.import_tags(self, library, tags)
            selection.update(category=category, tags=tags, infohash=metadata['infohash'])
            guarded_binding()
            existing = self._validate_qbit(selection, allow_existing=True)
            guarded_binding()
            if existing:
                public = passive_result('already_exists', 'Dieser Torrent ist bereits vorhanden. Es wurde nichts geändert.')
            else:
                _check_cancel(cancel)
                stage = 'prepare'
                plan = prepare_import(config, self.store, movie_id, torrent_bytes, save_path, category,
                                      list(tags), report, cancel, **options)
                _check_cancel(cancel)
                if self._scheduled_instance is not None and plan.get('missing_files'):
                    raise ClientError('Beim Auto-Import müssen auch alle Begleitdateien bestätigt sein.')
                if library == 'sonarr':
                    sources = sorted(f['source'] for f in plan['files'] if f['kind'] == 'video')
                    if (plan.get('library') != library or plan.get('series_scope') != series_scope
                            or plan.get('infohash') != verified_hash or plan.get('movie_id') not in episode_files
                            or plan.get('episode_files') != episode_files
                            or sources != sorted(row['path'] for row in episodes)):
                        raise ClientError('Der Importplan weicht von den bestätigten Sonarr-Dateien ab. Erneut suchen.')
                    context['movie_id'] = plan['movie_id']
                plan.update(_backend_binding=expected_binding, **self._destination())
                context['movie_title'] = plan.get('movie_title') or context['movie_title']
                self._assert_binding(plan)
                stage = 'prewrite'
                guarded_binding()
                existing = self._validate_qbit(plan, allow_existing=True)
                guarded_binding()
                if existing:
                    public = passive_result('already_exists', 'Dieser Torrent wurde zwischenzeitlich angelegt. Es wurde nichts geändert.')
                else:
                    if prewrite_guard is not None and prewrite_guard() is False:
                        raise ClientError('Die Autoimport-Freigabe ist nicht mehr aktuell.')
                    guarded_binding()
                    _check_cancel(cancel)
                    context['kind'] = 'import_apply'
                    executor_entered = True
                    result = self._execute_plan(plan, report, cancel)
                    if result.get('cancelled') is True and result.get('verified') is False and result.get('started') is not True:
                        public = passive_result('cancelled', 'Autoimport vor der Übernahme abgebrochen.')
                    elif (result.get('verified') is True and result.get('started') is True
                          and result.get('stopped') is False):
                        public = dict(self._completed_result(plan, result), status='imported', blocked=False)
                    else:
                        raise AutomaticImportError('Der Autoimport konnte nicht sicher bestätigt werden. Torrent und Importjournal manuell prüfen.',
                                                   blocked=True, uncertain=True)
            status = 'cancelled' if public['status'] == 'cancelled' else 'success'
            if library == 'sonarr':
                public['episode_files'] = episode_files
                if series_scope:
                    public['series_scope'] = dict(series_scope)
        except Exception as error:
            if not executor_entered and (isinstance(error, _Cancelled) or cancel is not None and cancel.is_set()):
                public = passive_result('cancelled', 'Autoimport vor der Übernahme abgebrochen.')
                status = 'cancelled'
            else:
                secrets_to_hide = [getattr(config, key, '') for key in
                                   ('radarr_api_key', 'sonarr_api_key', 'qui_api_key', 'qbit_username', 'qbit_password', 'app_password')]
                message = (_text(str(error), 600, secrets_to_hide) if isinstance(error, (ClientError, PermissionError))
                           else 'Autoimport fehlgeschlagen. Den aktuellen Vorgang vor weiteren Importen prüfen.')
                uncertain = bool(getattr(error, 'uncertain', False) or executor_entered
                                 and not isinstance(error, (FilesystemImportError, AutomaticImportError)))
                with self.scans.lock:
                    isolated = self._isolated_failure(error, movie_id, plan)
                blocked = bool(getattr(error, 'blocked', False) or uncertain and not isolated)
                safe = (isolated or stage == 'prepare' and not executor_entered and isinstance(error, _ContentMismatch)
                        or isinstance(error, FilesystemImportError) and not uncertain and not blocked
                        and getattr(error, 'safe_to_continue', False) is True)
                if blocked:
                    with self.scans.lock:
                        self._blocked, self._error = True, message
                failure = AutomaticImportError(message, safe_to_continue=safe, blocked=blocked,
                                               uncertain=uncertain, movie_blocked=isolated)
                raise failure from None
        finally:
            event = worker_event('import', context, status, time.monotonic() - started,
                                 plan=plan, result=public, error=message)
            event['title'] += ' · automatisch'
            if library == 'sonarr' and series_scope:
                event['details']['scope'] = 'series'
            event['details']['blocked'] = self._blocked
            event['details']['movie_blocked'] = bool(failure and failure.movie_blocked)
            if public is not None and public['status'] == 'already_exists':
                event['summary'] = public['message']
            history_id = record_history(self.store, event, config)
            if failure is not None and not (type(history_id) is int and history_id > 0):
                failure.safe_to_continue = False
                failure.args = (str(failure) + ' History konnte nicht gespeichert werden; weitere Autoimporte wurden angehalten.',)
            if public is not None:
                public.update(history_saved=type(history_id) is int and history_id > 0,
                              halt_queue=not (type(history_id) is int and history_id > 0))
                if public['halt_queue']:
                    public['message'] += ' History konnte nicht gespeichert werden; weitere Autoimporte wurden angehalten.'
        return public

    def _update_movie(self, plan):
        with self.store.lock:
            library = plan.get('library', 'radarr')
            snapshot = self.store.snapshot(library)
            videos = {row['source'] for row in plan['files'] if row['kind'] == 'video'}
            movies = [row for row in snapshot['movies'] if row.get('path') in videos
                      and (library == 'sonarr' or row.get('id') == plan['movie_id'])]
            if len(movies) != len(videos) or not any(row.get('id') == plan['movie_id'] for row in movies):
                raise ValueError('Snapshot path changed')
            if plan.get('episode_files') and sorted(m['id'] for m in movies) != plan['episode_files']:
                raise ValueError('Snapshot episode IDs changed')
            self.store.register_trackers(plan['tracker_domains'])
            for domain in plan['tracker_domains']:
                for movie in movies:
                    movie.setdefault('statuses', {})[domain] = dict(
                        status='linked', reason=('Hardlink zur importierten Datei bestätigt. Torrent vollständig geprüft und gestartet.'
                            if plan.get('complete') is True else
                            'Hardlink zur vollständig geprüften Videodatei bestätigt. Nur vorgemerkte NFO und Untertitel dürfen nachgeladen werden.'),
                        torrent_names=[plan['torrent_name']])
                # Only amend known inventories; do not turn an incomplete library scan into a complete one.
                inventory = snapshot.get('tracker_torrents', {}).get(domain)
                if isinstance(inventory, list):
                    snapshot['tracker_torrents'][domain] = sorted(set(inventory) | {plan['infohash']})
                    snapshot.setdefault('tracker_counts', {})[domain] = len(snapshot['tracker_torrents'][domain])
            for movie in movies:
                movie['imported_at'] = datetime.now(timezone.utc).isoformat()
            self.store.set_snapshot(snapshot, library)

    def _run(self, worker, *args):
        started = time.monotonic()
        context = dict(self.scans.state)
        status = 'error'
        history_plan = args[0] if args and isinstance(args[0], dict) else None
        try:
            success = worker(*args)
            with self.scans.lock:
                if self.scans.state.get('kind') == 'import_plan' and self.scans.cancel.is_set():
                    self._plan = None
                    success = False
                status = 'success' if success else 'cancelled'
                self.scans.progress(dict(phase='complete' if success else 'cancelled',
                    detail=('Importplan bereit.' if self._plan else 'Torrent-Import abgeschlossen.') if success else 'Torrent-Import abgebrochen.'))
        except Exception as error:
            with self.scans.lock:
                if (self.scans.cancel.is_set() and self.scans.state.get('cancellable', True)
                        and not getattr(error, 'blocked', False)):
                    status = 'cancelled'
                    self.scans.progress(dict(phase='cancelled', detail='Torrent-Import abgebrochen.'))
                else:
                    self._error = str(error) if isinstance(error, ClientError) else 'Torrent-Import fehlgeschlagen. Zugriffsrechte und Pfade prüfen.'
                    isolated = self._isolated_failure(error, context.get('movie_id'), history_plan)
                    if getattr(error, 'blocked', False) or getattr(error, 'uncertain', False) and not isolated:
                        self._blocked = True
                    self.scans.state.update(phase='error', error=self._error)
                    if not isinstance(error, ClientError):
                        logger.error('Import failed (%s)', type(error).__name__)
        finally:
            with self.scans.lock:
                if self._plan and self._plan.get('series_scope'):
                    context['movie_id'] = self._plan['movie_id']
                event = worker_event('import', context, status, time.monotonic() - started,
                                     plan=self._plan or history_plan, result=self._result, error=self._error)
                event['details']['blocked'] = self._blocked
                event['details']['movie_blocked'] = any(row['movie_id'] == context.get('movie_id')
                                                        and row.get('library', 'radarr') == context.get('library', 'radarr')
                                                        for row in self._pending_imports)
                record_history(self.store, event, self.config)
                self.scans.state['running'] = False
