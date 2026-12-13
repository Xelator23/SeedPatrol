"""Bounded v1 metainfo parsing without rewriting the info dictionary.

BEP 3 pieces cover the concatenated files in their original list order. BEP 47
padding/symlinks and BEP 52 hybrid/v2 torrents are deliberately unsupported.
"""

import hashlib
from pathlib import PurePosixPath
import re

from .clients import ClientError
from .scanner import _domain


MAX_TORRENT_BYTES = 16 * 1024 * 1024
MAX_FILES = 256
MAX_DEPTH = 32
MAX_PIECE_LENGTH = 64 * 1024 * 1024
_MAX_INTEGER = (1 << 63) - 1


class _Decoder:
    def __init__(self, data):
        self.data, self.pos, self.nodes = data, 0, 0
        self.info_span = None

    def read(self, depth=0):
        self.nodes += 1
        if depth > MAX_DEPTH or self.nodes > 100000 or self.pos >= len(self.data):
            raise ClientError('Torrent-Bencode ist zu tief, zu komplex oder unvollständig.')
        token = self.data[self.pos:self.pos + 1]
        if token == b'i':
            end = self.data.find(b'e', self.pos + 1)
            value = self.data[self.pos + 1:end] if end >= 0 else b''
            if len(value) > 20 or not re.fullmatch(rb'(?:0|[1-9][0-9]*|-[1-9][0-9]*)', value):
                raise ClientError('Ungültige Ganzzahl im Torrent-Bencode.')
            number = int(value)
            if abs(number) > _MAX_INTEGER:
                raise ClientError('Eine Zahl im Torrent überschreitet die unterstützte Größe.')
            self.pos = end + 1
            return number
        if token in (b'l', b'd'):
            self.pos += 1
            result = [] if token == b'l' else {}
            previous = None
            while self.pos < len(self.data) and self.data[self.pos:self.pos + 1] != b'e':
                if token == b'l':
                    result.append(self.read(depth + 1))
                else:
                    key = self.read(depth + 1)
                    if not isinstance(key, bytes) or (previous is not None and key <= previous):
                        raise ClientError('Torrent-Schlüssel müssen eindeutig und sortiert sein.')
                    previous = key
                    start = self.pos
                    result[key] = self.read(depth + 1)
                    if depth == 0 and key == b'info':
                        self.info_span = start, self.pos
            if self.pos >= len(self.data):
                raise ClientError('Torrent-Bencode ist unvollständig.')
            self.pos += 1
            return result
        colon = self.data.find(b':', self.pos, min(len(self.data), self.pos + 12))
        length = self.data[self.pos:colon] if colon >= 0 else b''
        if not re.fullmatch(rb'(?:0|[1-9][0-9]*)', length):
            raise ClientError('Ungültige Zeichenfolge im Torrent-Bencode.')
        end = colon + 1 + int(length)
        if end > len(self.data):
            raise ClientError('Torrent-Bencode ist unvollständig.')
        self.pos = end
        return self.data[colon + 1:end]


def _component(raw):
    if not isinstance(raw, bytes):
        raise ClientError('Torrent-Dateinamen müssen UTF-8-Zeichenfolgen sein.')
    try:
        value = raw.decode('utf-8')
    except UnicodeError:
        raise ClientError('Nicht eindeutig als UTF-8 lesbare Torrent-Dateinamen werden nicht importiert.') from None
    if (not value or len(raw) > 255 or value in {'.', '..'} or value[-1] in ' .'
            or any(ord(char) < 32 or ord(char) == 127 or char in '/\\:<>"|?*' for char in value)
            or re.fullmatch(r'(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?', value, re.I)):
        raise ClientError('Unsicherer Dateiname oder Pfad im Torrent.')
    return value


def _attributes(item, parts):
    attrs = item.get(b'attr', b'')
    if not isinstance(attrs, bytes):
        raise ClientError('Ungültige Torrent-Dateiattribute.')
    if b'l' in attrs or b'symlink path' in item:
        raise ClientError('Torrents mit symbolischen Verknüpfungen werden nicht unterstützt.')
    if b'p' in attrs or any(part.casefold() == '.pad' or part.startswith('_____padding_file_') for part in parts):
        raise ClientError('Torrents mit Padding-Dateien werden in dieser Version nicht unterstützt.')


def _length(value):
    if type(value) is not int or value < 0:
        raise ClientError('Ungültige Dateigröße im Torrent.')
    return value


