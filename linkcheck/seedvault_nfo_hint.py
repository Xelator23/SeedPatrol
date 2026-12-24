"""Read a bounded, local movie NFO for poster hints only. Never follow its links."""

import os
import re

from .repair_fs import RepairError, _Directory, _signature
from .scanner import _FileError, _descriptor_matches, _inspect


_LIMIT = 512 * 1024
_START = rb'(?<![a-z0-9._:/@-])(?:https?://)?(?:(?:www|m)\.)?'
_IMDB = re.compile(_START + rb'imdb\.com/title/(tt[0-9]{7,12})(?![a-z0-9_])', re.I)
_TMDB = re.compile(_START + rb'(?:themoviedb|tmdb)\.org/movie/([1-9][0-9]{0,9})(?![a-z0-9_])', re.I)


def _ids(data):
    # Match ASCII directly, including scene NFOs in legacy encodings.
    imdb = {m.lower() for m in _IMDB.findall(data)}
    tmdb = {int(m) for m in _TMDB.findall(data)}
    if len(imdb) > 1 or len(tmdb) > 1 or any(n > 2147483647 for n in tmdb):
        return None
    result = {}
    if imdb:
        result['imdbId'] = imdb.pop().decode('ascii')
    if tmdb:
        result['tmdbId'] = tmdb.pop()
    return result or None


def movie_hint(video, path, row):
    """Only read the single torrent-listed NFO beside a verified movie."""
    size = row.get('size')
    if (path.parent != video.path.parent or path.suffix.casefold() != '.nfo'
            or type(size) is not int or not 0 < size <= _LIMIT or row.get('priority') == 0
            or type(row.get('progress')) not in (int, float) or row['progress'] != 1):
        return None
    try:
        nfo = _inspect(path, video.data_root, video.allowed_roots)
        if nfo.identity == video.identity or nfo.st.st_size != size:
            return None
        with _Directory(path.parent) as folder:
            flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0)
            with os.fdopen(folder.open(path.name, flags), 'rb') as stream:
                before = os.fstat(stream.fileno())
                if not _descriptor_matches(nfo.st, before):
                    return None
                data = stream.read(size + 1)
                if len(data) != size or _signature(os.fstat(stream.fileno())) != _signature(before):
                    return None
            if _inspect(path, video.data_root, video.allowed_roots).signature != nfo.signature:
                return None
        return _ids(data)
    except (_FileError, RepairError, OSError, ValueError):
        # Optional hints must not affect the inventory or reveal file contents.
        return None
