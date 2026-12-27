"""Read-only, live-verified plans for replacing copies with hardlinks."""

from collections import defaultdict
import os
from pathlib import Path, PurePosixPath
import re
import stat

from .clients import ClientError, create_torrent_client as QbitClient, RadarrClient
from .config import validate_series_root
from .sonarr import SonarrClient
from .series_scope import in_scope, series_scope_title, validate_series_scope
from .tracker_groups import project_snapshot
from .scanner import (_Cancelled, _FileError, _check_cancel, _complete, _domain,
                      _has_movie_file, _hash_file, _inspect, _number, _path_key,
                      _radarr_file, _torrent_path, _under)


_VIDEO = {'.mkv', '.mp4', '.m4v', '.avi', '.mov', '.ts', '.m2ts', '.wmv', '.mpg', '.mpeg', '.webm'}
_SUBTITLE = {'.srt', '.ass', '.ssa', '.sub', '.idx', '.sup', '.vtt'}
_STABLE_STATES = {'uploading', 'stalledUP', 'pausedUP', 'stoppedUP', 'forcedUP', 'queuedUP'}
_LANGUAGES = {
    'de', 'deu', 'ger', 'german', 'deutsch', 'en', 'eng', 'english', 'fr', 'fra', 'fre', 'french',
    'es', 'spa', 'spanish', 'it', 'ita', 'italian', 'pt', 'por', 'portuguese', 'br', 'brazilian',
    'nl', 'nld', 'dut', 'dutch', 'pl', 'pol', 'polish', 'ru', 'rus', 'russian', 'ja', 'jpn',
    'japanese', 'ko', 'kor', 'korean', 'zh', 'zho', 'chi', 'chinese', 'ar', 'ara', 'arabic',
    'tr', 'tur', 'turkish', 'sv', 'swe', 'swedish', 'no', 'nor', 'norwegian', 'da', 'dan',
    'danish', 'fi', 'fin', 'finnish', 'cs', 'ces', 'cze', 'czech', 'hu', 'hun', 'hungarian',
    'el', 'ell', 'gre', 'greek', 'ro', 'ron', 'rum', 'romanian', 'uk', 'ukr', 'ukrainian',
    'he', 'heb', 'hebrew', 'hi', 'hin', 'hindi', 'th', 'tha', 'thai', 'vi', 'vie', 'vietnamese',
    'id', 'ind', 'indonesian', 'ms', 'msa', 'may', 'malay', 'hr', 'hrv', 'croatian', 'sr',
    'srp', 'serbian', 'bg', 'bul', 'bulgarian', 'sk', 'slk', 'slovak', 'sl', 'slv', 'slovenian',
    'us', 'gb', 'au', 'ca', 'at', 'ch', 'mx', 'latino', 'latam', 'hans', 'hant', 'chs', 'cht',
    'forced', 'sdh', 'cc', 'default', 'full', 'signs', 'songs', 'foreign', 'hi',
}


def _sample(path):
    return any(re.search(r'(^|[ ._-])samples?($|[ ._-])', part, re.IGNORECASE) for part in path.parts)


def _language_suffix(value):
    tokens = [part for part in re.split(r'[ ._-]+', value) if part]
    return bool(tokens) and all(part.casefold() in _LANGUAGES for part in tokens)


def _sidecar_suffix(sidecar, video, videos):
    """Return a safe suffix or None for an unrelated sidecar; never guess a film."""
    if _sample(sidecar):
        return None
    stem, video_stem = sidecar.stem, video.stem
    own = stem.casefold() == video_stem.casefold()
    suffix = ''
    if not own and stem.casefold().startswith(video_stem.casefold()):
        suffix = stem[len(video_stem):]
        own = bool(suffix) and suffix[0] in '. _-' and _language_suffix(suffix)
    if own:
        if sum(item.stem.casefold() == video_stem.casefold() for item in videos) != 1:
            raise ClientError(f'Begleitdatei nicht eindeutig einem Film zuzuordnen: {sidecar.name}')
        return suffix
    # A named NFO for another film is not a generic NFO for this one.
    for other in videos:
        rest = stem[len(other.stem):] if stem.casefold().startswith(other.stem.casefold()) else None
        if rest == '' or (rest and rest[0] in '. _-' and _language_suffix(rest)):
            return None
    in_subs = any(part.casefold() in {'subs', 'subtitles'} for part in sidecar.parent.parts)
    if sidecar.suffix.casefold() == '.nfo':
        if len(videos) != 1:
            raise ClientError(f'NFO-Zuordnung bei mehreren Filmdateien unklar: {sidecar.name}')
        return ''
    if not _language_suffix(stem):
        return None
    if len(videos) != 1:
        raise ClientError(f'Untertitel-Zuordnung bei mehreren Filmdateien unklar: {sidecar.name}')
    # Keep a language directory when a generic "forced.srt" lives below it.
    parent_language = sidecar.parent.name
    if in_subs and _language_suffix(parent_language) and parent_language.casefold() not in stem.casefold().split('.'):
        stem = parent_language + '.' + stem
    return '.' + stem


