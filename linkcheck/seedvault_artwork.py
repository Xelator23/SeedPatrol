"""SeedVault artwork from authenticated MediaCover or a metadata provider's image CDN."""

from contextlib import closing, suppress
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile
from threading import Lock
import time

import requests

from . import seedvault_arr as arr
from .clients import ClientError


_MAX_BYTES = 10 * 1024 * 1024
_CACHE_BYTES = 256 * 1024 * 1024
_TTL = 7 * 86400
_LOCKS = [Lock() for _ in range(32)]
_UNAVAILABLE = 'Kein Cover verfügbar.'
_CDN = re.compile(
    r'https://(?:image\.tmdb\.org/t/p/(?:original|w[0-9]{2,4})|'
    r'(?:(?:www|artworks)\.)?thetvdb\.com/banners)'
    r'((?:/[a-z0-9_-]+)+\.(?:jpe?g|png|webp))', re.I | re.ASCII)


def _cdn_url(value):
    match = _CDN.fullmatch(value) if isinstance(value, str) and len(value) <= 1024 else None
    if not match:
        return ''
    # Rebuild from fixed origins. Do not follow redirects, forward query strings or fetch originals.
    base = ('https://image.tmdb.org/t/p/w500' if value.lower().startswith('https://image.tmdb.org/')
            else 'https://artworks.thetvdb.com/banners')
    return base + match[1]


def poster_url(row):
    if not isinstance(row, dict):
        return ''
    url = _cdn_url(row.get('remotePoster'))
    images = row.get('images')
    if not url and isinstance(images, list):
        for image in images:
            if isinstance(image, dict) and str(image.get('coverType')).casefold() == 'poster':
                url = _cdn_url(image.get('remoteUrl')) or _cdn_url(image.get('url'))
                if url:
                    break
    if not url and arr.identifier(row.get('tmdbId')):
        # A TMDB poster path is a single filename. Never treat arbitrary local
        # paths, query strings or hosts as a relative reference to the CDN.
        for field in ('posterPath', 'poster_path'):
            path = row.get(field)
            if isinstance(path, str) and re.fullmatch(r'/[a-zA-Z0-9_-]{1,128}\.(?:jpe?g|png|webp)', path):
                return _cdn_url('https://image.tmdb.org/t/p/w500' + path)
    return url


def poster_revision(row):
    """Keep local MediaCover IDs distinct when the title or the poster changes."""
    images = row.get('images')
    posters = []
    if isinstance(images, list):
        for image in images:
            if isinstance(image, dict) and str(image.get('coverType')).casefold() == 'poster':
                posters.append((image.get('url'), image.get('remoteUrl')))
    identity = [row.get(k) for k in ('tmdbId', 'tvdbId', 'title', 'year', 'remotePoster', 'posterPath', 'poster_path')]
    # Keep only a digest in the inventory. No MediaCover URL is sent to the browser.
    return sha256(json.dumps([identity, posters], sort_keys=True).encode()).hexdigest()


def _mime(data):
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return 'image/webp'
    return ''


def _download(url, timeout):
    # Never use the Arr session, credentials, cookies, .netrc or an environment proxy for a CDN.
    deadline = time.monotonic() + timeout
    try:
        with closing(requests.Session()) as session:
            session.trust_env = False
            with closing(session.get(url, timeout=timeout, allow_redirects=False, stream=True,
                                     headers={'Accept-Encoding': 'identity'})) as response:
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                length = response.headers.get('Content-Length')
                if (response.status_code != 200 or mime not in ('image/jpeg', 'image/png', 'image/webp')
                        or response.headers.get('Content-Encoding', 'identity').lower() != 'identity'
                        or length is not None and (not re.fullmatch(r'[0-9]{1,10}', length)
                                                   or not 0 < int(length) <= _MAX_BYTES)):
                    raise ClientError(_UNAVAILABLE)
                data = bytearray()
                for block in response.iter_content(chunk_size=65536):
                    if len(data) + len(block) > _MAX_BYTES or time.monotonic() > deadline:
                        raise ClientError(_UNAVAILABLE)
                    data.extend(block)
                if length is not None and len(data) != int(length):
                    raise ClientError(_UNAVAILABLE)
                return bytes(data), mime
    except requests.RequestException:
        raise ClientError(_UNAVAILABLE) from None


def _read(path):
    info = path.lstat()
    if (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= _MAX_BYTES
            and time.time() - info.st_mtime < _TTL):
        data = path.read_bytes()
        mime = _mime(data)
        if mime:
            return data, mime


def _write(path, data):
    folder = path.parent
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or folder.is_junction():
        return
    tmp = NamedTemporaryFile(dir=folder, delete=False)
    try:
        with tmp:
            tmp.write(data)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    entries = []
    with os.scandir(folder) as files:
        for file in files:
            if re.fullmatch(r'[a-f0-9]{64}\.cover', file.name) and file.is_file(follow_symlinks=False):
                info = file.stat(follow_symlinks=False)
                entries.append((info.st_mtime, info.st_size, file.path))
    cutoff, total = time.time() - _TTL, 0
    for modified, size, name in sorted(entries, reverse=True):
        total += size
        if modified < cutoff or total > _CACHE_BYTES:
            Path(name).unlink(missing_ok=True)


def load_poster(config, library, arr_id, url, *, revision=''):
    """The caller authorizes the current inventory item. Cache failures are nonfatal."""
    if library not in ('radarr', 'sonarr'):
        raise ClientError(_UNAVAILABLE)
    if arr.identifier(arr_id):
        origin = getattr(config, library + '_url')
        identity = f'{library}:{origin}:{arr_id}'
        if revision:
            identity += ':' + revision
    elif arr_id is None or type(arr_id) is int and arr_id == 0:
        identity = _cdn_url(url)
        if not identity:
            raise ClientError(_UNAVAILABLE)
    else:
        raise ClientError(_UNAVAILABLE)
    key = sha256(identity.encode()).hexdigest()
    path = Path(config.config_dir) / 'seedvault-posters' / (key + '.cover')
    # Coalesce simultaneous requests for different episodes of the same series.
    with _LOCKS[int(key[:2], 16) % len(_LOCKS)]:
        with suppress(OSError):
            if not path.parent.is_symlink() and not path.parent.is_junction():
                cached = _read(path)
                if cached:
                    return cached
        if arr_id:
            with closing(arr.client_for(config, library)) as client:
                data, mime = client.poster(arr_id)
        else:
            data, mime = _download(identity, min(config.request_timeout, 10))
        if not mime or mime != _mime(data) or len(data) > _MAX_BYTES:
            raise ClientError(_UNAVAILABLE)
        with suppress(OSError):
            _write(path, data)
        return data, mime
