"""Recover missing NFOs/subtitles for almost complete, existing cross-seeds."""

from collections import Counter, defaultdict
from contextlib import closing
import os
from pathlib import Path, PurePosixPath
import re

from .clients import ClientError, RadarrClient, create_torrent_client
from .history import _text
from .library_nfo import _episode_matches
from .nfo_pieces import verify_sidecar_pieces
from .repair_fs import _Directory, _content_stamp
from .repair_plan import _SUBTITLE, _VIDEO, _sample
from .scanner import _FileError, _check_cancel, _has_movie_file, _inspect, _radarr_file
from .series_match import _scope_hint
from .sonarr import SonarrClient
from .sonarr_nfo import (_ACTIVE, _STOPPED, _check_destination, _check_download, _check_torrent,
                         _link, _local, _reason, _resume_verified, _series_files, _target,
                         _tracker_matches, _wait_stopped)
from .torrent_import_fs import _make_directories
from .torrent_meta import parse_torrent


_FOLDERS = {'nfo', 'nfos', 'info', 'subs', 'subtitles'}
_FAILURES = (OSError, _FileError, ClientError)


def _root(config, library):
    if library not in ('radarr', 'sonarr'):
        raise ClientError('Unbekannte Mediathek für die Cross-Seed-Reparatur.')
    return Path(config.series_root if library == 'sonarr' else config.movie_root)


def _eligible(torrent, options):
    value = torrent.get('progress')
    return (torrent.get('state') in _ACTIVE | _STOPPED and type(value) in (int, float)
            and options['min_progress'] / 100 <= value < 1
            and isinstance(torrent.get('hash'), str) and re.fullmatch('[a-f0-9]{40}', torrent['hash'], re.I))


def _kind(item, options):
    if type(item.get('progress')) not in (int, float) or item['progress'] != 0:
        return None
    suffix = PurePosixPath(str(item.get('name'))).suffix.casefold()
    if suffix == '.nfo' and options['nfo']:
        return 'nfo'
    if suffix in _SUBTITLE and options['subtitles']:
        return 'subtitle'
    return None


def _library(config, library, sizes, progress, cancel, series_id=None):
    """Stat only files with plausible sizes. A size match alone never qualifies."""
    root = _root(config, library)
    _check_cancel(cancel)
    if library == 'sonarr':
        def reading(current, total, title):
            progress(dict(current=current, total=total, detail='Sonarr liest ' + title))
        with closing(SonarrClient(config)) as service:
            rows = (_series_files(service, series_id) if series_id is not None else
                    service.library(check_cancel=lambda: _check_cancel(cancel), progress=reading)['files'])
    else:
        with closing(RadarrClient(config)) as service:
            rows = service.movies()
    identities = defaultdict(list)
    for row in rows:
        _check_cancel(cancel)
        entry, path = _radarr_file(row)
        folder = Path(row.get('path') or '')
        if (not path or not _has_movie_file(row, entry) or entry.get('size') not in sizes
                or type(row.get('id')) is not int or row['id'] <= 0
                or not folder.is_absolute() or folder == root or not folder.is_relative_to(root)
                or not Path(path).is_relative_to(folder) or Path(path).suffix.casefold() not in _VIDEO):
            continue
        try:
            local = _inspect(path, Path(config.data_root), (root,))
        except _FileError:
            continue
        if local.st.st_size == entry['size'] and local.st.st_nlink >= 2:
            identities[local.identity].append((local, row))
    return identities


def _anchors(library, identities, names, sources):
    anchors = {}
    for name, source in zip(names, sources):
        if name.suffix.casefold() not in _VIDEO or _sample(name):
            continue
        pairs = identities.get(source.identity, [])
        if len(pairs) != 1:
            raise ClientError('Kein eindeutiger Video-Hardlink zur gewählten Mediathek.')
        local, row = pairs[0]
        if (local.path == source.path or local.signature != source.signature or source.st.st_nlink < 2
                or library == 'sonarr' and not _episode_matches(name, row)):
            raise ClientError('Der Video-Hardlink passt nicht zur Mediathek.')
        anchors[name] = (local, row)
    keys = {row['series_id' if library == 'sonarr' else 'id'] for _, row in anchors.values()}
    if len(keys) != 1 or len({row['id'] for _, row in anchors.values()}) != len(anchors):
        raise ClientError('Kein eindeutiger Film oder Serienpack mit verknüpften Videos.')
    return anchors


