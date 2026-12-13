"""Read-only plans proving every piece of present files; missing sidecars stay separate."""

import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import stat
import time

from .clients import ClientError, RadarrClient
from .series_scope import in_scope, validate_series_scope
from .sonarr import SonarrClient
from .repair_fs import _Directory
from .repair_plan import _Planner, _SUBTITLE, _VIDEO, _sample, _sidecar_suffix
from .scanner import (_Cancelled, _File, _FileError, _check_cancel, _descriptor_matches,
                      _has_movie_file, _inspect, _path_key, _radarr_file, _under)
from .torrent_meta import MAX_FILES, parse_torrent


def _absolute(value, label):
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        raise ClientError(f'{label} muss ausdrücklich als absoluter Pfad gewählt werden.')
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts:
        raise ClientError(f'{label} muss ein absoluter Pfad ohne übergeordnete Verweise sein.')
    return path


def require_writable_destination(path):
    """Detect a read-only mount without creating probe files or reading media."""
    if not hasattr(os, 'statvfs'):
        return  # Windows has no statvfs; the guarded filesystem operations still apply.
    current = Path(path)
    while True:
        try:
            flags = os.statvfs(current).f_flag
            break
        except FileNotFoundError:
            if current == current.parent:
                raise
            current = current.parent
    if flags & getattr(os, 'ST_RDONLY', 1):
        raise ClientError('Der Torrent-Speicherpfad ist schreibgeschützt eingebunden. '
                          'Die Daten-Einbindung (normalerweise /data) im Container auf Read/Write stellen '
                          'und die Containerkonfiguration übernehmen. Danach den Import neu vorbereiten.')


class _ContentMismatch(ClientError):
    def __init__(self, message, sources):
        super().__init__(message)
        self.sources = sources


class _Sources:
    """The common source boundary has no destination or write requirements."""
    def __init__(self, config, library='radarr'):
        self.data = _absolute(config.data_root, 'DATA_ROOT')
        if library not in ('radarr', 'sonarr'):
            raise ClientError('Unbekannte Bibliothek.')
        self.movies = (_absolute(config.series_root, 'SERIES_ROOT') if library == 'sonarr'
                       else _absolute(config.movie_root, 'MOVIE_ROOT'))
        if not _under(self.movies, self.data):
            raise ClientError('Der Filmordner muss innerhalb des Datenordners liegen.')
        _Planner.directory(self.movies)

    def source(self, path):
        path = _absolute(str(path), 'Quelldatei')
        _Planner.directory(path.parent)
        return _inspect(path, self.data, (self.movies,))


class _Paths(_Sources):
    def __init__(self, config, save_path, library='radarr'):
        super().__init__(config, library)
        self.torrents = _absolute(config.torrent_root, 'TORRENT_ROOT')
        if (not _under(self.movies, self.data) or not _under(self.torrents, self.data)
                or _under(self.movies, self.torrents) or _under(self.torrents, self.movies)):
            raise ClientError('Film- und Torrent-Ordner müssen getrennt im Datenordner liegen.')
        self.save = _absolute(save_path, 'Torrent-Speicherpfad')
        if not _under(self.save, self.torrents):
            raise ClientError('Der Torrent-Speicherpfad muss innerhalb von TORRENT_ROOT liegen.')
        _Planner.directory(self.movies)
        _Planner.directory(self.torrents)
        self.directory(self.save)
        require_writable_destination(self.save)

    @staticmethod
    def directory(path):
        """Inspect every existing ancestor; missing descendants are only planned."""
        current = Path(path.anchor)
        last = os.lstat(current)
        for component in path.parts[1:]:
            current /= component
            try:
                last = os.lstat(current)
            except FileNotFoundError:
                return os.lstat(current.parent)
            if (not stat.S_ISDIR(last.st_mode) or stat.S_ISLNK(last.st_mode)
                    or getattr(last, 'st_file_attributes', 0) & 0x400):
                raise ClientError('Ein Importverzeichnis ist keine sichere reguläre Verzeichnisstruktur.')
        return last

    def destination(self, relative_path, source, expected=None):
        relative = PurePosixPath(relative_path)
        target = self.save.joinpath(*relative.parts)
        parent = self.directory(target.parent)
        if parent.st_dev != source.st.st_dev:
            raise ClientError('Quelle und Torrent-Ziel liegen auf verschiedenen Dateisystemen.')
        try:
            current = os.lstat(target)
        except FileNotFoundError:
            current = None
        if current is not None and (not stat.S_ISREG(current.st_mode)
                or getattr(current, 'st_file_attributes', 0) & 0x400
                or (current.st_dev, current.st_ino) != source.identity):
            raise ClientError(f'Zielkonflikt: {target.name} existiert bereits und ist kein Hardlink zu dieser Quelle.')
        linked = current is not None
        if expected is not None and linked != expected:
            raise ClientError('Ein Torrent-Ziel hat sich seit der Vorschau geändert. Erneut vorbereiten.')
        return target, linked

    def missing_destination(self, relative_path):
        target = self.save.joinpath(*PurePosixPath(relative_path).parts)
        self.directory(target.parent)
        try:
            os.lstat(target)
        except FileNotFoundError:
            return
        raise ClientError(f'Zielkonflikt: Die nachzuladende Begleitdatei {target.name} darf keine vorhandene Datei ersetzen.')



