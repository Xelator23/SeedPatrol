"""Repair missing torrent NFOs from Sonarr without ever replacing a file."""

from collections import defaultdict
from contextlib import closing
import os
from pathlib import Path, PurePosixPath
import re
import time

from .clients import ClientError, create_torrent_client
from .history import _text
from .nfo_pieces import verify_nfo_pieces
from .repair_fs import _Directory, _content_stamp
from .repair_plan import _VIDEO, _sample
from .scanner import _FileError, _check_cancel, _domain, _inspect, _radarr_file, _torrent_path
from .series_match import _numbers, _scope_hint
from .sonarr import SonarrClient
from .torrent_import_fs import _CHECKING, _DOWNLOADING, _STARTED, _checked_state
from .torrent_meta import parse_torrent


_STOPPED = {'stoppedDL', 'stoppedUP', 'pausedDL', 'pausedUP'}
_ACTIVE = _DOWNLOADING | {'forcedDL'}
_SEEDING = _STARTED | {'forcedUP'}
_POLL_SECONDS = 0.5
# Qui 1.38 can label the same two-second snapshot as fresh on consecutive reads.
_QUI_CONFIRM_INTERVAL = 2.2
_ACTION_TIMEOUT = 30
_CHECK_TIMEOUT = 30 * 60


def tracker_hosts(store, tracker_ids):
    active = {t['id']: t['hosts'] for t in store.list_trackers() if not t['ignored']}
    if not tracker_ids or any(key not in active for key in tracker_ids):
        raise ClientError('Bitte die aktiven Tracker für die NFO-Prüfung auswählen.')
    return {host for key in tracker_ids for host in active[key]}


def _local(config, path, *, series=False):
    root = config.series_root if series else config.torrent_root
    return _inspect(path, Path(config.data_root), (Path(root),))


def _series_files(sonarr, series_id):
    rows = sonarr.series_files(series_id)
    if any(type(row.get('series_id')) is not int or row['series_id'] != series_id for row in rows):
        raise ClientError('Die Folgendateien gehören nicht eindeutig zur gewählten Sonarr-Serie.')
    return rows


def read_series(config, series_id):
    with closing(SonarrClient(config)) as sonarr:
        return _series_files(sonarr, series_id)


def _words(text):
    return ' '.join(re.findall(r'[^\W_]+', str(text or '').casefold()))


def _series_names(identities, cancel):
    """Shortlist by title or original NFO release prefix. Never use names as proof."""
    names, folders = set(), set()
    for pairs in identities.values():
        for video, row in pairs:
            names.add(_words(row.get('series_title')))
            names.add(_words(re.split(r'\s*[\[(]', Path(row['path']).name, maxsplit=1)[0]))
            folders.add(video.path.parent)
    for folder in folders:
        _check_cancel(cancel)
        try:
            for path in folder.iterdir():
                if path.suffix.casefold() == '.nfo':
                    prefix = re.split(r'\b(?:s\d+(?:e\d+)?|\d+x\d+|season|staffel)\b', _words(path.stem), 1)[0]
                    names.add(re.sub(r'\s+(?:19|20)\d{2}$', '', prefix.strip()))
        except OSError:
            continue
    return {' ' + name + ' ' for name in names if name}


def _series_candidate(torrent, names):
    for value in (torrent.get('name'), Path(torrent.get('content_path') or '').name):
        label = ' ' + _words(value) + ' '
        if any(name in label for name in names):
            return True
    return False


def _episodes(config, rows, cancel):
    identities, by_episode = defaultdict(list), defaultdict(list)
    for row in rows:
        _check_cancel(cancel)
        _, path = _radarr_file(row)
        if not path or not row.get('path') or not Path(path).is_relative_to(row['path']):
            continue
        try:
            video = _local(config, path, series=True)
        except _FileError:
            continue
        if video.st.st_size > 0:
            identities[video.identity].append((video, row))
            key = video.st.st_size, row['season'], frozenset(_numbers(row)[1])
            by_episode[key].append((video, row))
    return identities, by_episode


def _target(config, torrent, item):
    target = _torrent_path(torrent.get('save_path', ''), item.get('name', ''))
    if (not target.is_absolute() or '..' in target.parts or not target.is_relative_to(config.torrent_root)
            or not target.is_relative_to(config.data_root)):
        raise ClientError('Der Zielpfad liegt außerhalb des Torrent-Ordners.')
    return target