def _owner(name, anchors, series):
    directory = name.parent
    if directory.name.casefold() in _FOLDERS:
        directory = directory.parent
    choices = [v for v in anchors if v.parent == directory] or list(anchors)
    if series:
        choices = [v for v in choices if _episode_matches(name, anchors[v][1])]
    stem = name.stem.casefold()
    same = [v for v in choices if stem == v.stem.casefold() or stem.startswith(v.stem.casefold() + '.')]
    choices = same or choices
    if len(choices) == 1:
        return (*anchors[choices[0]], False)
    # A single pack NFO may belong to a whole season in a common library folder.
    if (series and name.suffix.casefold() == '.nfo' and len(choices) == len(anchors)
            and len(directory.parts) == 1 and not _scope_hint(name, None)[2]
            and len({(local.path.parent, row['season']) for local, row in anchors.values()}) == 1):
        return (*anchors[choices[0]], True)
    raise ClientError('Begleitdatei nicht eindeutig einem Video oder einer Staffel zugeordnet.')


def _source(config, library, anchors, name, length, cancel):
    video, row, pack = _owner(name, anchors, library == 'sonarr')
    folders = [video.path.parent]
    matches, renamed = [], []
    for folder in folders:
        _check_cancel(cancel)
        with _Directory(folder) as directory:
            for path in folder.iterdir():
                if folder == video.path.parent and path.name.casefold() in _FOLDERS and path.is_dir():
                    folders.append(path)
                    continue
                if path.suffix.casefold() != name.suffix.casefold():
                    continue
                stem, base = path.stem.casefold(), video.path.stem.casefold()
                known = path.name.casefold() == name.name.casefold() or not pack and (
                    stem == base or stem.startswith(base + '.') or library == 'radarr' and stem == 'movie')
                if not known and (pack or library == 'sonarr' and not _episode_matches(PurePosixPath(path.name), row)):
                    continue
                source = _inspect(path, Path(config.data_root), (_root(config, library),))
                if source.st.st_size == length and source.identity != video.identity:
                    (matches if known else renamed).append(source)
            directory.verify()
    # A renamed sidecar is only a candidate. The complete torrent pieces must
    # still match, including any bytes shared with its neighbouring files.
    matches = matches or renamed
    if len(matches) != 1:
        raise ClientError(f'Keine eindeutige Begleitdatei passender Größe für {name.name}.')
    return matches[0], row


def _destination(target):
    try:
        return target.parent, _check_destination(target, 'Begleitdatei')
    except FileNotFoundError:
        # qBittorrent may not yet have created an entirely missing Subs folder.
        if target.parent.name.casefold() not in _FOLDERS:
            raise
        with _Directory(target.parent.parent) as parent:
            return parent.path, parent.identity


def _storage(config, torrent, release):
    """Only trust a distinct download path with one exact, exclusive content root."""
    save = Path(torrent['save_path'])
    temp = Path(torrent.get('download_path') or save)
    if save == temp:
        return save
    content = Path(torrent.get('content_path') or '')
    if content not in (save / release, temp / release):
        raise ClientError('Temporäre Ablage und Speicherort sind nicht eindeutig zugeordnet.')
    other = temp if content.parent == save else save
    for base in (save, temp):
        _target(config, {'save_path': str(base)}, {'name': release})
    # Never ask the client to recheck a torrent that could collide with a
    # second directory when qBittorrent moves completed downloads itself.
    with _Directory(content.parent) as current:
        try:
            with _Directory(other) as alternate:
                if alternate.identity[0] != current.identity[0]:
                    raise ClientError('Temporärer und regulärer Speicher liegen auf verschiedenen Dateisystemen.')
                try:
                    (other / release).lstat()
                except FileNotFoundError:
                    pass
                else:
                    raise ClientError('Torrent-Ordner ist am zweiten Speicherort bereits belegt.')
        except FileNotFoundError:
            if other == save:
                raise ClientError('Endgültiger Speicherort ist nicht verfügbar.') from None
    return content.parent


def _confirmed_targets(config, torrent, plan):
    base = _storage(config, torrent, plan['release'])
    storage = dict(save_path=str(base))
    for name, local, stamp, _ in plan['videos']:
        video = _local(config, _target(config, storage, {'name': name}))
        source = _inspect(local, Path(config.data_root), (_root(config, plan['library']),))
        if source.identity != video.identity or _content_stamp(video.st) != stamp or video.st.st_nlink < 2:
            raise ClientError('Video-Hardlink hat sich geändert. Kein Start.')
    return [_target(config, storage, {'name': f['relative']}) for f in plan['files']]


