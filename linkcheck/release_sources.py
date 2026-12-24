"""Shortlist existing downloads. Only the library can confirm their media IDs."""

from pathlib import Path, PurePosixPath
import re
import unicodedata

from .clients import ClientError
from .repair_plan import _STABLE_STATES, _VIDEO, _sample
from .scanner import _FileError, _check_cancel, _domain, _torrent_path
from .seedvault_arr import catalog_titles
from .seedvault_scan_names import _DBID


_HASH = re.compile(r'[a-f0-9]{40}(?:[a-f0-9]{24})?', re.I)
_IMDB = re.compile(r'(?<![a-z0-9])tt\d{7,10}(?![a-z0-9])', re.I)


def _words(text):
    text = unicodedata.normalize('NFKD', text.casefold())
    return ' '.join(re.findall(r'[^\W_]+', ''.join(c for c in text if not unicodedata.combining(c))))


def _owner_filter(library, owner):
    """Build a cheap title/ID filter once, without imposing episode numbering."""
    kind = 'tvdb' if library == 'sonarr' else 'tmdb'
    external = owner.get(kind + 'Id')
    imdb = str(owner.get('imdbId') or '').lower()
    year = str(owner.get('year') or '')
    names = set()
    for title in catalog_titles(owner):
        if isinstance(title, str) and (name := _words(title)):
            if year and name.endswith(' ' + year):
                name = name[:-(len(year) + 1)]
            names.update((name, name.replace(' ', '')))

    def matches(torrent):
        labels = [torrent['name']]
        content = torrent.get('content_path')
        if isinstance(content, str) and content:
            path = Path(content)
            parent = Path(torrent['save_path'])
            labels.extend(path.relative_to(parent).parts if path.is_relative_to(parent) else [path.name])
        ids = {value for label in labels for key, value in _DBID.findall(label) if key.lower() == kind}
        imdb_ids = {value.lower() for label in labels for value in _IMDB.findall(label)}
        if (external and ids and ids != {str(external)}) or (imdb and imdb_ids and imdb_ids != {imdb}):
            return False
        if (external and ids) or (imdb and imdb_ids):
            return True
        for label in labels:
            words = ' ' + _words(label) + ' '
            for name in names:
                before, found, after = words.partition(' ' + name + ' ')
                if not found or (len(name) <= 3 and before):
                    continue
                # Series packs can carry the season year instead of the premiere year.
                if (library == 'radarr' and year and re.match(r'(?:19|20)\d\d ', after)
                        and not after.startswith(year + ' ')):
                    continue
                return True
        return False

    return matches


def _complete(row):
    return type(row.get('progress')) in (int, float) and row['progress'] == 1


def library_sources(qbit, root: Path, *, inventory=None, cancel=None) -> set[Path]:
    """Protect exact library paths used by any torrent, including ignored trackers.

    Compare directory entries, not inodes. Removing a separate hardlink does
    not remove the seeding path. Only read file lists for overlapping locations.
    """
    error = 'Direkte Nutzung des Bibliothekspfads durch qBittorrent konnte nicht ausgeschlossen werden.'

    def absolute(value):
        if not isinstance(value, str) or '\0' in value:
            raise ClientError(error)
        path = Path(value)
        if not path.is_absolute() or '..' in path.parts:
            raise ClientError(error)
        return path

    def overlaps(path):
        return path.is_relative_to(root) or root.is_relative_to(path)

    root = absolute(str(root))
    protected = set()
    for torrent in inventory if inventory is not None else qbit.torrents():
        if cancel is not None:
            _check_cancel(cancel)
        save = absolute(torrent.get('save_path'))
        content = absolute(torrent['content_path']) if torrent.get('content_path') else None
        bases = {save}
        if torrent.get('download_path') and not _complete(torrent):
            bases.add(absolute(torrent['download_path']))
        bases = {base for base in bases if overlaps(base)}
        if content and overlaps(content) and not any(content.is_relative_to(base) for base in bases):
            raise ClientError(error)
        if not bases:
            continue
        # A common save directory may contain many unrelated series. A narrower
        # content path can rule those out when there is no second active location.
        if bases == {save} and content and content.is_relative_to(save) and not overlaps(content):
            continue
        infohash = torrent.get('hash')
        if not isinstance(infohash, str) or not _HASH.fullmatch(infohash):
            raise ClientError(error)
        rows = qbit.files(infohash.lower())
        if not rows:
            raise ClientError(error)
        paths = set()
        for row in rows:
            name = row.get('name')
            if not isinstance(name, str) or not name.strip():
                raise ClientError(error)
            try:
                paths.update(_torrent_path(base, name) for base in bases)
            except _FileError:
                raise ClientError(error) from None
        if content and overlaps(content) and not any(path.is_relative_to(content) for path in paths):
            raise ClientError(error)
        protected.update(path for path in paths if path.is_relative_to(root) and path.suffix.lower() in _VIDEO)
    return protected