def _inventory(paths, parent, other_movies, cancel):
    found, directory_count = [], 0

    def walk(directory, depth):
        nonlocal directory_count
        _check_cancel(cancel)
        _Planner.directory(directory)
        directory_count += 1
        if directory_count > MAX_FILES:
            raise ClientError('Der Filmordner enthält zu viele Unterordner für eine eindeutige Zuordnung.')
        with os.scandir(directory) as entries:
            children = []
            for entry in entries:
                children.append(entry)
                if len(children) > MAX_FILES * 2:
                    raise ClientError('Der Filmordner enthält zu viele Einträge für diesen Import.')
        for entry in sorted(children, key=lambda value: value.name):
            _check_cancel(cancel)
            path = Path(entry.path)
            mode = entry.stat(follow_symlinks=False)
            if stat.S_ISLNK(mode.st_mode) or getattr(mode, 'st_file_attributes', 0) & 0x400:
                raise ClientError('Symbolische Verknüpfungen im Filmordner sind für den Import nicht erlaubt.')
            if any(_under(path, other) for other in other_movies):
                continue
            if stat.S_ISDIR(mode.st_mode):
                if depth < 3:
                    walk(path, depth + 1)
            elif stat.S_ISREG(mode.st_mode):
                found.append(paths.source(path))
                if len(found) > MAX_FILES:
                    raise ClientError('Der Filmordner enthält mehr als 256 Dateien; Zuordnung abgebrochen.')
    walk(parent, 0)
    return found


def _options(category, tags):
    if not isinstance(category, str) or len(category) > 200 or any(ord(char) < 32 for char in category):
        raise ClientError('Ungültige qBittorrent-Kategorie.')
    if (not isinstance(tags, list) or len(tags) > 100 or any(not isinstance(tag, str) or not tag
            or len(tag) > 200 or ',' in tag or any(ord(char) < 32 for char in tag) for tag in tags)):
        raise ClientError('qBittorrent-Tags müssen eine Liste eindeutiger Namen sein.')
    return category, sorted(set(tags))


def _emit(progress, current, total, detail, **extra):
    if progress:
        progress(dict(phase='import_verify', current=current, total=total, detail=detail, **extra))