def _anchors(config, torrent, items, episodes, *, single_series=False):
    """Prefer a video hardlink. For separate videos require an exact NFO release name."""
    identities, by_episode = episodes
    anchors = []
    for item in items:
        name = PurePosixPath(item.get('name', ''))
        if name.suffix.casefold() not in _VIDEO:
            continue
        try:
            video = _local(config, _target(config, torrent, item))
        except _FileError:
            continue
        if video.st.st_size != item.get('size'):
            continue
        _, season, numbers = _scope_hint(name, None)
        pairs = identities.get(video.identity, [])
        if not pairs and season is not None and numbers:
            # This is only a way to locate the NFO, never proof that the two videos match.
            for source, row in by_episode.get((video.st.st_size, season, frozenset(numbers)), []):
                anchors.append((name, source, row, False))
            continue
        if len(pairs) != 1:
            continue
        source, row = pairs[0]
        if source.path == video.path or source.signature != video.signature or video.st.st_nlink < 2:
            continue
        if (season is not None and row['season'] != season) or (numbers and _numbers(row)[1] != numbers):
            continue
        anchors.append((name, source, row, True))
    if single_series:
        # A recheck affects the entire torrent. Never pause a pack that also
        # contains episodes we cannot associate with this series.
        mapped = {name for name, *_ in anchors}
        if len(mapped) != len(anchors) or len({row['id'] for _, _, row, _ in anchors}) != len(anchors):
            return []
        for item in items:
            name = PurePosixPath(item['name'])
            if name.suffix.casefold() in _VIDEO and not _sample(name) and name not in mapped:
                return []
    return anchors


def _find_source(config, relative, anchors, length):
    """Match an original release NFO or the corresponding renamed Sonarr sidecar."""
    _, season, numbers = _scope_hint(relative, None)
    matches = []
    for video, local, row, linked in anchors:
        if season is not None and row['season'] != season or numbers and _numbers(row)[1] != numbers:
            continue
        same_stem = video.stem.casefold() == relative.stem.casefold()
        if not linked and not (season is not None and numbers):
            continue
        if not (same_stem or numbers or len(anchors) == 1 and video.parent == relative.parent):
            continue
        names = {relative.name.casefold()}
        if linked and (same_stem or numbers):
            names.add(local.path.with_suffix('.nfo').name.casefold())
        for path in local.path.parent.iterdir():
            if path.name.casefold() in names:
                matches.append((path, local, row))
    if len(matches) != 1:
        raise ClientError('Keine eindeutige NFO zur Sonarr-Folge gefunden.')
    path, local, row = matches[0]
    source = _local(config, path, series=True)
    if source.identity == local.identity or not length or source.st.st_size != length:
        raise ClientError('Die Sonarr-NFO passt nicht zur erwarteten NFO-Größe.')
    return source, row


def _missing(item):
    return (str(item.get('name', '')).casefold().endswith('.nfo')
            and type(item.get('progress')) in (int, float) and item['progress'] == 0)


def _check_destination(target, label='NFO'):
    with _Directory(target.parent) as folder:
        if folder.stat(target.name) or folder.stat(target.name + '.!qB'):
            raise ClientError(f'{label} oder Teildatei ist bereits vorhanden. Nichts überschrieben. Bei Bedarf neu prüfen.')
        return folder.identity


def _check_torrent(torrent, states, plan=None, *, separate_storage=False):
    if not torrent or torrent.get('state') not in states:
        raise ClientError('Der Torrent ist nicht im erwarteten Zustand. Bitte in qBittorrent prüfen.')
    if plan and (str(torrent.get('hash')).lower() != plan['infohash'] or torrent.get('save_path') != plan['save_path']):
        raise ClientError('Torrent oder Speicherort hat sich geändert.')
    if plan and plan.get('download_path'):
        if torrent.get('download_path') != plan['download_path']:
            raise ClientError('Der temporäre Downloadpfad hat sich geändert.')
    elif not separate_storage and torrent.get('download_path') and Path(torrent['download_path']) != Path(torrent['save_path']):
        raise ClientError('Abweichender temporärer Downloadpfad. Speicherort in qBittorrent prüfen.')


def _check_download(metadata, by_name, sources, verified):
    """Avoid interrupting a download when fixing NFOs cannot complete it."""
    for record, source, covered in zip(metadata['files'], sources, verified):
        item = by_name[record['relative_path']]
        progress, length = item.get('progress'), record['length']
        if type(item.get('priority')) is not int or item['priority'] <= 0:
            raise ClientError('Eine Datei ist abgewählt oder ihre Priorität ist unbekannt. Kein automatischer Stopp.')
        # A video may be short by the bytes in pieces shared with a missing NFO.
        # Account for rounding in the client's fractional progress.
        if (not source or source.st.st_size != length or type(progress) not in (int, float)
                or not 0 <= progress <= 1 or progress < 1 and (
                    not covered or (1 - progress) * length > covered + max(1, length * 1e-6))):
            raise ClientError('Weitere Daten fehlen oder sind nicht prüfbar. Kein automatischer Stopp.')