class _Planner:
    def __init__(self, config, store, progress, cancel, library='radarr'):
        self.store, self.progress, self.cancel = store, progress, cancel
        self.data = Path(config.data_root).absolute()
        self.movies = Path(config.series_root if library == 'sonarr' else config.movie_root).absolute()
        self.torrents = Path(config.torrent_root).absolute()
        if library == 'sonarr':
            try:
                validate_series_root(self.data, self.movies, Path(config.movie_root).absolute(), self.torrents)
            except ValueError as exc:
                raise ClientError(str(exc)) from None
        if any('..' in path.parts for path in (self.data, self.movies, self.torrents)) or not all(
                _under(path, self.data) for path in (self.movies, self.torrents)):
            raise ClientError('Film- und Torrent-Ordner müssen im freigegebenen Datenordner liegen.')

    @staticmethod
    def directory(path):
        """Reject symlinks/reparse points in every ancestor, including above DATA_ROOT."""
        current = Path(path.anchor)
        for component in path.parts[1:]:
            current /= component
            st = os.lstat(current)
            if (not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode)
                    or getattr(st, 'st_file_attributes', 0) & 0x400):
                raise ClientError('Unsicherer übergeordneter Pfad: symbolische Verknüpfungen sind nicht erlaubt.')

    def inspect(self, path, source=False):
        path = Path(path)
        self.directory(path.parent)
        return _inspect(path, self.data, (self.torrents if source else self.movies,))

    def target(self, path):
        self.directory(path.parent)
        try:
            os.lstat(path)
        except FileNotFoundError:
            return None
        return self.inspect(path)

    def digest(self, file):
        _check_cancel(self.cancel)
        self.progress(dict(phase='repair_plan', current=0, total=1,
                           detail=f'Inhalt prüfen: {file.path.name}'))
        return _hash_file(file, self.store, self.cancel, lambda done, total: self.progress(dict(
            phase='repair_plan', current=0, total=1, detail=f'SHA-256: {file.path.name}',
            bytes_done=done, bytes_total=total)))

    def pair(self, source, target_path, kind, expected_digest=None):
        _check_cancel(self.cancel)
        target = self.target(target_path)
        parent_stat = os.stat(target_path.parent, follow_symlinks=False)
        if source.st.st_dev != parent_stat.st_dev:
            raise ClientError('Quelle und Ziel liegen auf verschiedenen Dateisystemen; kein Hardlink möglich.')
        same = target is not None and source.identity == target.identity
        if target is not None and target.st.st_nlink > 1 and not same:
            raise ClientError(f'Zielkonflikt: {target_path.name} besitzt bereits andere Hardlinks.')
        digest = expected_digest or self.digest(source)
        if target is not None and not same:
            if target.st.st_size != source.st.st_size or self.digest(target) != digest:
                raise ClientError(f'Zielkonflikt: {target_path.name} hat einen anderen Inhalt und wird nicht überschrieben.')
        return dict(kind=kind, source=str(source.path), target=str(target_path),
                    source_signature=source.signature, target_signature=target.signature if target else None,
                    sha256=digest, already_linked=same)

    def validate(self, files):
        for item in files:
            _check_cancel(self.cancel)
            source = self.inspect(item['source'], True)
            if source.signature != item['source_signature']:
                raise ClientError('Eine Quelldatei wurde während der Planung verändert. Erneut vorbereiten.')
            target = self.target(Path(item['target']))
            if (target.signature if target else None) != item['target_signature']:
                raise ClientError('Eine Zieldatei wurde während der Planung verändert. Erneut vorbereiten.')
            if target is not None and target.st.st_nlink > 1 and target.identity != source.identity:
                raise ClientError(f'Zielkonflikt: {target.path.name} besitzt bereits andere Hardlinks.')


