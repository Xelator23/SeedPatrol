"""Join a saved library selection, live Arr file identities and completed tracker downloads."""

from collections import Counter, defaultdict
from pathlib import Path
from uuid import uuid4

from . import release_arr, release_sources
from .clients import ClientError
from .release_files import inspect_video
from .scanner import _FileError, _check_cancel
from .seedvault_arr import _object, identifier
from .series_scope import in_scope, series_scope_title
from .sonarr import _file_path


_STALE = 'Die Bibliotheksdatei oder Zuordnung hat sich geändert. Bitte neu scannen.'
_FIELDS = ('group', 'quality', 'resolution', 'video', 'audio', 'score')


def selection(store, library, selector):
    scope = selector.get('series_scope')
    movies = (store.snapshot(library) or {}).get('movies', [])
    rows = [r for r in movies if (in_scope(r, scope) if scope else r['id'] == selector['movie_id'])]
    if not rows or len({r['id'] for r in rows}) != len(rows) or any(not identifier(r['id']) for r in rows):
        raise ClientError('Keine eindeutige Auswahl im letzten Scan. Bitte neu scannen.')
    owner_id = rows[0]['series_id'] if library == 'sonarr' else rows[0]['id']
    if not identifier(owner_id):
        raise ClientError(_STALE)
    title = series_scope_title(rows[0], scope) if scope else rows[0]['title']
    return dict(library=library, owner_id=owner_id, rows=rows, title=title)


def trackers(store):
    with store.lock:
        selected = store.preferences().get('selected_trackers') or []
        groups = [t for t in store.list_trackers() if t['id'] in selected and not t['ignored']]
    if not groups:
        raise ClientError('Bitte zuerst einen Tracker auswählen.')
    return groups


def owner(client, job, planner):
    series = job['library'] == 'sonarr'
    route = 'series' if series else 'movie'
    record = _object(client, 'GET', f"api/v3/{route}/{job['owner_id']}")
    path = Path(record.get('path') or '')
    if (record['id'] != job['owner_id'] or not path.is_absolute() or '..' in path.parts
            or path == planner.movies or not path.is_relative_to(planner.movies)
            or not identifier(record.get('tvdbId' if series else 'tmdbId'))):
        raise ClientError(_STALE)
    planner.directory(path)
    return record


def owner_identity(record):
    return tuple(record.get(k) for k in ('id', 'path', 'tvdbId', 'tmdbId', 'qualityProfileId', 'seriesType'))


def _episode_ids(row):
    return tuple(sorted(e['id'] for e in row.get('episodes', [])))


def _episode_groups(client, **params):
    rows = client._list('api/v3/episode', params=dict(params, includeEpisodeFile='true'))
    groups = defaultdict(list)
    for episode in rows:
        if episode.get('hasFile') is False:
            continue
        file_id = episode.get('episodeFileId')
        if identifier(file_id):
            groups[file_id].append(episode)
    return groups


def target(planner, record, row, groups=None, *, replaced=False):
    """One old file must be replaced as a unit, including all its episodes."""
    if groups is None:
        raw = record.get('movieFile')
        if (record.get('hasFile') is False or not isinstance(raw, dict)
                or raw.get('movieId', record['id']) != record['id']
                or record.get('movieFileId', raw.get('id')) != raw.get('id')):
            raise ClientError(_STALE)
    else:
        entries = groups.get(row['id']) if not replaced else next(iter(groups.values()), [])
        expected = sorted((ep['id'], ep['season'], ep['number']) for ep in row['episodes'])
        if (not entries or not expected or row['series_id'] != record['id']
                or row.get('tvdb_id') != record['tvdbId']
                or any(ep.get('seriesId') != record['id'] or not identifier(ep.get('id')) for ep in entries)
                or sorted((ep['id'], ep.get('seasonNumber'), ep.get('episodeNumber')) for ep in entries) != expected):
            raise ClientError(_STALE)
        raw = entries[0].get('episodeFile')
        if (not isinstance(raw, dict) or raw.get('seriesId') != record['id']
                or any(ep.get('episodeFileId') != raw.get('id') or ep.get('episodeFile') != raw for ep in entries)):
            raise ClientError(_STALE)
    path = _file_path(Path(record['path']), raw)
    if not identifier(raw.get('id')) or not path:
        raise ClientError(_STALE)
    video = inspect_video(planner, path)
    if raw.get('size') != video.st.st_size or not replaced and (
            video.path != Path(row['path']) or row.get('size') != video.st.st_size):
        raise ClientError(_STALE)
    display = dict(release_arr.describe(raw), path=path, size=video.st.st_size)
    return video, raw['id'], display


def refresh_target(client, planner, job, choice, *, replaced=False):
    record = owner(client, job, planner)
    if owner_identity(record) != job['owner']:
        raise ClientError(_STALE)
    row = choice['row']
    groups = None
    if job['library'] == 'sonarr':
        file_id = row['id']
        if replaced:
            files = _episode_groups(client, episodeIds=list(_episode_ids(row)))
            if len(files) != 1:
                raise ClientError('Sonarr bestätigt noch keine gemeinsame neue Episodendatei.')
            file_id = next(iter(files))
        groups = _episode_groups(client, episodeFileId=file_id)
        if set(groups) != {file_id}:
            raise ClientError(_STALE)
    video, file_id, display = target(planner, record, row, groups, replaced=replaced)
    if not replaced and (file_id != choice['file_id'] or video.signature != choice['target_signature']
                         or display != choice['current']):
        raise ClientError(_STALE)
    return video