def _plan_one(config, client, torrent, items, anchors, cancel, *, single_series=False):
    _check_torrent(torrent, _STOPPED | _ACTIVE)
    infohash = torrent['hash'].lower()
    # Resolve each missing NFO before export. An episode number and size alone
    # must not qualify a separate video for a series-specific pause or recheck.
    resolved = {}
    unlinked = {row['id'] for _, _, row, linked in anchors if not linked} if single_series else set()
    for item in items:
        _check_cancel(cancel)
        if _missing(item):
            name = item['name']
            resolved[name] = _find_source(config, PurePosixPath(name), anchors, item.get('size'))
            unlinked.discard(resolved[name][1]['id'])
    if unlinked:
        # A pack may have other episodes whose original NFO is already present.
        for item in items:
            relative = PurePosixPath(item['name'])
            if relative.suffix.casefold() == '.nfo' and not _missing(item):
                _, row = _find_source(config, relative, anchors, item.get('size'))
                unlinked.discard(row['id'])
                if not unlinked:
                    break
        if unlinked:
            raise ClientError('Das Paket enthält Videos ohne eindeutige Zuordnung zur gewählten Serie.')
    metadata = parse_torrent(client.export_torrent(infohash))
    if metadata['infohash'] != infohash or len(items) != len(metadata['files']):
        raise ClientError('Der Torrent-Export passt nicht zum vorhandenen Torrent.')
    # The export defines piece order, the current client file list confirms the paths.
    by_name = {item['name']: item for item in items if isinstance(item.get('name'), str)}
    sources, missing, files = [], set(), []
    for i, record in enumerate(metadata['files']):
        _check_cancel(cancel)
        name, length = record['relative_path'], record['length']
        item = by_name.get(name)
        if not item or item.get('size') != length or item.get('index', i) != i:
            raise ClientError('Dateinamen, Reihenfolge oder Größen weichen vom Torrent-Export ab.')
        target = _target(config, torrent, item)
        if not _missing(item):
            try:
                sources.append(_local(config, target))
            except _FileError:
                sources.append(None)
            continue
        if item.get('priority') == 0:
            raise ClientError('Die NFO ist im Client abgewählt. Zuerst eine Download-Priorität setzen.')
        parent = _check_destination(target)
        source, row = resolved[name]
        if source.st.st_dev != parent[0]:
            raise ClientError('NFO und Torrent-Ordner liegen auf unterschiedlichen Dateisystemen.')
        missing.add(i)
        sources.append(source)
        files.append(dict(source=str(source.path), target=str(target), title=row['title'],
                          series_id=row['series_id'], movie_id=row['id'], season=row['season'],
                          episodes=sorted(_numbers(row)[1]), video=_radarr_file(row)[1],
                          stamp=_content_stamp(source.st), parent=parent))
    if not files or len({f['source'] for f in files}) != len(files):
        raise ClientError('Die NFO-Zuordnung ist nicht mehr eindeutig.')
    verified = verify_nfo_pieces(metadata, sources, missing, cancel)
    if torrent['state'] in _ACTIVE:
        _check_download(metadata, by_name, sources, verified)
    return dict(infohash=infohash, save_path=torrent['save_path'], files=files, library='sonarr',
                manifest=metadata['files'], active=torrent['state'] in _ACTIVE)


def _tracker_matches(client, infohash, hosts):
    return any(_domain(row.get('url')) in hosts for row in client.trackers(infohash))


def _reason(error):
    if isinstance(error, (ClientError, _FileError)):
        return _text(str(error), 300)
    return 'Ordner, Schreibrechte und gemeinsame Dateneinbindung prüfen.'