def parse_torrent(torrent_bytes):
    """Return safe relative paths and the exact v1 infohash; never expose URLs."""
    if not isinstance(torrent_bytes, bytes) or not 0 < len(torrent_bytes) <= MAX_TORRENT_BYTES:
        raise ClientError('Eine .torrent-Datei mit höchstens 16 MiB auswählen.')
    decoder = _Decoder(torrent_bytes)
    meta = decoder.read()
    if decoder.pos != len(torrent_bytes) or not isinstance(meta, dict) or decoder.info_span is None:
        raise ClientError('Ungültige Torrent-Metadaten oder zusätzliche Daten nach dem Torrent.')
    info = meta.get(b'info')
    if not isinstance(info, dict):
        raise ClientError('Das Torrent-Info-Verzeichnis fehlt.')
    if b'meta version' in info or b'file tree' in info or b'piece layers' in meta:
        raise ClientError('v2- und Hybrid-Torrents werden in dieser Version nicht unterstützt; v1-Torrent verwenden.')
    name = _component(info.get(b'name'))
    if b'name.utf-8' in info and info[b'name.utf-8'] != info[b'name']:
        raise ClientError('Abweichende alternative Torrent-Dateinamen werden nicht unterstützt.')
    piece_length = info.get(b'piece length')
    if type(piece_length) is not int or not 1 <= piece_length <= MAX_PIECE_LENGTH:
        raise ClientError('Ungültige Torrent-Piece-Größe; höchstens 64 MiB sind erlaubt.')
    pieces = info.get(b'pieces')
    if not isinstance(pieces, bytes) or len(pieces) % 20:
        raise ClientError('Die v1-Piece-Prüfsummen des Torrents fehlen oder sind ungültig.')
    multi = b'files' in info
    if multi == (b'length' in info):
        raise ClientError('Der Torrent muss entweder genau eine Datei oder eine Dateiliste beschreiben.')
    raw_files = info[b'files'] if multi else [info]
    if not isinstance(raw_files, list) or not 1 <= len(raw_files) <= MAX_FILES:
        raise ClientError('Ein Import unterstützt höchstens 256 Torrent-Dateien.')
    _attributes(info, [name])
    files, seen, total = [], set(), 0
    for item in raw_files:
        if not isinstance(item, dict):
            raise ClientError('Ungültiger Eintrag in der Torrent-Dateiliste.')
        parts = [name]
        if multi:
            raw_path = item.get(b'path')
            if not isinstance(raw_path, list) or not 1 <= len(raw_path) <= MAX_DEPTH:
                raise ClientError('Ungültiger oder zu tiefer Torrent-Dateipfad.')
            if b'path.utf-8' in item and item[b'path.utf-8'] != raw_path:
                raise ClientError('Abweichende alternative Torrent-Dateipfade werden nicht unterstützt.')
            parts += [_component(part) for part in raw_path]
        _attributes(item, parts)
        relative = PurePosixPath(*parts).as_posix()
        key = relative.casefold()
        if len(relative) > 4096 or key in seen or any(key.startswith(old + '/') or old.startswith(key + '/') for old in seen):
            raise ClientError('Doppelte, kollidierende oder zu lange Torrent-Dateipfade.')
        seen.add(key)
        length = _length(item.get(b'length'))
        total += length
        if total > _MAX_INTEGER:
            raise ClientError('Der Torrent überschreitet die unterstützte Gesamtgröße.')
        files.append(dict(relative_path=relative, length=length))
    if total <= 0 or len(pieces) != ((total + piece_length - 1) // piece_length) * 20:
        raise ClientError('Die Anzahl der Torrent-Pieces stimmt nicht mit der vollständigen Dateigröße überein.')
    urls = [meta.get(b'announce')]
    tiers = meta.get(b'announce-list', [])
    if isinstance(tiers, list):
        urls.extend(url for tier in tiers if isinstance(tier, list) for url in tier)
    domains = set()
    for url in urls:
        if isinstance(url, bytes):
            try:
                domain = _domain(url.decode('utf-8'))
            except UnicodeError:
                continue
            if domain:
                domains.add(domain)
    start, end = decoder.info_span
    return dict(name=name, infohash=hashlib.sha1(torrent_bytes[start:end]).hexdigest(),
                files=files, piece_length=piece_length, pieces=pieces, total_length=total,
                tracker_domains=sorted(domains), multi_file=multi)
