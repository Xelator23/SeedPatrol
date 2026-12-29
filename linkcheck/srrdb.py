"""On-demand NFO lookup and bounded downloads for one exact scene release."""

from contextlib import closing
import json
import re
import time
from urllib.parse import quote
import zlib

import requests

from .clients import ClientError


_API = 'https://api.srrdb.com/v1/'
_DOWNLOAD = 'https://www.srrdb.com/download/file/'
MAX_NFO_BYTES = 1024 * 1024
_INVALID = 'Bitte den vollständigen Originalnamen mit Release-Gruppe ins Suchfeld einfügen.'
_MALFORMED = 'Die NFO-Angaben von srrDB sind unvollständig oder widersprüchlich.'
_UNAVAILABLE = 'srrDB ist vorübergehend nicht erreichbar. Bitte später erneut prüfen.'
_MEDIA = re.compile(r'[._-](?:19[0-9]{2}|20[0-9]{2}|s[0-9]{1,4}(?:e[0-9]+)*|'
                    r'[0-9]{3,4}[ip]|[xh]26[45]|xvid|bluray|dvdrip|webrip)(?:[._-]|$)', re.I)
_PRIVATE = re.compile(r'(?:^|[._-])(?:api[._-]?key|passkey|password|passwort|token|authorization|'
                      r'bearer|magnet|https?|www|[a-f0-9]{32,})(?:[._-]|$)', re.I)


def release_title(title):
    """Translate display spaces to scene dots without guessing a title or a group."""
    if not isinstance(title, str) or not 1 <= len(title) <= 255:
        raise ClientError(_INVALID)
    name = re.sub(' +', '.', title.strip(' '))
    if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*[A-Za-z0-9]-[A-Za-z0-9_]{1,32}', name)
            or '..' in name or _PRIVATE.search(name) or not _MEDIA.search(name.rsplit('-', 1)[0])):
        raise ClientError(_INVALID)
    return name


def corrected_release(original, value):
    """Keep an explicit one-off correction scoped to the known release group."""
    name = release_title(value)
    group = re.search(r'-([A-Za-z0-9_]{1,32})$', original or '')
    if group and group[1].lower() != name.rsplit('-', 1)[1].lower():
        raise ClientError('Die Release-Gruppe im Suchfeld weicht vom gewählten Treffer ab.')
    return name


def _fetch(url, limit, accept):
    # Isolate requests from Arr/Qui credentials, .netrc, proxy settings and each other's cookies.
    deadline = time.monotonic() + 10
    try:
        with closing(requests.Session()) as session:
            session.trust_env = False
            with closing(session.get(url, timeout=(3, 5), allow_redirects=False, stream=True,
                                     headers={'Accept': accept, 'Accept-Encoding': 'identity'})) as response:
                if response.status_code != 200:
                    raise ClientError(_UNAVAILABLE)
                length = response.headers.get('Content-Length')
                if (response.headers.get('Content-Encoding', 'identity').lower() != 'identity'
                        or length is not None and (not re.fullmatch(r'[0-9]{1,10}', length)
                                                   or not 0 < int(length) <= limit)):
                    raise ClientError(_MALFORMED)
                body = bytearray()
                for block in response.iter_content(chunk_size=16384):
                    if time.monotonic() > deadline:
                        raise ClientError(_UNAVAILABLE)
                    if len(body) + len(block) > limit:
                        raise ClientError(_MALFORMED)
                    body.extend(block)
                if length is not None and len(body) != int(length):
                    raise ClientError(_MALFORMED)
                return bytes(body)
    except requests.RequestException:
        raise ClientError(_UNAVAILABLE) from None


def _read(endpoint, release, limit):
    url = _API + endpoint + '/' + quote(release, safe='')
    try:
        data = json.loads(_fetch(url, limit, 'application/json').decode('utf-8'))
    except (ValueError, RecursionError):
        raise ClientError(_MALFORMED) from None
    if not isinstance(data, dict):
        raise ClientError(_MALFORMED)
    return data


def _exact(value, expected):
    return isinstance(value, str) and value.isascii() and value.lower() == expected.lower()


def valid_filename(name):
    return (isinstance(name, str) and len(name) <= 255 and '..' not in name
            and not re.fullmatch(r'con|prn|aux|nul|com[1-9]|lpt[1-9]', name.partition('.')[0].rstrip(' '), re.I)
            and re.fullmatch(r'[a-z0-9_-][a-z0-9._ -]*\.nfo', name, re.I | re.ASCII) is not None)


def lookup_nfos(title):
    """Return only exact, independently listed NFOs. Size/CRC are catalogue data, not piece evidence."""
    requested = release_title(title)
    listing = _read('nfo', requested, 64 * 1024)
    release, names, links = listing.get('release'), listing.get('nfo'), listing.get('nfolink')
    if 'release' in listing and names == links == [] and (release is None or _exact(release, requested)):
        return {'release': requested, 'files': []}
    if (not _exact(release, requested) or not isinstance(names, list) or not 1 <= len(names) <= 16
            or not isinstance(links, list) or len(links) != len(names)):
        raise ClientError(_MALFORMED)
    files = {}
    for name in names:
        if not valid_filename(name) or name.lower() in files:
            raise ClientError(_MALFORMED)
        url = _DOWNLOAD + quote(release, safe='') + '/' + quote(name, safe='')
        if url not in links:
            raise ClientError(_MALFORMED)
        files[name.lower()] = {'name': name, 'url': url}

    details = _read('details', release, 2 * 1024 * 1024)
    if not _exact(details.get('name'), release) or not isinstance(details.get('files'), list):
        raise ClientError(_MALFORMED)
    for row in details['files']:
        if not isinstance(row, dict) or not isinstance(row.get('name'), str):
            raise ClientError(_MALFORMED)
        item = files.get(row['name'].lower())
        if item is None:
            continue
        size, crc = row.get('size'), row.get('crc')
        if ('size' in item or not row['name'].isascii() or type(size) is not int or not 0 < size < 2**53
                or not isinstance(crc, str) or not re.fullmatch(r'[a-fA-F0-9]{8}', crc)):
            raise ClientError(_MALFORMED)
        item.update(size=size, crc=crc.upper())
    if any('size' not in item for item in files.values()):
        raise ClientError(_MALFORMED)
    return {'release': release, 'files': list(files.values())}


def valid_download(filename, size, crc):
    return (valid_filename(filename) and type(size) is int and 0 < size <= MAX_NFO_BYTES
            and isinstance(crc, str) and re.fullmatch(r'[a-fA-F0-9]{8}', crc) is not None)


def download_nfo(title, filename, expected_size, expected_crc):
    """Fetch the selected entry only if a fresh lookup still confirms its metadata."""
    if not valid_download(filename, expected_size, expected_crc):
        raise ClientError('Ungültige NFO-Auswahl. Die Datei darf höchstens 1 MiB groß sein.')
    listing = lookup_nfos(title)
    entry = next((item for item in listing['files'] if item['name'] == filename), None)
    if not entry or entry['size'] != expected_size or entry['crc'] != expected_crc.upper():
        raise ClientError('Der NFO-Eintrag hat sich geändert. Bitte erneut auf srrDB suchen.')
    # lookup_nfos builds this URL from the fixed HTTPS origin and validated path components.
    body = _fetch(entry['url'], expected_size, '*/*')
    if len(body) != expected_size or zlib.crc32(body) != int(entry['crc'], 16):
        raise ClientError('Größe oder CRC32 der geladenen NFO weicht vom srrDB-Eintrag ab.')
    return body