def series_copies(snapshot, tracker, scope):
    """Select SHA-confirmed files, using the same logical tracker as the UI."""
    rows = [row for row in (snapshot or {}).get('movies', []) if in_scope(row, scope)]
    if not rows:
        raise KeyError('Serie oder Staffel fehlt in der Auswertung.')
    projected = project_snapshot(dict(movies=rows), [tracker])
    copies = [row for row in projected['movies']
              if row['statuses'][tracker['id']]['status'] == 'copy']
    if not copies:
        raise ClientError('Keine SHA-bestätigten Kopien für diesen Tracker. Zuerst einen SHA-Scan starten.')
    ids = {row.get('id') for row in copies}
    if (any(type(i) is not int or i <= 0 for i in ids) or len(ids) != len(copies)
            or sum(row.get('id') in ids for row in snapshot['movies']) != len(ids)):
        raise ClientError('Die Episodendateien sind nicht eindeutig. Bitte Sonarr erneut scannen.')
    return copies


def _live_target(planner, old, rows, series):
    movie_id = old['id']
    if not isinstance(old.get('path'), str) or not old['path']:
        raise ClientError('Datei fehlt in der gespeicherten Auswertung. Zuerst normal scannen.')
    matches = [item for item in rows if item.get('id') == movie_id]
    if len(matches) != 1:
        raise ClientError('Mediendatei wurde nicht eindeutig gefunden.')
    movie = matches[0]
    episode_claim = None
    if series:
        episode_claim = {key: movie.get(key) for key in ('series_id', 'tvdb_id', 'season', 'episodes')}
        if not episode_claim['episodes'] or any(old.get(key) != value for key, value in episode_claim.items()):
            raise ClientError('Die Episodenzuordnung hat sich geändert. Bitte Sonarr erneut scannen.')
    movie_file, path = _radarr_file(movie)
    if not path or not _has_movie_file(movie, movie_file):
        raise ClientError('Sonarr meldet keine aktuelle Episodendatei.' if series else 'Radarr meldet keine aktuelle Filmdatei.')
    if _path_key(path) != _path_key(old['path']):
        raise ClientError('Der Dateipfad hat sich geändert. Zuerst normal scannen.')
    if series and (Path(path).suffix.casefold() not in _VIDEO or
                   sum(_path_key(_radarr_file(row)[1]) == _path_key(path) for row in rows) != 1):
        raise ClientError('Sonarr meldet keinen eindeutigen Videopfad für diese Folge.')
    target = planner.inspect(path)
    if target.st.st_size <= 0:
        raise ClientError('Die Videodatei ist leer.')
    return movie, episode_claim, target


def _sources(qbit, hosts, cancel, failures, names=None, *, only_hash=None):
    """Read each matching torrent once, even for an entire series."""
    if only_hash is None:
        torrents = sorted(qbit.torrents(), key=lambda item: (str(item.get('hash', '')), str(item.get('name', ''))))
    else:
        torrent = qbit.torrent_by_hash(only_hash)
        if not torrent or str(torrent.get('hash', '')).lower() != only_hash:
            raise ClientError('Die Torrent-Zuordnung hat sich seit dem Scan geändert.')
        torrents = [torrent]
    for torrent in torrents:
        _check_cancel(cancel)
        torrent_hash = torrent.get('hash')
        if not torrent_hash:
            continue
        if names is not None and str(torrent.get('name') or 'Torrent').strip() not in names:
            continue
        try:
            domains = sorted({host for item in qbit.trackers(torrent_hash) if (host := _domain(item.get('url')))})
        except ClientError as error:
            failures.append(str(error))
            continue
        if not hosts.intersection(domains):
            continue
        if torrent.get('state') not in _STABLE_STATES or not _complete(torrent, {'progress': 1}):
            failures.append('Ein zugehöriger Torrent ist unvollständig, wird verschoben oder geprüft.')
            continue
        try:
            items = qbit.files(torrent_hash)
            named = [(item, PurePosixPath(str(item.get('name', '')).replace('\\', '/'))) for item in items]
            videos = [name for _, name in named if name.suffix.casefold() in _VIDEO and not _sample(name)]
            video_names = set(videos)
            for item, name in named:
                if name in video_names:
                    yield torrent, domains, named, videos, item, name
        except ClientError as error:
            failures.append(str(error))