def _plan(config, library, identities, client, torrent, items, options, cancel):
    _check_torrent(torrent, _STOPPED | _ACTIVE, separate_storage=True)
    if not _eligible(torrent, options):
        raise ClientError('Der Torrent ist nicht mehr im gewählten Fortschrittsbereich.')
    infohash = torrent['hash'].lower()
    metadata = parse_torrent(client.export_torrent(infohash))
    manifest = metadata['files']
    if (metadata['infohash'] != infohash or len(items) != len(manifest)
            or torrent.get('total_size') != metadata['total_length']):
        raise ClientError('Der Torrent-Export passt nicht zum vorhandenen Torrent.')
    base = _storage(config, torrent, metadata['name'])
    storage = dict(save_path=str(base))
    by_name = {item['name']: item for item in items if isinstance(item.get('name'), str)}
    names, sources, missing = [], [], set()
    for i, record in enumerate(manifest):
        _check_cancel(cancel)
        name = record['relative_path']
        item = by_name.get(name)
        if not item or item.get('size') != record['length'] or item.get('index', i) != i:
            raise ClientError('Dateinamen, Reihenfolge oder Größen weichen vom Torrent-Export ab.')
        names.append(PurePosixPath(name))
        if _kind(item, options):
            missing.add(i)
            sources.append(None)
        else:
            sources.append(_local(config, _target(config, storage, item)))
    if not missing:
        raise ClientError('Keine freigegebene Begleitdatei fehlt mehr.')
    anchors = _anchors(library, identities, names, sources)
    files = []
    for i in sorted(missing):
        name = names[i]
        item = by_name[str(name)]
        target = _target(config, storage, item)
        directory, parent = _destination(target)
        source, row = _source(config, library, anchors, name, item['size'], cancel)
        if source.st.st_dev != parent[0]:
            raise ClientError('Begleitdatei und Zielordner liegen auf unterschiedlichen Dateisystemen.')
        sources[i] = source
        files.append(dict(source=str(source.path), target=str(target), title=row['title'], relative=str(name),
                          movie_id=row['id'], series_id=row.get('series_id'), kind=_kind(item, options),
                          stamp=_content_stamp(source.st), directory=str(directory), parent=parent))
    if len({sources[i].identity for i in missing}) != len(files):
        raise ClientError('Die Zuordnung der Begleitdateien ist nicht eindeutig.')
    verified = verify_sidecar_pieces(metadata, sources, missing, cancel, subtitles=options['subtitles'])
    _check_download(metadata, by_name, sources, verified)
    left = torrent.get('amount_left')
    if type(left) is not int or not 0 < left <= sum(verified):
        raise ClientError('Die verbleibende Datenmenge passt nicht zu den geprüften Torrent-Pieces.')
    videos = [(str(name), str(local.path), _content_stamp(local.st), row['id'])
              for name, (local, row) in anchors.items()]
    return dict(infohash=infohash, library=library, save_path=torrent['save_path'], name=_text(torrent.get('name'), 180),
                movie_id=files[0]['movie_id'], episode_files=[v[3] for v in videos] if library == 'sonarr' else [],
                files=files, manifest=manifest, active=torrent['state'] in _ACTIVE, progress=torrent['progress'],
                videos=videos, release=metadata['name'], download_path=torrent.get('download_path'))


def _sizes(items):
    return {f['size'] for f in items if type(f.get('size')) is int and f['size'] > 0
            and PurePosixPath(str(f.get('name'))).suffix.casefold() in _VIDEO}


def preview(config, library, hosts, options, progress, cancel):
    _root(config, library)
    _check_cancel(cancel)
    candidates, plans, warnings, sizes = [], [], [], set()
    with closing(create_torrent_client(config)) as client:
        client.login()
        torrents = [t for t in client.torrents() if _eligible(t, options)]
        for n, torrent in enumerate(torrents, 1):
            _check_cancel(cancel)
            progress(dict(current=n, total=len(torrents), detail='Unvollständige Torrents prüfen'))
            infohash = torrent['hash'].lower()
            try:
                if not _tracker_matches(client, infohash, hosts):
                    continue
                items = client.files(infohash)
                video_sizes = _sizes(items)
                if video_sizes and any(_kind(f, options) for f in items):
                    candidates.append((torrent, items))
                    sizes.update(video_sizes)
            except _FAILURES as exc:
                warnings.append(f"{_text(torrent.get('name'), 120)} · {_reason(exc)}")
        if not candidates:
            return [], warnings
        identities = _library(config, library, sizes, progress, cancel)
        # Trackers may also contain torrents for other libraries.
        local_sizes = {local.st.st_size for entries in identities.values() for local, _ in entries}
        for n, (torrent, items) in enumerate(candidates, 1):
            _check_cancel(cancel)
            title = _text(torrent.get('name'), 120)
            progress(dict(current=n, total=len(candidates), detail=title))
            if local_sizes.isdisjoint(_sizes(items)):
                warnings.append(f'{title} · Kein Video-Hardlink zur gewählten Mediathek gefunden.')
                continue
            try:
                plans.append(_plan(config, library, identities, client, torrent, items, options, cancel))
            except _FAILURES as exc:
                warnings.append(f'{title} · {_reason(exc)}')
    paths = Counter(f['target'].casefold() for plan in plans for f in plan['files'])
    approved = []
    for plan in plans:
        if any(paths[f['target'].casefold()] != 1 for f in plan['files']):
            warnings.append(f"{plan['name']} · Mehrere Torrents beanspruchen dasselbe Ziel.")
        else:
            approved.append(plan)
    return approved, warnings


