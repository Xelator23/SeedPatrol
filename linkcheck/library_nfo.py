"""Verify original torrent NFOs and add only missing links beside library videos."""

from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path, PurePosixPath
import re

from .clients import ClientError, RadarrClient, create_torrent_client
from .history import _text
from .nfo_pieces import verify_nfo_pieces
from .repair_fs import _Directory, _content_stamp
from .repair_plan import _STABLE_STATES, _VIDEO, _sample
from .scanner import (_FileError, _check_cancel, _has_movie_file, _hash_file, _inspect,
                      _radarr_file)
from .series_match import _numbers, _scope_hint
from .sonarr import SonarrClient
from .sonarr_nfo import (_check_destination, _link, _reason, _series_candidate, _target,
                         _tracker_matches, _words)
from .torrent_import_fs import _complete_files
from .torrent_meta import parse_torrent


def _library(config, scope, cancel, warnings):
    series = scope['library'] == 'sonarr'
    key = scope['series_id'] if series else scope['movie_id']
    if scope['library'] not in ('radarr', 'sonarr') or type(key) is not int or key <= 0:
        raise ClientError('Bitte genau einen Film oder eine Serie zur NFO-Reparatur auswählen.')
    root = Path(config.series_root if series else config.movie_root)
    if series:
        with closing(SonarrClient(config)) as service:
            rows = service.series_files(key)
        if any(type(r.get('series_id')) is not int or r['series_id'] != key for r in rows):
            raise ClientError('Die Folgendateien gehören nicht zur ausgewählten Serie.')
    else:
        with closing(RadarrClient(config)) as service:
            rows = [r for r in service.movies() if r.get('id') == key]
        if len(rows) != 1:
            raise ClientError('Der Radarr-Film konnte nicht eindeutig zugeordnet werden.')
    videos, seen, names = defaultdict(list), set(), {_words(scope.get('title'))}
    for row in rows:
        _check_cancel(cancel)
        if type(row.get('id')) is not int or row['id'] <= 0 or row['id'] in seen:
            raise ClientError('Die Mediathek meldet keine eindeutige Dateizuordnung.')
        seen.add(row['id'])
        entry, path = _radarr_file(row)
        folder = Path(row.get('path') or '')
        if (not path or not _has_movie_file(row, entry) or not folder.is_absolute()
                or folder == root or not folder.is_relative_to(root) or not Path(path).is_relative_to(folder)
                or Path(path).suffix.casefold() not in _VIDEO):
            warnings.append('Eine Videodatei fehlt oder liegt außerhalb des zugehörigen Ordners.')
            continue
        try:
            local = _inspect(path, Path(config.data_root), (root,))
        except _FileError as exc:
            warnings.append(_reason(exc))
            continue
        if local.st.st_size <= 0 or entry.get('size', local.st.st_size) != local.st.st_size:
            warnings.append('Die Videogröße stimmt nicht mit der Mediathek überein.')
            continue
        videos[local.st.st_size].append((local, row))
        names.add(_words(row.get('series_title' if series else 'title')))
        names.add(_words(row.get('originalTitle')))
        names.add(_words(entry.get('sceneName')))
    return videos, {' ' + name + ' ' for name in names if name}


def _same_video(source, local, store, progress, cancel):
    if source.identity == local.identity:
        return source.signature == local.signature and (
            source.path == local.path or min(source.st.st_nlink, local.st.st_nlink) >= 2)

    def report(done, total):
        progress(dict(detail='Videokopie mit SHA-256 prüfen', bytes_done=done, bytes_total=total))

    return _hash_file(local, store, cancel, report) == _hash_file(source, store, cancel, report)


def _episode_matches(name, row):
    _, season, numbers = _scope_hint(name, None)
    return ((season is None or row['season'] == season)
            and (not numbers or numbers == _numbers(row)[1]))


def _owners(nfo, videos, anchors, series, only_nfo):
    """Keep a single pack NFO only when every video proves the same destination."""
    if series and only_nfo and len(videos) > 1 and not _scope_hint(nfo, None)[2]:
        directory = nfo.parent
        if len(directory.parts) == 2 and directory.name.casefold() in {'nfo', 'nfos', 'info'}:
            directory = directory.parent
        if len(directory.parts) == 1:
            group = list(anchors.values())
            if (len(group) != len(videos) or len({row['id'] for _, _, row in group}) != len(videos)
                    or len({(local.path.parent, row['season']) for _, local, row in group}) != 1
                    or not all(_episode_matches(nfo, row) for _, _, row in group)):
                return []
            return group
    peers = [v for v in videos if v.parent == nfo.parent]
    if not peers and nfo.parent.name.casefold() in {'nfo', 'nfos', 'info'}:
        peers = [v for v in videos if v.parent == nfo.parent.parent]
    same = [v for v in (peers or videos) if v.stem.casefold() == nfo.stem.casefold()]
    choices = same or peers
    if series and _scope_hint(nfo, None)[2]:
        choices = [v for v in (choices or videos) if v in anchors and _episode_matches(nfo, anchors[v][2])]
    if len(choices) != 1 or choices[0] not in anchors:
        return []
    anchor = anchors[choices[0]]
    if series and not _episode_matches(nfo, anchor[2]):
        return []
    return [anchor]