def prepare_scheduled_repair(config, store, old, tracker_id, progress, cancel, library):
    """Revalidate the exact SHA pair captured during this scan. Never plan sidecars."""
    movie_id = old['id']
    if type(movie_id) is not int or movie_id <= 0 or Path(old['path']).suffix.casefold() not in _VIDEO:
        raise ClientError('Keine eindeutige Videodatei.')
    groups = [g for g in store.list_trackers() if g['id'] == tracker_id and not g.get('ignored')]
    if len(groups) != 1:
        raise ClientError('Tracker nicht mehr verfügbar.')
    hosts = set(groups[0].get('hosts', [tracker_id]))
    statuses = old.get('statuses') or {}
    copies = {host for host, row in statuses.items() if row.get('status') == 'copy'}
    evidence = getattr(store, 'repair_evidence', None) or {}
    claims = {evidence.get((movie_id, host)) for host in copies}
    names = {name for host in copies for name in statuses[host].get('torrent_names', [])}
    if (not copies.intersection(hosts) or len(claims) != 1 or None in claims or len(names) != 1
            or any(row.get('status') not in ('copy', 'missing') for row in statuses.values())):
        raise ClientError('Keine eindeutige, SHA-bestätigte Kopie aus dem aktuellen Scan.')
    target_sig, source_path, source_sig, torrent_hash, digest = claims.pop()
    if not torrent_hash or not digest:
        raise ClientError('Der Nachweis aus dem aktuellen Scan ist unvollständig.')

    planner = _Planner(config, store, progress, cancel, library)
    series = library == 'sonarr'
    arr = qbit = None
    try:
        _check_cancel(cancel)
        arr = SonarrClient(config) if series else RadarrClient(config)
        if series:
            rows = arr.series_files(old['series_id'])
        else:
            # Fetch just the affected movie, even for a large automatic batch.
            try:
                row = arr._request('GET', f'api/v3/movie/{movie_id}').json()
            except ValueError:
                raise ClientError('Ungültige Filmantwort von Radarr.') from None
            rows = [row] if isinstance(row, dict) else []
        _, episode_claim, target = _live_target(planner, old, rows, series)
        if target.signature != target_sig or str(target.path) != old['path']:
            raise ClientError('Die Bibliotheksdatei hat sich seit dem Scan geändert.')
        _check_cancel(cancel)
        qbit = QbitClient(config)
        qbit.login()
        failures = []
        sources = [entry for entry in _sources(qbit, hosts, cancel, failures, names, only_hash=torrent_hash)
                   if _number(entry[-2].get('size'), -1) == target.st.st_size]
        if failures or len(sources) != 1:
            raise ClientError(failures[0] if failures else 'Die Torrent-Datei ist nicht mehr eindeutig.')
        torrent, domains, _, _, item, _ = sources[0]
        if (torrent.get('name') not in names or set(domains).intersection(statuses) != copies
                or not _complete(torrent, item)):
            raise ClientError('Tracker-Zuordnung oder Downloadstatus hat sich geändert.')
        source = planner.inspect(_torrent_path(torrent.get('save_path', ''), item.get('name', '')), True)
        if str(source.path) != source_path or source.signature != source_sig or source.identity == target.identity:
            raise ClientError('Die Torrent-Datei hat sich seit dem Scan geändert.')
        video = planner.pair(source, target.path, 'video', digest)
        if video['target_signature'] != target_sig or video['already_linked']:
            raise ClientError('Die Bibliotheksdatei wurde während der Prüfung verändert.')
        planner.validate([video])
        return dict(movie_id=movie_id, tracker_id=tracker_id, library=library, episode_claim=episode_claim,
                    torrent_hash=torrent_hash, torrent_name=torrent['name'], source_domains=domains,
                    files=[video], remove_files=[])
    except _Cancelled:
        raise ClientError('Vorbereitung abgebrochen.') from None
    except (_FileError, OSError):
        raise ClientError('Videodateien nicht sicher erreichbar.') from None
    finally:
        for client in (arr, qbit):
            if client is not None:
                client.close()