def preview(config, hosts, progress, cancel, *, series_rows=None):
    plans, warnings, targets = [], [], set()
    single_series = series_rows is not None
    _check_cancel(cancel)
    if not single_series:
        def reading(current, total, title):
            progress(dict(current=current, total=total, detail='Sonarr liest ' + title))
        with closing(SonarrClient(config)) as sonarr:
            series_rows = sonarr.library(check_cancel=lambda: _check_cancel(cancel), progress=reading)['files']
    episodes = _episodes(config, series_rows, cancel)
    if not episodes[0]:
        return [], ['Keine lesbaren Sonarr-Folgendateien gefunden.']
    names = _series_names(episodes[0], cancel) if single_series else None
    with closing(create_torrent_client(config)) as client:
        client.login()
        torrents = [t for t in client.torrents() if t.get('state') in _STOPPED | _ACTIVE
                    and (not single_series or _series_candidate(t, names))]
        for n, torrent in enumerate(torrents, 1):
            _check_cancel(cancel)
            progress(dict(current=n, total=len(torrents), detail='Torrent-Dateilisten und NFOs prüfen'))
            infohash = str(torrent.get('hash', '')).lower()
            if not re.fullmatch('[a-f0-9]{40}|[a-f0-9]{64}', infohash):
                continue
            title = 'Torrent'
            try:
                if not _tracker_matches(client, infohash, hosts):
                    continue
                items = client.files(infohash)
                if not any(map(_missing, items)):
                    continue
                _check_torrent(torrent, _STOPPED | _ACTIVE)
                anchors = _anchors(config, torrent, items, episodes, single_series=single_series)
                if not anchors:
                    if any(_scope_hint(PurePosixPath(item['name']), None)[2] for item in items if _missing(item)):
                        warnings.append(f"{_text(torrent.get('name'), 120)} · Keine passende Sonarr-Folge gefunden. "
                                        'MKV-Pfad, Größe und mögliche Teildateien prüfen.')
                    continue
                title = anchors[0][2]['title']
                plan = _plan_one(config, client, torrent, items, anchors, cancel, single_series=single_series)
                paths = {f['target'].casefold() for f in plan['files']}
                if targets.intersection(paths):
                    raise ClientError('Denselben NFO-Zielpfad beansprucht bereits ein anderer Torrent.')
                targets.update(paths)
                plans.append(plan)
            except (ClientError, _FileError, OSError) as exc:
                warnings.append(f'{title} · {_reason(exc)}')
    return plans, warnings


def _link(file):
    source, target = Path(file['source']), Path(file['target'])
    with _Directory(source.parent) as src, _Directory(target.parent) as dst:
        st = src.stat(source.name)
        if not st or _content_stamp(st) != file['stamp'] or dst.identity != file['parent']:
            raise ClientError('Begleitdatei oder Zielordner wurde seit der Prüfung verändert.')
        if dst.stat(target.name) or dst.stat(target.name + '.!qB'):
            raise ClientError('Der Zielpfad ist inzwischen belegt.')
        # link(2) is exclusive. No overwrite, rename, delete, or copy fallback.
        dst.link(src, source.name, target.name)
        linked = dst.stat(target.name)
        if not linked or _content_stamp(linked) != file['stamp'] or linked.st_nlink < 2:
            raise ClientError('Hardlink konnte nicht bestätigt werden. Zielordner prüfen.')
        dst.sync()


def _wait_stopped(client, plan):
    until = time.monotonic() + _ACTION_TIMEOUT
    while time.monotonic() < until:
        torrent = client.torrent_by_hash(plan['infohash'])
        _check_torrent(torrent, _ACTIVE | _STOPPED, plan)
        if torrent['state'] in _STOPPED:
            return torrent
        time.sleep(_POLL_SECONDS)
    raise ClientError('qBittorrent hat das Anhalten nicht bestätigt. Keine Datei angelegt.')


def _complete(client, plan, torrent):
    files = client.files(plan['infohash'])
    proof = _checked_state(torrent, files, plan['manifest'], [])
    return proof is not None and proof['complete']