def _check_folder(file, other_names=()):
    """Never add another name for an existing film or episode NFO."""
    target, video = Path(file['target']), Path(file['video'])
    with _Directory(target.parent) as folder:
        if folder.identity != file['parent']:
            raise ClientError('Der Mediathek-Ordner wurde seit der Prüfung verändert.')
        for path in target.parent.iterdir():
            if path.suffix.casefold() != '.nfo':
                continue
            if (file['series_id'] is not None and len(file['video_ids']) == 1
                    and path.name.casefold() != target.name.casefold()
                    and path.stem.casefold() != video.stem.casefold()):
                _, season, numbers = _scope_hint(PurePosixPath(path.name), None)
                if ((season is not None and season != file['season'])
                        or (numbers and numbers.isdisjoint(file['episodes']))
                        or (not numbers and (path.stem.casefold() in {'tvshow', 'season'}
                                             or path.stem.casefold() in file['siblings']
                                             or path in other_names))):
                    continue
            raise ClientError('Bereits eine NFO im Zielordner vorhanden oder Zuordnung unklar.')


def _candidate(source, owners, series, siblings):
    _, local, row = owners[0]
    target = local.path.parent / source.path.name
    parent = _check_destination(target)
    if source.st.st_dev != parent[0]:
        raise ClientError('NFO und Mediathek liegen auf unterschiedlichen Dateisystemen.')
    if any(source.identity in (a.identity, b.identity) for a, b, _ in owners):
        raise ClientError('Die NFO ist keine eigenständige Begleitdatei.')
    title = row['title'] if len(owners) == 1 else f"{row['series_title']} · Staffel {row['season']}"
    file = dict(source=str(source.path), target=str(target), title=title,
                video_ids=tuple(r['id'] for _, _, r in owners),
                series_id=row['series_id'] if series else None, season=row.get('season'), siblings=siblings,
                episodes=sorted(_numbers(row)[1]) if series else [],
                source_signature=source.signature, stamp=_content_stamp(source.st), parent=parent,
                video=str(local.path), video_checks=[(str(a.path), a.signature, str(b.path), b.signature)
                                                     for a, b, _ in owners])
    _check_folder(file)
    return file


def _plan(config, client, torrent, infohash, hosts, videos, library, progress, cancel, store, warnings):
    if not torrent or str(torrent.get('hash')).lower() != infohash:
        raise ClientError('Der ausgewählte Torrent ist nicht mehr verfügbar.')
    if not _tracker_matches(client, infohash, hosts):
        return None
    if (torrent.get('state') not in _STABLE_STATES or type(torrent.get('progress')) not in (int, float)
            or torrent['progress'] != 1 or torrent.get('amount_left', 0) != 0):
        raise ClientError('Der Torrent ist nicht vollständig oder wird noch geprüft.')
    items = client.files(infohash)
    if not any(str(item.get('name')).casefold().endswith('.nfo') for item in items):
        return None
    metadata = parse_torrent(client.export_torrent(infohash))
    records = metadata['files']
    if (metadata['infohash'] != infohash or not _complete_files(items, records)
            or torrent.get('total_size', metadata['total_length']) != metadata['total_length']):
        raise ClientError('Der Export und die vollständige Torrent-Dateiliste stimmen nicht überein.')
    by_name = {item['name']: item for item in items}
    series = library == 'sonarr'
    sources, nfos, video_names, anchors = [], {}, [], {}
    for i, record in enumerate(records):
        _check_cancel(cancel)
        name = PurePosixPath(record['relative_path'])
        item = by_name[record['relative_path']]
        if item.get('index', i) != i or type(item['progress']) not in (int, float):
            raise ClientError('Dateireihenfolge oder Fortschritt des Torrents ist ungültig.')
        path = _target(config, torrent, item)
        source = _inspect(path, Path(config.data_root), (Path(config.torrent_root),))
        if source.st.st_size != record['length']:
            raise ClientError('Eine Dateigröße weicht vom Torrent ab.')
        sources.append(source)
        if _sample(name):
            continue
        if name.suffix.casefold() == '.nfo':
            nfos[i] = name
        if name.suffix.casefold() not in _VIDEO:
            continue
        video_names.append(name)
        matched = [(source, local, row) for local, row in videos.get(record['length'], ())
                   if (not series or _episode_matches(name, row))
                   and _same_video(source, local, store, progress, cancel)]
        if len(matched) == 1:
            anchors[name] = matched[0]
    files, indices = [], set()
    for i, nfo in nfos.items():
        _check_cancel(cancel)
        owners = _owners(nfo, video_names, anchors, series, len(nfos) == 1)
        if not owners:
            warnings.append('Keine eindeutige Zuordnung der NFO zu einem bestätigten Video.')
            continue
        anchor = owners[0]
        try:
            siblings = frozenset(local.path.stem.casefold() for pairs in videos.values() for local, row in pairs
                                 if series and local.path.parent == anchor[1].path.parent and row['id'] != anchor[2]['id'])
            files.append(_candidate(sources[i], owners, series, siblings))
            indices.add(i)
        except (ClientError, _FileError, OSError) as exc:
            warnings.append(f"{_text(anchor[2]['title'], 180)} · {_reason(exc)}")
    if not files:
        return None
    verify_nfo_pieces(metadata, sources, indices, cancel)
    return dict(library=library, infohash=infohash, save_path=torrent['save_path'], files=files)