def _verify(config, plan, progress, cancel, preparing=False, *, source_only=False):
    if not isinstance(plan, dict):
        raise ClientError('Ungültiger Torrent-Importplan.')
    metadata = parse_torrent(plan.get('torrent_bytes'))
    library = plan.get('library', 'radarr')
    paths = _Sources(config, library) if source_only else _Paths(config, plan.get('save_path'), library)
    files = plan.get('files')
    missing = plan.get('missing_files', [])
    if (plan.get('infohash') != metadata['infohash'] or plan.get('torrent_name') != metadata['name']
            or plan.get('tracker_domains') != metadata['tracker_domains']
            or not isinstance(files, list) or not isinstance(missing, list)
            or len(files) + len(missing) != len(metadata['files'])):
        raise ClientError('Der Importplan stimmt nicht mit dem ursprünglichen Torrent überein.')
    original_by_path = {item['relative_path']: item for item in metadata['files']}
    missing_by_path = {}
    for item in missing:
        if (not isinstance(item, dict) or set(item) != {'relative_path', 'length', 'kind'}
                or not isinstance(item.get('relative_path'), str)
                or item['relative_path'] not in original_by_path or item['relative_path'] in missing_by_path
                or not (item.get('kind') == 'nfo' and PurePosixPath(item['relative_path']).suffix.casefold() == '.nfo'
                        or item.get('kind') == 'subtitle' and PurePosixPath(item['relative_path']).suffix.casefold() in _SUBTITLE)
                or type(item.get('length')) is not int or item['length'] <= 0
                or item['length'] != original_by_path[item['relative_path']]['length']):
            raise ClientError('Nur tatsächlich fehlende NFO- oder Untertiteldateien dürfen zum Nachladen vorgesehen werden.')
        missing_by_path[item['relative_path']] = item
        if not source_only:
            paths.missing_destination(item['relative_path'])
    originals = [item for item in metadata['files'] if item['relative_path'] not in missing_by_path]
    if ([item.get('relative_path') if isinstance(item, dict) else None for item in files]
            != [item['relative_path'] for item in originals]):
        raise ClientError('Die vorhandenen und fehlenden Dateien bilden nicht die ursprüngliche Torrent-Struktur ab.')
    missing_bytes = sum(item['length'] for item in missing)
    if missing_bytes * 100 > metadata['total_length']:
        raise ClientError('Eine Begleitdatei fehlt: Mindestens 99 % der gesamten Torrentdaten müssen bereits vorhanden sein.')
    # Every byte that will share a Radarr inode must have a complete torrent-piece proof.
    # Unknown sidecar bytes must never cause a mixed piece to be silently skipped.
    offsets, offset, previous_missing = {}, 0, None
    for original in metadata['files']:
        offsets[original['relative_path']] = offset
        is_missing = original['relative_path'] in missing_by_path
        if original['length']:
            if previous_missing is not None and previous_missing != is_missing and offset % metadata['piece_length']:
                raise ClientError('Eine fehlende Begleitdatei teilt ein Torrent-Piece mit einer vorhandenen Datei. '
                                  'Deren vollständiger Inhalt ist deshalb noch nicht sicher prüfbar.')
            previous_missing = is_missing
        offset += original['length']
    main = [item for item in files if isinstance(item, dict) and item.get('kind') == 'video']
    if not main or (library == 'radarr' and len(main) != 1):
        raise ClientError('Ein Import muss genau eine Hauptfilmdatei enthalten.')
    movie_path = _absolute(main[0].get('source'), 'Filmdatei')
    movie_parent = movie_path.parent
    video_paths = [PurePosixPath(item['relative_path']) for item in metadata['files']
                   if PurePosixPath(item['relative_path']).suffix.casefold() in _VIDEO
                   and not _sample(PurePosixPath(item['relative_path']))]
    if [item.get('relative_path') for item in main] != [str(path) for path in video_paths]:
        raise ClientError('Mehrere Hauptfilme oder eine uneindeutige Filmzuordnung werden nicht unterstützt.')
    scope = plan.get('series_scope')
    if scope is not None:
        if library != 'sonarr':
            raise ClientError('Die Serienauswahl ist nur für Sonarr gültig.')
        scope = validate_series_scope(scope)
        movie_parent = _absolute(plan.get('series_folder'), 'Sonarr-Serienordner')
        if paths.movies not in movie_parent.parents:
            raise ClientError('Der Serienordner muss unterhalb von SERIES_ROOT liegen.')
        _Planner.directory(movie_parent)
    if library == 'sonarr':
        video_folders = {_absolute(item.get('source'), 'Folgendatei').parent for item in main}
        if (len({_path_key(item['source']) for item in main}) != len(main)
                or scope is None and video_folders != {movie_parent}
                or any(not _under(folder, movie_parent) for folder in video_folders)):
            raise ClientError('Die Folgendateien müssen eindeutig derselben Sonarr-Auswahl zugeordnet sein.')
    checked = []
    for item, original in zip(files, originals):
        _check_cancel(cancel)
        if (not isinstance(item, dict) or item.get('relative_path') != original['relative_path']
                or type(item.get('length')) is not int or item['length'] != original['length']
                or item.get('kind') not in {'video', 'subtitle', 'nfo', 'other'}
                or not source_only and type(item.get('already_linked')) is not bool):
            raise ClientError('Eine Datei des Importplans stimmt nicht mit dem Torrent überein.')
        source = paths.source(item.get('source'))
        if scope is not None:
            if (not _under(source.path, movie_parent)
                    or len(source.path.relative_to(movie_parent).parts) > 5
                    or not (any(parent in video_folders for parent in source.path.parents)
                            or 'season' not in scope and item['kind'] == 'nfo' and source.path.parent == movie_parent)):
                raise ClientError('Eine Importquelle liegt außerhalb der gewählten Serie oder Staffel.')
        elif (not _under(source.path, movie_parent)
              or len(source.path.relative_to(movie_parent).parts) > 4):
            raise ClientError('Importquellen müssen aus demselben Radarr-Filmordner stammen.')
        if source.st.st_size != item['length'] or source.signature != item.get('source_signature'):
            raise ClientError('Eine Quelldatei hat sich seit der Vorschau geändert. Erneut vorbereiten.')
        if not source_only:
            target, _ = paths.destination(item['relative_path'], source, item['already_linked'])
            if str(target) != item.get('target'):
                raise ClientError('Ein Torrent-Ziel entspricht nicht der ursprünglichen Dateistruktur.')
        if not preparing and (not isinstance(item.get('sha256'), str) or not re.fullmatch('[0-9a-f]{64}', item['sha256'])):
            raise ClientError('Der SHA-256-Nachweis einer Importdatei fehlt.')
        checked.append(source)

    piece = hashlib.sha1()
    piece_used = piece_index = completed = skipped = 0
    digests = []
    last_report = 0.0

    def finish_piece():
        nonlocal piece, piece_used, piece_index
        expected = metadata['pieces'][piece_index * 20:(piece_index + 1) * 20]
        if piece.digest() != expected:
            raise _ContentMismatch(f'Torrent-Piece {piece_index + 1} stimmt nicht überein. Es werden keine Hardlinks angelegt.', checked)
        piece_index += 1
        piece_used = 0
        piece = hashlib.sha1()

    for index, (item, source) in enumerate(zip(files, checked)):
        _check_cancel(cancel)
        gap = offsets[item['relative_path']] - completed
        if gap:
            piece_index = offsets[item['relative_path']] // metadata['piece_length']
            completed += gap
            skipped += gap
        _emit(progress, index, len(files), f'Torrent-Inhalt prüfen: {source.path.name}',
              bytes_done=completed - skipped, bytes_total=metadata['total_length'] - missing_bytes)
        file_hash = hashlib.sha256()
        with _Directory(source.path.parent) as directory:
            current = paths.source(source.path)
            if current.signature != source.signature:
                raise ClientError('Eine Quelldatei wurde vor dem Lesen verändert.')
            fd = directory.open(source.path.name, os.O_RDONLY)
            try:
                opened = _File(source.path, os.fstat(fd), paths.data, (paths.movies,))
                if not _descriptor_matches(source.st, opened.st):
                    raise ClientError('Eine Quelldatei wurde während des Öffnens verändert.')
                remaining = item['length']
                while remaining:
                    _check_cancel(cancel)
                    block = os.read(fd, min(4 * 1024 * 1024, remaining, metadata['piece_length'] - piece_used))
                    if not block:
                        raise ClientError('Eine Torrent-Quelldatei wurde während der Prüfung verkürzt.')
                    file_hash.update(block)
                    piece.update(block)
                    size = len(block)
                    remaining -= size
                    piece_used += size
                    completed += size
                    if piece_used == metadata['piece_length']:
                        finish_piece()
                    now = time.monotonic()
                    if now - last_report >= .25 or completed == metadata['total_length']:
                        _emit(progress, index, len(files), f'Torrent-Pieces prüfen: {source.path.name}',
                              bytes_done=completed - skipped, bytes_total=metadata['total_length'] - missing_bytes)
                        last_report = now
                after_fd = _File(source.path, os.fstat(fd), paths.data, (paths.movies,))
                if os.read(fd, 1) or after_fd.signature != opened.signature or paths.source(source.path).signature != source.signature:
                    raise ClientError('Eine Quelldatei wurde während der Torrent-Prüfung verändert.')
            finally:
                os.close(fd)
        digest = file_hash.hexdigest()
        if not preparing and digest != item['sha256']:
            raise ClientError('Die SHA-256-Prüfung einer Importdatei stimmt nicht mehr überein.')
        digests.append(digest)
    trailing = metadata['total_length'] - completed
    if trailing:
        piece_index = (metadata['total_length'] + metadata['piece_length'] - 1) // metadata['piece_length']
        completed += trailing
        skipped += trailing
    if piece_used:
        finish_piece()
    if piece_index * 20 != len(metadata['pieces']) or completed != metadata['total_length']:
        raise ClientError('Der Torrent konnte nicht vollständig geprüft werden.')
    for item, source in zip(files, checked):
        _check_cancel(cancel)
        current = paths.source(source.path)
        if current.signature != source.signature:
            raise ClientError('Eine Quelldatei wurde während der Gesamtprüfung verändert.')
        if not source_only:
            paths.destination(item['relative_path'], current, item['already_linked'])
    if not source_only:
        for item in missing:
            paths.missing_destination(item['relative_path'])
    if preparing:
        for item, digest in zip(files, digests):
            item['sha256'] = digest
    _emit(progress, len(files), len(files), 'Alle vorhandenen Quelldateien sind vollständig durch Torrent-Pieces geprüft.',
          bytes_done=completed - skipped, bytes_total=metadata['total_length'] - missing_bytes)
    _check_cancel(cancel)
    return True