def _plan_video(planner, old, rows, tracker_id, library, sources, failures):
    series = library == 'sonarr'
    movie, episode_claim, target = _live_target(planner, old, rows, series)
    target_digest = planner.digest(target)
    candidates = []
    for torrent, domains, named, videos, item, name in sources(target.st.st_size) or ():
        _check_cancel(planner.cancel)
        if _number(item.get('size'), -1) != target.st.st_size:
            continue
        if not _complete(torrent, item):
            failures.append('Eine zugehörige Videodatei ist nicht vollständig heruntergeladen.')
            continue
        try:
            source = planner.inspect(_torrent_path(torrent.get('save_path', ''), item.get('name', '')), True)
            if source.st.st_size != target.st.st_size or planner.digest(source) != target_digest:
                continue
            files = [planner.pair(source, target.path, 'video', target_digest)]
            destinations = {_path_key(target.path)}
            # A season directory may also contain series-wide NFOs and
            # subtitles belonging to entirely different episodes.
            for sidecar_item, sidecar_name in (() if series else named):
                extension = sidecar_name.suffix.casefold()
                if extension not in _SUBTITLE | {'.nfo'}:
                    continue
                suffix = _sidecar_suffix(sidecar_name, name, videos)
                if suffix is None:
                    continue
                if not _complete(torrent, sidecar_item):
                    raise ClientError(f'Begleitdatei ist nicht vollständig: {sidecar_name.name}')
                sidecar_source = planner.inspect(_torrent_path(torrent.get('save_path', ''), sidecar_item.get('name', '')), True)
                if sidecar_source.st.st_size != _number(sidecar_item.get('size'), -1):
                    raise ClientError(f'Dateigröße der Begleitdatei hat sich geändert: {sidecar_name.name}')
                destination = (target.path.parent / sidecar_name.name if extension == '.nfo' else
                               target.path.with_name(target.path.stem + suffix + extension))
                if _path_key(destination) in destinations:
                    raise ClientError(f'Mehrere Begleitdateien würden dasselbe Ziel belegen: {destination.name}')
                destinations.add(_path_key(destination))
                pair = planner.pair(sidecar_source, destination, 'nfo' if extension == '.nfo' else 'subtitle')
                files.append(pair)
            files[1:] = sorted(files[1:], key=lambda entry: (entry['target'], entry['source']))
            candidates.append(dict(movie_id=old['id'], tracker_id=tracker_id, library=library,
                episode_claim=episode_claim,
                movie_title=movie.get('title') or old.get('title') or f"Datei {old['id']}",
                torrent_hash=str(torrent['hash']), torrent_name=str(torrent.get('name') or ''),
                source_domains=domains, files=files, remove_files=[],
                warnings=['Nur die Episodendatei wird verknüpft. NFOs und Untertitel im Serienordner bleiben unverändert.']
                if series else []))
        except (ClientError, _FileError, OSError) as error:
            failures.append(str(error) if isinstance(error, (ClientError, _FileError)) else 'Datei nicht sicher erreichbar.')
    if not candidates:
        raise ClientError(failures[0] if failures else 'Keine vollständige, inhaltsgleiche Torrent-Datei für diesen Tracker gefunden.')
    candidates.sort(key=lambda plan: (-len(plan['files']), not plan['files'][0]['already_linked'],
                                      plan['torrent_hash'], plan['files'][0]['source']))
    plan = candidates[0]
    planner.validate(plan['files'])
    return plan