def _install(file):
    directory, target = Path(file['directory']), Path(file['target'])
    if directory != target.parent:
        with _Directory(directory) as parent:
            if parent.identity != file['parent']:
                raise ClientError('Der übergeordnete Zielordner wurde ausgetauscht.')
            _make_directories(directory, target.parent, [])
            parent.verify()
        file = dict(file, parent=_check_destination(target, 'Begleitdatei'))
    _link(file)


def apply(config, library, hosts, options, plans, progress, cancel, check_write):
    result = dict(linked=0, rechecked=0, resumed=0, skipped=0, warnings=[])
    with closing(create_torrent_client(config)) as client:
        client.login()
        for n, plan in enumerate(plans, 1):
            _check_cancel(cancel)
            infohash, files = plan['infohash'], plan['files']
            title = plan['name'] or files[0]['title']
            progress(dict(current=n, total=len(plans), detail=title))
            created, stop_requested = 0, False
            try:
                if plan['library'] != library:
                    raise ClientError('Die gewählte Mediathek hat sich geändert.')
                sizes = {stamp[2] for _, _, stamp, _ in plan['videos']}
                identities = _library(config, library, sizes, progress, cancel, files[0].get('series_id'))
                torrent = client.torrent_by_hash(infohash)
                # Revalidate the live data before any stop and again while stopped.
                for active in ([True, False] if plan['active'] else [False]):
                    states = _ACTIVE if active else _STOPPED
                    _check_torrent(torrent, states, plan)
                    if not _tracker_matches(client, infohash, hosts):
                        raise ClientError('Tracker-Zuordnung hat sich geändert.')
                    fresh = _plan(config, library, identities, client, torrent, client.files(infohash), options, cancel)
                    if fresh != dict(plan, active=active):
                        raise ClientError('Die Zuordnung hat sich geändert. Neue Vorschau erforderlich.')
                    if any(not os.access(f['directory'], os.W_OK | os.X_OK) for f in files):
                        raise ClientError('Zielordner nicht beschreibbar.')
                    current = client.torrent_by_hash(infohash)
                    _check_torrent(current, states, plan)
                    if current.get('progress') != plan['progress']:
                        raise ClientError('Der Fortschritt hat sich geändert. Neue Vorschau erforderlich.')
                    _check_cancel(cancel)
                    if active:
                        check_write(plan)
                        stop_requested = True
                        client.stop_import(infohash)
                        torrent = _wait_stopped(client, plan)
                for file in files:
                    check_write(plan)
                    _install(file)
                    created += 1
                    result['linked'] += 1
                current = client.torrent_by_hash(infohash)
                _check_torrent(current, _STOPPED, plan)
                targets = _confirmed_targets(config, current, plan)
                for file, target in zip(files, targets, strict=True):
                    if str(target) != file['target'] or _content_stamp(_local(config, target).st) != file['stamp']:
                        raise ClientError('Eine Begleitdatei hat sich vor der Datenprüfung geändert.')
                check_write(plan)
                client.recheck(infohash)
                result['rechecked'] += 1
                progress(dict(detail=f'{title} · Warte auf 100 % in qBittorrent'))

                def before_start(verified):
                    if not _tracker_matches(client, verified['infohash'], hosts):
                        raise ClientError('Tracker-Zuordnung hat sich während der Prüfung geändert. Kein Start.')
                    check_write(verified)

                _resume_verified(config, client, plan, check_write=before_start,
                                 resolve_targets=lambda row: _confirmed_targets(config, row, plan))
                if plan['active']:
                    result['resumed'] += 1
            except _FAILURES as exc:
                result['skipped'] += len(files) - created
                hint = ' Status in qBittorrent prüfen.' if stop_requested or created else ''
                result['warnings'].append(f'{title} · {_reason(exc)}{hint}')
    return result