def _match_sources(paths, metadata, movie, library, expected_path, cancel):
    movie_file, path = _radarr_file(movie)
    if not path or not _has_movie_file(movie, movie_file):
        raise ClientError('Radarr meldet keine aktuelle Filmdatei.')
    if _path_key(path) != _path_key(expected_path):
        raise ClientError('Der Radarr-Dateipfad hat sich geändert. Zuerst normal scannen.')
    source = paths.source(path)
    videos = [item for item in metadata['files'] if PurePosixPath(item['relative_path']).suffix.casefold() in _VIDEO
              and not _sample(PurePosixPath(item['relative_path']))]
    if not videos:
        raise ClientError('Die .torrent-Datei enthält keine unterstützte Hauptvideodatei. Samples zählen nicht als Hauptfilm.')
    if len(videos) > 1:
        raise ClientError(f'Die .torrent-Datei enthält {len(videos)} Hauptvideodateien. Für einen Filmimport ist genau eine erforderlich.')
    if source.st.st_size <= 0:
        raise ClientError('Die Radarr-Filmdatei ist leer (0 Byte). Ein leerer Film kann nicht importiert werden.')
    if videos[0]['length'] != source.st.st_size:
        torrent_size = f"{videos[0]['length']:,}".replace(',', '.')
        radarr_size = f'{source.st.st_size:,}'.replace(',', '.')
        difference = f"{abs(videos[0]['length'] - source.st.st_size):,}".replace(',', '.')
        raise _ContentMismatch(f'Die Hauptvideodatei hat eine andere Größe: Torrent {torrent_size} Byte, '
                          f'Radarr {radarr_size} Byte (Differenz {difference} Byte). '
                          'Die Filmgröße muss exakt übereinstimmen. '
                          'Die 99-%-Regel gilt nur für fehlende NFO-/Untertiteldateien, nicht für den Film.', [source])
    main = videos[0]
    torrent_video = PurePosixPath(main['relative_path'])
    other_movies = []
    for item in library:
        if item.get('id') != movie.get('id'):
            _, other = _radarr_file(item)
            if other:
                other_parent = Path(other).parent
                if other_parent == source.path.parent:
                    raise ClientError('Mehrere Radarr-Filme im selben Ordner verhindern eine sichere Zuordnung.')
                if _under(other_parent, source.path.parent):
                    other_movies.append(other_parent)
    inventory = _inventory(paths, source.path.parent, other_movies, cancel)
    files, missing_files = [], []
    for item in metadata['files']:
        _check_cancel(cancel)
        relative = PurePosixPath(item['relative_path'])
        extension = relative.suffix.casefold()
        kind = ('video' if item is main else 'subtitle' if extension in _SUBTITLE else
                'nfo' if extension == '.nfo' else 'other')
        if item is main:
            candidate = source
        else:
            possible = [file for file in inventory if file.path != source.path and file.st.st_size == item['length']]
            matched = [file for file in possible if file.path.name == relative.name]
            if not matched and kind == 'nfo':
                # Renaming by Radarr does not change content. A single NFO of
                # the expected size is only a candidate: _verify below must
                # still prove every original torrent piece before any writes.
                matched = [file for file in possible if file.path.suffix.casefold() == '.nfo']
            subtitle_names = {relative.name.casefold()}
            if kind == 'subtitle':
                suffix = _sidecar_suffix(relative, torrent_video, [torrent_video])
                if suffix is not None:
                    expected = source.path.stem + suffix + extension
                    subtitle_names.add(expected.casefold())
                    if not matched:
                        matched = [file for file in possible if file.path.name == expected]
            absent_nfo = kind == 'nfo' and not any(file.path.suffix.casefold() == '.nfo' for file in inventory)
            absent_subtitle = kind == 'subtitle' and not any(file.path.name.casefold() in subtitle_names for file in inventory)
            if not matched and (absent_nfo or absent_subtitle):
                missing_files.append(dict(relative_path=item['relative_path'], length=item['length'], kind=kind))
                continue
            if len(matched) != 1:
                raise ClientError(f'Torrent-Datei fehlt im Filmordner oder ist nicht eindeutig: {relative.name}')
            candidate = matched[0]
        files.append(dict(source=str(candidate.path), relative_path=item['relative_path'],
                          length=item['length'], kind=kind, source_signature=candidate.signature,
                          sha256=''))
    return files, missing_files