def _claims(file):
    return (*file['video_ids'], file['target'].casefold(), file['stamp'][:2])


def _collect(config, hosts, scope, progress, cancel, store, confirm):
    warnings, plans = [], []
    videos, titles = _library(config, scope, cancel, warnings)
    if not videos:
        return [], warnings or ['Keine lesbare Videodatei in der Mediathek gefunden.']
    names = scope['torrent_names']
    with closing(create_torrent_client(config)) as client:
        client.login()
        selected = [t for t in client.torrents() if t.get('name') in names or _series_candidate(t, titles)]
        for i, torrent in enumerate(selected, 1):
            _check_cancel(cancel)
            progress(dict(current=i, total=len(selected), detail='Torrent-NFOs mit der Mediathek abgleichen'))
            infohash = str(torrent.get('hash', '')).lower()
            if not re.fullmatch('[a-f0-9]{40}', infohash):
                warnings.append('Die NFO-Prüfung benötigt einen v1-Torrent.')
                continue
            try:
                if confirm:
                    torrent = client.torrent_by_hash(infohash)
                plan = _plan(config, client, torrent, infohash, hosts, videos, scope['library'],
                             progress, cancel, store, warnings)
                if plan:
                    plans.append(plan)
            except (ClientError, _FileError, OSError) as exc:
                warnings.append(_reason(exc))
    # Never choose the first of several releases for the same episode or destination.
    counts = Counter(key for plan in plans for file in plan['files'] for key in _claims(file))
    for plan in plans:
        unique = [file for file in plan['files'] if all(counts[key] == 1 for key in _claims(file))]
        if len(unique) != len(plan['files']):
            warnings.append('Mehrere NFOs oder Torrents für dasselbe Ziel. Mehrdeutige Zuordnung ausgelassen.')
        plan['files'] = unique
    title = _text(scope.get('title'), 180)
    if title:
        warnings = [warning if ' · ' in warning else f'{title} · {warning}' for warning in warnings]
    return [plan for plan in plans if plan['files']], warnings


def preview(config, hosts, scope, progress, cancel, store):
    return _collect(config, hosts, scope, progress, cancel, store, confirm=False)


def apply(config, hosts, scope, plans, progress, cancel, check_write, store):
    """Rebuild the candidate set, including conflicts. Never add an unconfirmed file."""
    current, warnings = _collect(config, hosts, scope, progress, cancel, store, confirm=True)
    result = dict(linked=0, skipped=0, warnings=warnings)
    linked_paths = set()
    root = Path(config.series_root if scope['library'] == 'sonarr' else config.movie_root)
    data_root, torrent_root = Path(config.data_root), Path(config.torrent_root)
    for plan in plans:
        _check_cancel(cancel)
        try:
            if plan not in current:
                raise ClientError('Zuordnung geändert oder NFO nicht mehr verfügbar. Erneut prüfen.')
            check_write(plan)
        except (ClientError, OSError) as exc:
            warnings.append(f"{_text(plan['files'][0]['title'], 180)} · {_reason(exc)}")
            result['skipped'] += len(plan['files'])
            continue
        for file in plan['files']:
            try:
                for original, stamp, local, signature in file['video_checks']:
                    if (_inspect(original, data_root, (torrent_root,)).signature != stamp
                            or _inspect(local, data_root, (root,)).signature != signature):
                        raise ClientError('Ein Video wurde seit der NFO-Prüfung verändert.')
                if _inspect(file['source'], data_root, (torrent_root,)).signature != file['source_signature']:
                    raise ClientError('Die NFO wurde seit der Prüfung verändert.')
                _check_folder(file, linked_paths)
                _link(file)
                linked_paths.add(Path(file['target']))
                result['linked'] += 1
            except (ClientError, _FileError, OSError) as exc:
                warnings.append(f"{_text(file['title'], 180)} · {_reason(exc)}")
                result['skipped'] += 1
    return result
