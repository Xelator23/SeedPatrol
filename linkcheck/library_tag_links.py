"""Read-only evidence for qBittorrent tag rules on one active Arr instance."""

from collections import Counter, defaultdict
from pathlib import Path

from .clients import ClientError
from .release_sources import _HASH, _complete, _stable
from .repair_plan import _Planner, _SUBTITLE, _VIDEO, _sample
from .scanner import _FileError, _torrent_path
from .torrent_tags import parse


_SIDECARS = _SUBTITLE | {'.nfo', '.sfv', '.md5', '.txt', '.jpg', '.jpeg', '.png', '.webp'}
_INVALID = 'Torrent oder vollständige Hardlink-Zuordnung nicht mehr bestätigt. Erneut abgleichen.'


def _candidates(snapshot):
    """Names only shortlist torrents. Never authorize tags using a display name."""
    inventory = {host: set(hashes) for host, hashes in snapshot.get('tracker_torrents', {}).items()}
    names = defaultdict(list)
    for row in snapshot.get('movies', []):
        if not isinstance(row.get('path'), str) or type(row.get('size')) is not int:
            continue
        for host, status in row.get('statuses', {}).items():
            if status.get('status') == 'linked':
                for name in status.get('torrent_names', []):
                    if isinstance(name, str) and name:
                        names[name].append((row, inventory.get(host)))
    return names


def _required(pairs):
    """A completed repair or replacement supplies exact pairs independently of the scan."""
    expected = defaultdict(dict)
    for pair in pairs:
        infohash = pair['hash'].lower()
        source, target = Path(pair['source']), Path(pair['target'])
        if not _HASH.fullmatch(infohash) or expected[infohash].setdefault(source, target) != target:
            raise ClientError(_INVALID)
    return expected


def _videos(torrent, files):
    # A tag applies to the whole torrent. Reject disc, software and music payloads
    # even if a single included video happens to be linked into the library.
    seen, videos, total = set(), {}, 0
    for item in files:
        name, size, priority = item.get('name'), item.get('size'), item.get('priority', 1)
        if (not isinstance(name, str) or not name.strip() or type(size) is not int or size < 0
                or not _complete(item) or type(priority) is not int or priority <= 0):
            raise ClientError(_INVALID)
        path = _torrent_path(torrent['save_path'], name)
        relative = path.relative_to(torrent['save_path'])
        if path in seen or any(p.lower() in {'bdmv', 'video_ts'} for p in relative.parts):
            raise ClientError(_INVALID)
        seen.add(path)
        total += size
        if path.suffix.lower() in _SIDECARS:
            continue
        if path.suffix.lower() not in _VIDEO or not size:
            raise ClientError(_INVALID)
        if not _sample(relative):
            videos[path] = size
    if not videos or torrent.get('total_size', total) != total:
        raise ClientError(_INVALID)
    return videos


def _proof(planner, qbit, torrent, infohash, candidates, required):
    if (not torrent or not _stable(torrent) or torrent['hash'].lower() != infohash
            or not isinstance(torrent.get('category'), str)
            or not Path(torrent['save_path']).is_relative_to(planner.torrents)):
        raise ClientError(_INVALID)
    parse(torrent, required=True)
    matches = [row for row, known in candidates if known is None or infohash in known]
    if not required and not matches:
        raise ClientError(_INVALID)
    videos = _videos(torrent, qbit.files(infohash))
    if not required.keys() <= videos.keys():
        raise ClientError(_INVALID)

    targets = {target: videos[source] for source, target in required.items()}
    if len(required) < len(videos):
        owners = {}
        for row in matches:
            path = Path(row['path'])
            # One record can have many tracker hits. Two records claiming a
            # single path leave the title assignment ambiguous.
            if owners.setdefault(path, row) is not row:
                raise ClientError(_INVALID)
            targets.setdefault(path, row['size'])
    by_identity = {}
    for path, size in targets.items():
        if not path.is_relative_to(planner.movies) or '..' in path.parts or path.suffix.lower() not in _VIDEO:
            raise ClientError(_INVALID)
        target = planner.inspect(path)
        if target.identity in by_identity or target.st.st_size != size or target.st.st_nlink < 2:
            raise ClientError(_INVALID)
        by_identity[target.identity] = target

    links = []
    for path, size in videos.items():
        source = planner.inspect(path, source=True)
        target = by_identity.pop(source.identity, None)
        if (not target or source.path == target.path or source.st.st_nlink < 2 or source.st.st_size != size
                or source.signature != target.signature or required.get(path, target.path) != target.path):
            raise ClientError(_INVALID)
        links.append((str(path), str(target.path), source.signature))
    return torrent['category'], torrent['save_path'], tuple(sorted(links))


def collect(config, qbit, library, snapshot, *, pairs=None, progress=None):
    """Return unique, verified torrents and how many candidates were skipped.

    A batch uses one inventory, then reads files only for linked names. After a
    repair or replacement, read only hashes explicitly confirmed by that job.
    """
    snapshot = snapshot or {}
    if library not in ('radarr', 'sonarr') or snapshot.get('library', library) != library:
        raise ClientError('Ungültige Bibliothek für den Tag-Abgleich.')
    planner = _Planner(config, None, None, None, library)
    names = _candidates(snapshot)
    required = _required(pairs or [])
    if pairs is None:
        if not names:
            return [], 0
        inventory = qbit.torrents()
        counts = Counter(str(t.get('hash')).lower() for t in inventory)
        candidates = {str(t.get('hash')).lower(): t for t in inventory
                      if isinstance(t.get('name'), str) and t['name'] in names}
    else:
        candidates = dict.fromkeys(required)
    rows = []
    for number, (infohash, torrent) in enumerate(candidates.items(), 1):
        if progress is not None:
            progress(dict(current=number, total=len(candidates), detail='Verlinkungen werden geprüft …'))
        try:
            if pairs is not None:
                torrent = qbit.torrent_by_hash(infohash)
            elif counts[infohash] != 1:
                continue
            if not torrent or not isinstance(torrent.get('name'), str):
                continue
            proof = _proof(planner, qbit, torrent, infohash, names.get(torrent['name'], []),
                           required.get(infohash, {}))
            rows.append(dict(hash=infohash, name=torrent['name'], tags=torrent['tags'], evidence=proof))
        except (ClientError, _FileError, OSError, ValueError):
            continue
    return rows, len(candidates) - len(rows)


def verify(config, qbit, library, row):
    """Repeat the physical proof immediately before writing. Tag deltas are checked by the caller."""
    if library not in ('radarr', 'sonarr'):
        raise ClientError(_INVALID)
    infohash = row['hash']
    torrent = qbit.torrent_by_hash(infohash)
    if not torrent or torrent.get('name') != row['name']:
        raise ClientError(_INVALID)
    required = {Path(source): Path(target) for source, target, _ in row['evidence'][2]}
    planner = _Planner(config, None, None, None, library)
    try:
        if _proof(planner, qbit, torrent, infohash, [], required) != row['evidence']:
            raise ClientError(_INVALID)
    except (_FileError, OSError, ValueError):
        raise ClientError(_INVALID) from None
    return torrent