def series_scope_title(row, scope):
    part = f"Staffel {scope['season']}" if 'season' in scope else 'Serie'
    return f"{row.get('series_title') or 'Sonarr'} · {part}"


def _matched_episodes(live, saved, files, scope):
    """Bind each matched source to its own scan record, in torrent order."""
    by_id, by_path = {}, {}
    for row in saved:
        identity = row.get('id')
        by_id[identity] = row if identity not in by_id else None
    for row in live:
        name = _radarr_file(row)[1]
        by_path[name] = row if name not in by_path else None
    rows = []
    for item in files:
        if item['kind'] != 'video':
            continue
        row = by_path.get(item['source'])
        previous = by_id.get(row['id']) if row else None
        if (not previous or not in_scope(row, scope) or item['source'] != previous.get('path')
                or any(row.get(k) != previous.get(k) for k in ('series_id', 'tvdb_id', 'season', 'episodes'))):
            raise ClientError('Eine Folge des Torrents fehlt im Sonarr-Scan oder wurde geändert. Bitte erneut scannen.')
        rows.append(row)
    if not rows or len({row['id'] for row in rows}) != len(rows):
        raise ClientError('Die Folgen des Torrents sind nicht eindeutig zugeordnet.')
    return rows


def prepare_import(config, store, movie_id, torrent_bytes, save_path, category, tags, progress, cancel, *,
                   library='radarr', series_scope=None):
    """Match the selected library file and prove all bytes in original torrent order."""
    radarr = None
    try:
        _check_cancel(cancel)
        if series_scope is not None:
            if library != 'sonarr' or movie_id is not None:
                raise ClientError('Entweder eine Sonarr-Serie, eine Staffel oder eine einzelne Folge auswählen.')
            series_scope = validate_series_scope(series_scope)
        elif type(movie_id) is not int or movie_id <= 0:
            raise ClientError('Eine gültige Dateikennung ist erforderlich.')
        paths = _Paths(config, save_path, library)
        category, tags = _options(category, tags)
        metadata = parse_torrent(torrent_bytes)
        snapshot = store.snapshot('sonarr') if library == 'sonarr' else store.snapshot()
        saved = (snapshot or {}).get('movies', [])
        if series_scope is not None:
            from .series_match import match_scoped_sources
            radarr = SonarrClient(config)
            live = radarr.series_files(series_scope['series_id'])
            files, missing_files = match_scoped_sources(paths, metadata, live, series_scope, cancel)
            episodes = _matched_episodes(live, saved, files, series_scope)
            movie, movie_id = episodes[0], episodes[0]['id']
            title = series_scope_title(movie, series_scope)
        else:
            previous = [item for item in saved if item.get('id') == movie_id]
            if len(previous) != 1 or not previous[0].get('path'):
                raise ClientError('Film fehlt in der gespeicherten Auswertung. Zuerst normal scannen.')
            if library == 'sonarr':
                from .series_match import match_series_sources as match_sources
                radarr = SonarrClient(config)
                live = radarr.series_files(previous[0]['series_id'])
            else:
                match_sources = _match_sources
                radarr = RadarrClient(config)
                live = radarr.movies()
            matches = [item for item in live if item.get('id') == movie_id]
            if len(matches) != 1:
                raise ClientError('Der Film ist in Radarr nicht eindeutig vorhanden.')
            movie = matches[0]
            if library == 'sonarr' and any(movie.get(k) != previous[0].get(k)
                                           for k in ('series_id', 'tvdb_id', 'season', 'episodes')):
                raise ClientError('Sonarr hat die Zuordnung geändert. Bitte erneut scannen.')
            files, missing_files = match_sources(paths, metadata, movie, live, previous[0]['path'], cancel)
            title = movie.get('title') or previous[0].get('title') or f'Film {movie_id}'
        for item in files:
            target, linked = paths.destination(item['relative_path'], paths.source(item['source']))
            item.update(target=str(target), already_linked=linked)
        for item in missing_files:
            paths.missing_destination(item['relative_path'])
        plan = dict(movie_id=movie_id, movie_title=title,
                    torrent_name=metadata['name'], infohash=metadata['infohash'], tracker_domains=metadata['tracker_domains'],
                    save_path=str(paths.save), category=category, tags=tags, torrent_bytes=torrent_bytes,
                    files=files, missing_files=missing_files, warnings=[])
        if library == 'sonarr':
            plan['library'] = library
            videos = {file['source'] for file in files if file['kind'] == 'video'}
            plan['episode_files'] = sorted(row['id'] for row in live if _radarr_file(row)[1] in videos)
            if len(plan['episode_files']) != len(videos) or movie_id not in plan['episode_files']:
                raise ClientError('Mehrdeutige Sonarr-Zuordnung für das Staffelpack.')
            if series_scope is not None:
                plan.update(series_scope=series_scope, series_folder=movie['path'],
                            episode_mapping=[(row['id'], row.get('tvdb_id'), row['season'],
                                              [(ep['id'], ep['number']) for ep in row['episodes']])
                                             for row in episodes])
            if series_scope is not None and len(seasons := {row['season'] for row in episodes}) > 1:
                plan['warnings'].append(f'Serienpack mit {len(videos)} Videodateien aus {len(seasons)} Staffeln. '
                                        'Alle aufgeführten Dateien werden verknüpft.')
            elif len(videos) > 1:
                plan['warnings'].append(f'Staffelpack mit {len(videos)} Videodateien. Alle aufgeführten Dateien werden verknüpft.')
        if missing_files:
            plan['warnings'].append(f'{len(missing_files)} fehlende NFO-/Untertiteldatei(en) werden nach bestätigter Prüfung von mindestens 99 % durch qBittorrent nachgeladen. Vorhandene Dateien bleiben vollständig geprüft.')
        _verify(config, plan, progress, cancel, preparing=True)
        return plan
    except _Cancelled:
        raise ClientError('Torrent-Importvorbereitung abgebrochen; keine Dateien geändert.') from None
    except (_FileError, OSError, RuntimeError) as error:
        if isinstance(error, ClientError):
            raise
        raise ClientError(str(error) if isinstance(error, _FileError) else 'Torrent-Quelldateien oder Zielpfade sind nicht sicher erreichbar.') from None
    finally:
        if radarr is not None and callable(getattr(radarr, 'close', None)):
            radarr.close()


def verify_import_plan(config, plan, progress, cancel):
    """Re-read every source before any links; never use cached piece results."""
    try:
        return _verify(config, plan, progress, cancel)
    except _Cancelled:
        raise ClientError('Torrent-Importprüfung abgebrochen; keine Dateien geändert.') from None
    except (_FileError, OSError, RuntimeError) as error:
        if isinstance(error, ClientError):
            raise
        raise ClientError(str(error) if isinstance(error, _FileError) else 'Torrent-Importdateien konnten nicht sicher erneut geprüft werden.') from None