def _stable(torrent):
    folder = torrent.get('save_path')
    return (isinstance(torrent.get('hash'), str) and _HASH.fullmatch(torrent['hash'])
            and isinstance(torrent.get('name'), str) and torrent['name'].strip()
            and isinstance(folder, str) and '\0' not in folder and Path(folder).is_absolute()
            and '..' not in Path(folder).parts and isinstance(torrent.get('state'), str)
            and torrent['state'] in _STABLE_STATES
            and _complete(torrent) and torrent.get('amount_left', 0) == 0)


def _videos(qbit, trackers, torrent, cancel=None):
    infohash = torrent['hash'].lower()
    hosts = {host for row in qbit.trackers(infohash) if (host := _domain(row.get('url')))}
    tracker = next((group for group in trackers if not group.get('ignored')
                    and hosts.intersection(group.get('hosts', [group['id']]))), None)
    if not tracker:
        return []
    if cancel is not None:
        _check_cancel(cancel)
    folder = torrent['save_path']
    videos = {}
    for row in qbit.files(infohash):
        if cancel is not None:
            _check_cancel(cancel)
        name, size = row.get('name'), row.get('size')
        if not isinstance(name, str):
            continue
        relative = PurePosixPath(name.replace('\\', '/'))
        if (relative.suffix.lower() not in _VIDEO or _sample(relative)
                or any(p.lower() in {'bdmv', 'video_ts'} for p in relative.parts)):
            continue
        try:
            path = _torrent_path(folder, name)
        except _FileError:
            continue
        # A duplicate path has no unique file record, even if only one is complete.
        priority = row.get('priority', 1)
        if (path in videos or type(size) is not int or size <= 0 or not _complete(row)
                or type(priority) is not int or priority <= 0):
            videos[path] = None
            continue
        videos[path] = dict(path=str(path), hash=infohash, torrent=torrent['name'],
                            tracker=tracker.get('name') or tracker['id'], relative=str(relative),
                            save_path=folder, size=size)
    return [video for video in videos.values() if video]


def discover(qbit, trackers, library, owner, cancel, progress, *, inventory=None):
    """Read details only for plausible releases, once per torrent and series."""
    if library not in ('radarr', 'sonarr') or not isinstance(owner, dict) or 'title' not in owner:
        raise ClientError('Ungültige Bibliothek oder fehlende Titelangaben.')
    _check_cancel(cancel)
    if not any(not group.get('ignored') for group in trackers):
        return []
    matches = _owner_filter(library, owner)
    candidates = []
    for torrent in inventory if inventory is not None else qbit.torrents():
        _check_cancel(cancel)
        if _stable(torrent) and matches(torrent):
            candidates.append(torrent)
    videos = []
    for index, torrent in enumerate(candidates, 1):
        _check_cancel(cancel)
        progress(dict(phase='release_sources', current=index, total=len(candidates),
                      detail='Torrent-Dateien prüfen – ' + torrent['name']))
        videos.extend(_videos(qbit, trackers, torrent, cancel))
    return videos


def revalidate(qbit, trackers, sources):
    """Require the same selected videos on a fresh, single-torrent lookup."""
    error = 'Torrent, Tracker oder ausgewählte Dateien haben sich geändert. Bitte erneut suchen.'
    if not sources or not all(isinstance(item, dict) for item in sources):
        raise ClientError(error)
    infohash = sources[0].get('hash')
    if (not isinstance(infohash, str) or not _HASH.fullmatch(infohash) or infohash != infohash.lower()
            or any(item.get('hash') != infohash for item in sources)):
        raise ClientError(error)
    torrent = qbit.torrent_by_hash(infohash)
    if not torrent or not _stable(torrent) or torrent['hash'].lower() != infohash:
        raise ClientError(error)
    current = {video['path']: video for video in _videos(qbit, trackers, torrent)}
    for source in sources:
        path = source.get('path')
        live = current.pop(path, None) if isinstance(path, str) else None
        if not live or any(source.get(key) != value for key, value in live.items()):
            raise ClientError(error)
