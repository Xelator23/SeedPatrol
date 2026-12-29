"""Read-only companion sources from completed torrents linked to selected videos."""

from bisect import bisect_right
from contextlib import closing
from heapq import nsmallest
from pathlib import Path, PurePosixPath
import re

from .clients import ClientError, create_torrent_client
from .repair_fs import _path
from .repair_plan import _Planner, _STABLE_STATES, _SUBTITLE, _VIDEO, _language_suffix, _sample
from .scanner import _Cancelled, _FileError, _check_cancel, _inspect
from .torrent_meta import MAX_FILES, _component


_MAX_LOOKUPS = 16
_SUBDIRS = {'subs', 'subtitles', 'sample', 'samples', 'proof', 'proofs', 'nfo', 'nfos'}
_OTHER = {'.sfv', '.srr', '.txt', '.jpg', '.jpeg', '.png', '.webp', '.md5', '.sha1', '.sha256'}
_UNSAFE = 'Die Begleitdatei gehört nicht eindeutig zu einem verknüpften, vollständigen Torrent.'


def _file(path, data, root):
    _Planner.directory(path.parent)
    file = _inspect(path, data, (root,))
    if getattr(file.st, 'st_file_attributes', 0) & 0x400:
        raise ClientError(_UNSAFE)
    return file


def _media(config, videos, *, identity=None):
    data = _path(config.data_root)
    torrents = _path(config.torrent_root, data)
    selected = {}
    for video in videos:
        if identity is not None and video.identity != identity:
            continue
        if video.st.st_nlink < 2 or video.path.suffix.casefold() not in _VIDEO:
            continue
        root = next((_path(value, data) for value in (getattr(config, 'movie_root', ''),
                                                      getattr(config, 'series_root', ''))
                     if value and Path(value) in video.path.parents), None)
        if (not root or root.is_relative_to(torrents) or torrents.is_relative_to(root)
                or video.identity in selected):
            raise ClientError(_UNSAFE)
        current = _file(video.path, data, root)
        if current.signature != video.signature or current.st.st_nlink < 2:
            raise ClientError(_UNSAFE)
        selected[current.identity] = current
    return selected


def _kind(path):
    extension = path.suffix.casefold()
    if extension in _VIDEO:
        return 'other' if _sample(path) else 'video'
    if extension in _SUBTITLE:
        return 'subtitle'
    if extension == '.nfo':
        return 'nfo'
    return 'other' if extension in _OTHER else None


def _companion(source, anchor):
    """Stay in the same release or episode directory, never a sibling release."""
    if not source.is_relative_to(anchor.parent):
        return None
    relative = source.relative_to(anchor.parent)
    if len(relative.parts) == 1 or len(relative.parts) == 2 and relative.parent.name.casefold() in _SUBDIRS:
        return _kind(relative)
    if (len(relative.parts) == 3 and relative.parts[0].casefold() in {'subs', 'subtitles'}
            and _language_suffix(relative.parts[1]) and relative.suffix.casefold() in _SUBTITLE):
        return 'subtitle'
    return None


def _checked(config, item, videos):
    data = _path(config.data_root)
    root = _path(config.torrent_root, data)
    source = _path(item.get('source'), root)
    anchor = _path(item.get('torrent_anchor'), root)
    target = PurePosixPath(item.get('relative_path', ''))
    kind = _companion(source, anchor)
    if (kind not in {'nfo', 'subtitle', 'other'} or item.get('kind') != kind
            or _kind(target) != kind or source.suffix.casefold() != target.suffix.casefold()
            or anchor.parent == root or _kind(Path(anchor.name)) != 'video'):
        raise ClientError(_UNSAFE)
    linked = _file(anchor, data, root)
    selected = _media(config, videos, identity=linked.identity)
    video = selected.get(linked.identity)
    if not video or linked.st.st_nlink < 2 or linked.signature != video.signature:
        raise ClientError(_UNSAFE)
    file = _file(source, data, root)
    if (any(file.identity == video.identity for video in videos) or file.st.st_size != item.get('length')
            or 'source_signature' in item and file.signature != item['source_signature']
            or 'identity' in item and file.identity != tuple(item['identity'])):
        raise ClientError(_UNSAFE)
    return file


def checked_source(config, item, videos):
    """Re-establish the local hardlink proof before reading a planned source."""
    try:
        return _checked(config, item, videos)
    except (_FileError, OSError, TypeError, ValueError):
        raise ClientError(_UNSAFE) from None


def _complete(row):
    return isinstance(row, dict) and type(row.get('progress')) in (int, float) and row['progress'] == 1