def _resume_verified(config, client, plan, *, check_write=None, resolve_targets=None):
    # At preview and again while stopped each NFO had 0%. A fast recheck can
    # finish between polls. Require two fresh 100% readings of the full manifest.
    infohash = plan['infohash']
    deadline = time.monotonic() + _CHECK_TIMEOUT
    grace = time.monotonic() + _ACTION_TIMEOUT
    ready = 0
    pending = _CHECKING | {'moving'} if plan.get('download_path') else _CHECKING
    while time.monotonic() < deadline:
        torrent = client.torrent_by_hash(infohash)
        _check_torrent(torrent, pending | _STOPPED, plan)
        if torrent['state'] in pending:
            ready = 0
            grace = time.monotonic() + _ACTION_TIMEOUT
        elif torrent.get('progress') == 1 and _complete(client, plan, torrent):
            ready += 1
            if ready == 2:
                break
        else:
            ready = 0
            if time.monotonic() >= grace:
                break
        time.sleep(_QUI_CONFIRM_INTERVAL if ready and config.torrent_backend == 'qui' else _POLL_SECONDS)
    if ready < 2:
        raise ClientError('100 % nach der Datenprüfung nicht bestätigt. Der Torrent bleibt gestoppt.')
    root = Path(config.movie_root if plan['library'] == 'radarr' else config.series_root)
    targets = resolve_targets(torrent) if resolve_targets else [file['target'] for file in plan['files']]
    for file, path in zip(plan['files'], targets, strict=True):
        source = _inspect(file['source'], Path(config.data_root), (root,))
        target = _local(config, path)
        if source.identity != target.identity or _content_stamp(target.st) != file['stamp']:
            raise ClientError('Ein Hardlink hat sich während der Prüfung geändert. Kein Start.')
    if not plan['active']:
        return
    if check_write:
        check_write(plan)
    client.start_import(infohash)
    until = time.monotonic() + _ACTION_TIMEOUT
    while time.monotonic() < until:
        torrent = client.torrent_by_hash(infohash)
        _check_torrent(torrent, _STOPPED | _SEEDING | _ACTIVE, plan)
        if torrent['state'] in _ACTIVE or torrent.get('progress') != 1:
            client.stop_import(infohash)
            raise ClientError('Nach dem Start meldet qBittorrent einen Download. Stopp angefordert.')
        if torrent['state'] in _SEEDING:
            return
        time.sleep(_POLL_SECONDS)
    raise ClientError('Start angefordert, aber nicht bestätigt. Bitte in qBittorrent prüfen.')


def apply(config, hosts, plans, progress, cancel, check_write, *, series_id=None):
    result = dict(linked=0, rechecked=0, resumed=0, skipped=0, warnings=[])
    with closing(SonarrClient(config)) as sonarr, closing(create_torrent_client(config)) as client:
        client.login()
        for n, plan in enumerate(plans, 1):
            files, infohash = plan['files'], plan['infohash']
            title = files[0]['title']
            progress(dict(current=n, total=len(plans), detail=title))
            created, stop_requested = 0, False
            try:
                check_write(plan)
                if any(not os.access(Path(f['target']).parent, os.W_OK | os.X_OK) for f in files):
                    raise ClientError('Zielordner nicht beschreibbar. Schreibrechte und Dateneinbindung prüfen.')
                series_ids = {f['series_id'] for f in files}
                if series_id is not None and series_ids != {series_id}:
                    raise ClientError('Die Vorschau enthält Dateien einer anderen Serie. Bitte neu prüfen.')
                rows = [row for sid in sorted(series_ids) for row in _series_files(sonarr, sid)]
                episodes = _episodes(config, rows, cancel)
                torrent = client.torrent_by_hash(infohash)
                initial = _ACTIVE if plan['active'] else _STOPPED
                _check_torrent(torrent, initial, plan)
                if not _tracker_matches(client, infohash, hosts):
                    raise ClientError('Torrent oder Tracker hat sich geändert.')
                # Check before pausing and then again after the client has
                # stopped writing. Never interrupt a changed or unverified job.
                for active in ([True, False] if plan['active'] else [False]):
                    items = client.files(infohash)
                    anchors = _anchors(config, torrent, items, episodes, single_series=series_id is not None)
                    fresh = _plan_one(config, client, torrent, items, anchors, cancel, single_series=series_id is not None)
                    if dict(plan, active=active) != fresh:
                        raise ClientError('Die geprüfte Zuordnung hat sich geändert. Neue Vorschau erforderlich.')
                    current = client.torrent_by_hash(infohash)
                    _check_torrent(current, _ACTIVE if active else _STOPPED, plan)
                    if active:
                        stop_requested = True
                        client.stop_import(infohash)
                        torrent = _wait_stopped(client, plan)
                for file in files:
                    _link(file)
                    created += 1
                    result['linked'] += 1
                client.recheck(infohash)
                result['rechecked'] += 1
                if plan['active']:
                    progress(dict(detail=f'{title} · Warte auf 100 % in qBittorrent'))
                    _resume_verified(config, client, plan)
                    result['resumed'] += 1
            except (ClientError, _FileError, OSError) as exc:
                result['skipped'] += len(files) - created
                hint = ' Status in qBittorrent prüfen.' if stop_requested or created else ''
                result['warnings'].append(f'{title} · {_reason(exc)}{hint}')
    return result
