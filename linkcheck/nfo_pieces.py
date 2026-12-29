"""Verify just the v1 torrent pieces that contain the requested sidecars."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import PurePosixPath
from threading import Event

from .clients import ClientError
from .repair_fs import _Directory, _signature
from .repair_plan import _SUBTITLE
from .scanner import _File, _FileError, _check_cancel, _descriptor_matches, _inspect
from .torrent_meta import MAX_PIECE_LENGTH


def _ranges(metadata, sources, missing, extensions):
    """Expand sidecar offsets to full piece boundaries and merge overlaps."""
    files, size = metadata['files'], metadata['piece_length']
    if (len(files) != len(sources) or type(size) is not int or not 1 <= size <= MAX_PIECE_LENGTH
            or not isinstance(missing, (set, frozenset))
            or any(type(i) is not int or not 0 <= i < len(files) for i in missing)):
        raise ClientError('Die Begleitdateien sind dem Torrent nicht eindeutig zugeordnet.')
    offsets = [0]
    for item in files:
        length = item['length']
        if type(length) is not int or length < 0:
            raise ClientError('Ungültige Dateigröße im Torrent.')
        offsets.append(offsets[-1] + length)
    total = offsets[-1]
    if (total != metadata['total_length'] or not isinstance(metadata['pieces'], bytes)
            or len(metadata['pieces']) != 20 * ((total + size - 1) // size)):
        raise ClientError('Die Torrent-Prüfsummen passen nicht zur Gesamtgröße.')

    ranges = []
    for index in sorted(missing):
        if PurePosixPath(files[index]['relative_path']).suffix.casefold() not in extensions or not files[index]['length']:
            raise ClientError('Nur freigegebene Begleitdateien mit Inhalt können geprüft werden.')
        start = offsets[index] // size * size
        stop = min(total, (offsets[index + 1] + size - 1) // size * size)
        if ranges and start <= ranges[-1][1]:
            ranges[-1] = ranges[-1][0], max(stop, ranges[-1][1])
        else:
            ranges.append((start, stop))
    return offsets, ranges


def _stable(source):
    current = _inspect(source.path, source.data_root, source.allowed_roots)
    if current.signature != source.signature:
        raise ClientError('Eine Datei wurde während der Piece-Prüfung verändert.')


@contextmanager
def _open_source(source):
    _stable(source)
    with _Directory(source.path.parent) as directory:
        fd = directory.open(source.path.name, os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0))
        try:
            before = os.fstat(fd)
            if not _descriptor_matches(source.st, before):
                raise ClientError('Eine Datei wurde beim Öffnen für die Piece-Prüfung ausgetauscht.')
            yield fd
            if _signature(os.fstat(fd)) != _signature(before):
                raise ClientError('Eine Datei wurde beim Lesen für die Piece-Prüfung verändert.')
            directory.verify()
        finally:
            os.close(fd)


def verify_nfo_pieces(metadata, sources, missing, cancel):
    return verify_sidecar_pieces(metadata, sources, missing, cancel, subtitles=False)


def verify_sidecar_pieces(metadata, sources, missing, cancel, *, subtitles):
    """Verify whole pieces and return the number of verified bytes per file."""
    if cancel is None:
        cancel = Event()
    _check_cancel(cancel)
    try:
        extensions = {'.nfo'} | _SUBTITLE if subtitles else {'.nfo'}
        offsets, ranges = _ranges(metadata, sources, missing, extensions)
        size, pieces = metadata['piece_length'], metadata['pieces']
        verified = [0] * len(sources)
        for start, stop in ranges:
            position = start
            digest = hashlib.sha1()
            for index, source in enumerate(sources):
                lo, hi = offsets[index], offsets[index + 1]
                end = min(hi, stop)
                if end <= max(start, lo):
                    continue
                _check_cancel(cancel)
                if not isinstance(source, _File):
                    raise ClientError('Eine für die Piece-Prüfung benötigte Torrent-Datei fehlt.')
                if source.st.st_size != hi - lo:
                    raise ClientError('Eine Dateigröße stimmt bei der Piece-Prüfung nicht mit dem Torrent überein.')
                verified[index] += end - position
                with _open_source(source) as fd:
                    os.lseek(fd, position - lo, os.SEEK_SET)
                    while position < end:
                        _check_cancel(cancel)
                        piece = position // size
                        boundary = min(stop, (piece + 1) * size)
                        block = os.read(fd, min(1024 * 1024, end - position, boundary - position))
                        if not block:
                            raise ClientError('Eine Datei wurde bei der Piece-Prüfung vorzeitig abgeschnitten.')
                        digest.update(block)
                        position += len(block)
                        if position == boundary:
                            if digest.digest() != pieces[20 * piece:20 * (piece + 1)]:
                                raise ClientError(f'Torrent-Piece {piece + 1} stimmt nicht überein.')
                            digest = hashlib.sha1()
            if position != stop:
                raise ClientError('Die für die Piece-Prüfung nötigen Daten sind unvollständig.')
        for index, count in enumerate(verified):
            if not count:
                continue
            _check_cancel(cancel)
            _stable(sources[index])
        _check_cancel(cancel)
        return verified
    except (OSError, _FileError, OverflowError):
        raise ClientError('Eine Quelldatei ist für die Piece-Prüfung nicht sicher lesbar.') from None
    except (TypeError, KeyError, ValueError, IndexError, AttributeError):
        raise ClientError('Ungültige Dateiangaben für die Piece-Prüfung.') from None