def _shortlist(torrents, selected, root, cancel):
    """Prioritize title overlap and a small size gap, never use these as proof."""
    sizes = [video.st.st_size for video in selected.values()]
    terms = set(re.findall(r'[^\W_]{3,}', ' '.join(v.path.stem for v in selected.values()).casefold()))
    sizes = sorted(set(sizes + [sum(sizes)]))
    for torrent in torrents:
        if cancel is not None:
            _check_cancel(cancel)
        if (not _complete(torrent) or torrent.get('state') not in _STABLE_STATES
                or type(torrent.get('amount_left', 0)) is not int or torrent.get('amount_left', 0) != 0
                or not isinstance(torrent.get('hash'), str)
                or not re.fullmatch(r'[a-fA-F0-9]{40}(?:[a-fA-F0-9]{24})?', torrent['hash'])):
            continue
        try:
            save = _path(torrent.get('save_path'))
        except ClientError:
            continue
        size = torrent.get('total_size', torrent.get('size'))
        if not save.is_relative_to(root) or type(size) is not int or size <= sizes[0]:
            continue
        gap = size - sizes[bisect_right(sizes, size) - 1]
        if size > sizes[-1] + max(128 * 1024**2, sizes[-1] // 5):
            continue
        words = re.findall(r'[^\W_]{3,}', str(torrent.get('name', '')).casefold())
        yield (-len(terms.intersection(words)), gap), torrent, save


def _release(config, selected, torrent, save, rows, cancel):
    """Use only the declared paths. Every non-sample video must be in scope."""
    if not isinstance(rows, list) or not 2 <= len(rows) <= MAX_FILES:
        return []
    data, root = Path(config.data_root), Path(config.torrent_root)
    release = None
    declared, seen = [], set()
    sizes = {file.st.st_size for file in selected.values()}
    total = 0
    for row in rows:
        if cancel is not None:
            _check_cancel(cancel)
        if (not _complete(row) or type(row.get('size')) is not int or row['size'] < 0
                or type(row.get('priority', 1)) is not int or row.get('priority', 1) <= 0
                or not isinstance(row.get('name'), str) or len(row['name']) > 4096):
            return []
        parts = [_component(part.encode()) for part in row['name'].split('/')]
        if not 2 <= len(parts) <= 8:
            return []
        release = release or save / parts[0]
        if release != save / parts[0] or row['name'].casefold() in seen:
            return []
        seen.add(row['name'].casefold())
        path = save.joinpath(*parts)
        main = _kind(path.relative_to(release)) == 'video'
        if main and row['size'] not in sizes:
            return []
        declared.append((main, path, row['size']))
        total += row['size']
    if (total != torrent.get('total_size', torrent.get('size'))
            or torrent.get('content_path') and _path(torrent['content_path']) != release
            or not any(main for main, _, _ in declared)):
        return []
    # Check matching videos first. A similarly named torrent usually requires
    # no disk access at all and a same-size copy only a check of the video.
    videos, extras = [], []
    for main, path, size in sorted(declared, key=lambda row: not row[0]):
        if cancel is not None:
            _check_cancel(cancel)
        file = _file(path, data, root)
        if file.st.st_size != size:
            return []
        if main:
            media = selected.get(file.identity)
            if not media or file.signature != media.signature or file.st.st_nlink < 2:
                return []
            videos.append(file)
        elif file.identity not in selected:
            extras.append(file)
    if len({video.identity for video in videos}) != len(videos):
        return []
    result = []
    for extra in extras:
        anchors = [v.path for v in videos if _companion(extra.path, v.path) in {'nfo', 'subtitle', 'other'}]
        if len(anchors) > 1:
            anchors = [p for p in anchors if extra.path.name.casefold().startswith(p.stem.casefold() + '.')]
        if len(anchors) == 1:
            result.append((extra, str(anchors[0])))
    return result


def _lookup(config, selected, client, cancel):
    candidates = _shortlist(client.torrents(), selected, Path(config.torrent_root), cancel)
    result = []
    for _, torrent, save in nsmallest(_MAX_LOOKUPS, candidates, key=lambda row: row[0]):
        if cancel is not None:
            _check_cancel(cancel)
        try:
            rows = client.files(torrent['hash'])
            result.extend(_release(config, selected, torrent, save, rows, cancel))
        except (_FileError, ClientError, OSError, ValueError):
            continue
    return result


def lookup(config, videos, cancel):
    """Best-effort fallback; unavailable inventory cannot authorize an import."""
    backend = getattr(config, 'torrent_backend', 'qbit')
    if not (backend == 'qbit' and getattr(config, 'qbit_url', '')
            or backend == 'qui' and all(getattr(config, field, None) for field in
                                       ('qui_url', 'qui_api_key', 'qui_instance_id'))):
        return []
    if cancel is not None:
        _check_cancel(cancel)
    try:
        selected = _media(config, videos)
        if not selected:
            return []
        with closing(create_torrent_client(config)) as client:
            client.login()
            return _lookup(config, selected, client, cancel)
    except _Cancelled:
        raise
    except Exception:
        # Optional upstream data must never derail verification of local files.
        return []


def validate_rows(config, rows, library, save, *, client=None, cancel=None):
    """Validate plan/receipt paths. At write time also reconfirm live membership."""
    external = [row for row in rows if 'torrent_anchor' in row]
    if not external:
        return
    try:
        videos = []
        for row in rows:
            relative = Path(row['target']).relative_to(save)
            if _kind(relative) != 'video':
                continue
            if 'torrent_anchor' in row or row.get('kind', 'video') != 'video':
                raise ClientError(_UNSAFE)
            video = _file(_path(row['source'], library), Path(config.data_root), library)
            if 'identity' in row and video.identity != tuple(row['identity']):
                raise ClientError(_UNSAFE)
            videos.append(video)
        required = set()
        for row in external:
            relative = Path(row['target']).relative_to(save).as_posix()
            file = _checked(config, dict(row, relative_path=relative), videos)
            required.add((file.path, row['torrent_anchor'], file.signature))
        if client is not None:
            live = _lookup(config, _media(config, videos), client, cancel)
            if not required.issubset((file.path, anchor, file.signature) for file, anchor in live):
                raise ClientError(_UNSAFE)
    except (_FileError, OSError, TypeError, ValueError):
        raise ClientError(_UNSAFE) from None