def reports(client, job, folder):
    records = release_arr.inspect_import(client, job['library'], folder, job['owner_id'])
    # An ambiguous Arr response should not be resolved by list order.
    by_path = {}
    for entry in records:
        path = Path(entry['path'])
        by_path[path] = entry if path not in by_path else None
    return by_path


def _sources(planner, sources):
    folders = defaultdict(list)
    for source in sources:
        try:
            file = inspect_video(planner, source['path'], source=True)
        except (ClientError, _FileError, OSError):
            continue
        if file.st.st_size != source['size']:
            continue
        # Never submit the entire shared download directory to Arr for parsing.
        folder = file.path.parent if file.path.parent != Path(source['save_path']) else file.path
        folders[str(folder)].append((source, file))
    return folders


def prepare(planner, client, qbit, job, selected):
    library, cancel = job['library'], planner.cancel
    record = owner(client, job, planner)
    job.update(owner=owner_identity(record), root=Path(record['path']),
               settings=release_arr.validate_settings(client, library))
    inventory = qbit.torrents()
    protected = release_sources.library_sources(qbit, job['root'], inventory=inventory, cancel=cancel)
    groups = _episode_groups(client, seriesId=record['id']) if library == 'sonarr' else None
    claims = Counter()
    for episodes in (groups or {}).values():
        file = episodes[0].get('episodeFile')
        if isinstance(file, dict) and (path := _file_path(job['root'], file)):
            claims[Path(path)] += 1
    rows, targets, choices = [], {}, {}
    for row in job['rows']:
        _check_cancel(cancel)
        current = dict(path=row['path'], size=row['size'])
        public = dict(id=row['id'], title=row['title'], current=current, options=[], reason='')
        rows.append(public)
        if claims[Path(row['path'])] > 1:
            public['reason'] = 'Sonarr ordnet denselben Pfad mehreren Episodendateien zu.'
            continue
        if Path(row['path']) in protected or any(
                s.get('status') == 'shared' for s in row.get('statuses', {}).values()):
            public['reason'] = 'qBittorrent verwendet die Datei direkt aus der Bibliothek.'
            continue
        try:
            old, file_id, display = target(planner, record, row, groups)
        except (ClientError, _FileError, OSError):
            public['reason'] = 'Keine sichere aktuelle Bibliotheksdatei. Pfad, Nutzung und Scan prüfen.'
            continue
        current.update(display)
        ids = _episode_ids(row)
        if ids in targets:
            raise ClientError(_STALE)
        targets[ids] = (old, file_id, row, public)

    sources = release_sources.discover(qbit, selected, library, record, cancel, planner.progress,
                                       inventory=inventory) if targets else []
    folders = _sources(planner, sources)
    unavailable = False
    for n, (folder, items) in enumerate(folders.items(), 1):
        _check_cancel(cancel)
        planner.progress(dict(phase='release_preview', current=n, total=len(folders),
                              detail='Release-Zuordnung prüfen'))
        try:
            parsed = reports(client, job, folder)
        except ClientError:
            unavailable = True
            continue
        for source, file in items:
            _check_cancel(cancel)
            entry = parsed.get(file.path)
            if (not entry or entry['owner_id'] != job['owner_id']
                    or entry.get('size') not in (None, source['size'])):
                continue
            ids = tuple(sorted(entry['episode_ids']))
            if ids not in targets:
                continue
            old, file_id, row, public = targets[ids]
            if file.identity == old.identity:
                public['reason'] = 'Diese Version ist bereits verlinkt.'
                continue
            if file.st.st_dev != old.st.st_dev:
                public['reason'] = 'Die Quelle liegt auf einem anderen Dateisystem.'
                continue
            if old.st.st_size == file.st.st_size:
                try:
                    if planner.digest(old) == planner.digest(file):
                        public['reason'] = 'Inhalt identisch. Bitte „Hardlinks erstellen“ verwenden.'
                        continue
                except (_FileError, OSError):
                    public['reason'] = 'SHA-Vergleich fehlgeschlagen. Dateien prüfen und erneut scannen.'
                    continue
            key = uuid4().hex
            option = {field: entry.get(field) for field in _FIELDS}
            option.update(id=key, tracker=source['tracker'], torrent=source['torrent'],
                          path=source['path'], size=source['size'])
            public['options'].append(option)
            choices[key] = dict(row=row, source=source, source_signature=file.signature, report=entry,
                                file_id=file_id, target_signature=old.signature, folder=folder,
                                current=public['current'])
    for row in rows:
        if row['options']:
            row['reason'] = ''
        elif not row['reason']:
            row['reason'] = ('Die Bibliothek konnte mindestens einen Quellordner nicht prüfen.' if unavailable else
                             'Kein vollständiger, eindeutig zugeordneter anderer Release auf den gewählten Trackern.')
    job['choices'] = choices
    return rows