def _plan_scope(planner, rows, tracker, scope, copies, qbit, hosts):
    # Names narrow the client inventory only. All candidates still need a live
    # tracker match, complete download, safe paths and an identical SHA-256.
    tracker_id = tracker['id']
    lists = [row['statuses'][tracker_id].get('torrent_names') for row in copies]
    names = {name.strip() for group in lists for name in group} if all(lists) else None
    inventory = defaultdict(list)
    failures = []
    progress, cancel = planner.progress, planner.cancel
    progress(dict(phase='repair_plan', current=0, total=len(copies), detail='Torrent-Dateien werden zugeordnet.'))
    for entry in _sources(qbit, hosts, cancel, failures, names):
        item = entry[-2]
        inventory[_number(item.get('size'), -1)].append(entry)
    plans = []
    warnings = []
    for index, old in enumerate(copies):
        _check_cancel(cancel)
        planner.progress = lambda data, i=index: progress(dict(data, current=i, total=len(copies)))
        try:
            plan = _plan_video(planner, old, rows, tracker_id, 'sonarr', inventory.get, [])
            if plan['files'][0]['already_linked']:
                raise ClientError('Hardlink bereits vorhanden.')
            plans.append(plan)
        except (ClientError, _FileError, OSError) as exc:
            reason = str(exc) if isinstance(exc, (ClientError, _FileError)) else 'Datei nicht erreichbar.'
            warnings.append(f"{old.get('title') or old['id']} übersprungen. {reason}")
    if not plans:
        raise ClientError(failures[0] if failures else warnings[0])
    files = [plan['files'][0] for plan in plans]
    planner.validate(files)
    return dict(library='sonarr', movie_id=None, tracker_id=tracker_id, series_scope=scope,
                movie_title=series_scope_title(copies[0], scope), files=files, warnings=warnings,
                tracker_hosts=sorted(hosts), episodes=plans)


def prepare_repair(config, store, movie_id, tracker_id, progress, cancel, library='radarr', *, series_scope=None):
    """Verify one video or a set of independently journalled Sonarr files."""
    if library not in ('radarr', 'sonarr'):
        raise ClientError('Ungültige Bibliothek.')
    series = library == 'sonarr'
    if series_scope is not None:
        if not series or movie_id is not None:
            raise ClientError('Genau eine Serie oder Staffel in Sonarr auswählen.')
        series_scope = validate_series_scope(series_scope)
    elif type(movie_id) is not int or movie_id <= 0:
        raise ClientError('Gültige Datei-ID auswählen.')
    if not isinstance(tracker_id, str) or not tracker_id:
        raise ClientError('Gültigen Tracker auswählen.')
    radarr = qbit = None
    try:
        _check_cancel(cancel)
        groups = [item for item in store.list_trackers() if item['id'] == tracker_id and not item.get('ignored')]
        if len(groups) != 1:
            raise ClientError('Der ausgewählte Tracker ist nicht mehr verfügbar.')
        hosts = set(groups[0].get('hosts', [tracker_id]))
        previous = (store.snapshot('sonarr') if series else store.snapshot()) or {}
        if series_scope:
            copies = series_copies(previous, groups[0], series_scope)
            series_id = series_scope['series_id']
        else:
            old = [item for item in previous.get('movies', []) if item.get('id') == movie_id]
            if len(old) != 1 or not old[0].get('path'):
                raise ClientError('Datei fehlt in der gespeicherten Auswertung. Zuerst normal scannen.')
            series_id = old[0].get('series_id')
        planner = _Planner(config, store, progress, cancel, library)
        radarr = SonarrClient(config) if series else RadarrClient(config)
        rows = radarr.series_files(series_id) if series else radarr.movies()
        qbit = QbitClient(config)
        if series_scope:
            qbit.login()
            return _plan_scope(planner, rows, groups[0], series_scope, copies, qbit, hosts)
        failures = []

        def sources(size):
            qbit.login()
            return _sources(qbit, hosts, cancel, failures)

        return _plan_video(planner, old[0], rows, tracker_id, library, sources, failures)
    except _Cancelled:
        raise ClientError('Vorbereitung abgebrochen; keine Dateien geändert.') from None
    except (_FileError, OSError, RuntimeError) as error:
        if isinstance(error, ClientError):
            raise
        raise ClientError(str(error) if isinstance(error, _FileError) else 'Dateien konnten nicht sicher für die Reparatur geprüft werden.') from None
    finally:
        for client in (radarr, qbit):
            if client is not None and callable(getattr(client, 'close', None)):
                client.close()
