"""Read-only, diagnostic v1 piece evidence. Never authorizes an import."""

import hashlib
import os
from threading import Event
import time

from .clients import ClientError
from .nfo_pieces import _open_source, _stable
from .scanner import _File, _FileError, _check_cancel
from .torrent_meta import MAX_FILES, MAX_PIECE_LENGTH


_MAX_CHOICES = 8
_PROBE_BYTES = 8 * 1024 * 1024


def _layout(metadata, sources):
    """Keep offsets in the original manifest even when a file is absent."""
    files, size, pieces = metadata['files'], metadata['piece_length'], metadata['pieces']
    if (not 1 <= len(files) <= MAX_FILES or len(files) != len(sources) or type(size) is not int
            or not 1 <= size <= MAX_PIECE_LENGTH):
        raise ClientError('Ungültige Dateiliste oder Piece-Größe.')
    offsets, available = [0], []
    for row, source in zip(files, sources):
        length = row['length']
        if type(length) is not int or length < 0:
            raise ClientError('Ungültige Dateigröße im Torrent.')
        offsets.append(offsets[-1] + length)
        available.append(source if isinstance(source, _File) and source.st.st_size == length else None)
    total = offsets[-1]
    if (total <= 0 or type(metadata['total_length']) is not int or total != metadata['total_length']
            or not isinstance(pieces, bytes)
            or len(pieces) != 20 * ((total + size - 1) // size)):
        raise ClientError('Die Torrent-Prüfsummen passen nicht zur Gesamtgröße.')
    return offsets, available


def _ranges(offsets, sources, size):
    """Trim runs of known bytes inwards to complete, nonoverlapping pieces."""
    start = 0
    for index, source in enumerate(sources):
        if source is None and offsets[index] < offsets[index + 1]:
            stop = offsets[index] // size * size
            if start < stop:
                yield start, stop
            start = (offsets[index + 1] + size - 1) // size * size
    if start < offsets[-1]:
        # The very last torrent piece can be shorter than the nominal size.
        yield start, offsets[-1]


def _read(metadata, offsets, sources, ranges, progress, cancel, checked, on_mismatch=None):
    size, pieces = metadata['piece_length'], metadata['pieces']
    verified, mismatches = [0] * len(sources), set()
    total = sum(stop - start for start, stop in ranges)
    done, last = 0, 0.0
    for start, stop in ranges:
        position = start
        digest, portions = hashlib.sha1(), []
        for index, source in enumerate(sources):
            end = min(offsets[index + 1], stop)
            if position >= end:
                continue
            _check_cancel(cancel)
            with _open_source(source) as fd:
                checked[id(source)] = source
                os.lseek(fd, position - offsets[index], os.SEEK_SET)
                while position < end:
                    piece = position // size
                    boundary = min((piece + 1) * size, stop)
                    length = min(boundary, end) - position
                    portions.append((index, length))
                    remaining = length
                    while remaining:
                        _check_cancel(cancel)
                        block = os.read(fd, min(1024 * 1024, remaining))
                        if not block:
                            raise ClientError('Eine Datei wurde während der Piece-Prüfung verkürzt.')
                        digest.update(block)
                        remaining -= len(block)
                    position += length
                    done += length
                    if position == boundary:
                        # Commit counts only after checking every file in this piece.
                        if digest.digest() == pieces[20 * piece:20 * (piece + 1)]:
                            for owner, count in portions:
                                verified[owner] += count
                        else:
                            mismatches.update(owner for owner, _ in portions)
                            if on_mismatch and on_mismatch(tuple(owner for owner, _ in portions)) is False:
                                return verified, mismatches
                        digest, portions = hashlib.sha1(), []
                    if progress and (done == total or time.monotonic() - last >= .25):
                        progress(dict(phase='candidate_verify', current=index + 1, total=len(sources),
                                      bytes_done=done, bytes_total=total, detail='Vollständige Torrent-Pieces prüfen.'))
                        last = time.monotonic()
            if position == stop:
                break
        if position != stop or portions:
            raise ClientError('Die Prüfung hat nicht alle vorgesehenen Torrent-Pieces erfasst.')
    return verified, mismatches


def _confirm(checked, cancel):
    for source in checked.values():
        _check_cancel(cancel)
        _stable(source)
    _check_cancel(cancel)


def partial_proof(metadata, sources, progress, cancel, *, start_piece=0, on_mismatch=None):
    """Return verified counts and mismatched indices. A callback can stop on a conclusive failure."""
    cancel = cancel or Event()
    _check_cancel(cancel)
    try:
        offsets, available = _layout(metadata, sources)
        size = metadata['piece_length']
        first = start_piece * size
        ranges = [(max(first, begin), end) for begin, end in _ranges(offsets, available, size) if end > first]
        checked = {}
        proof = _read(metadata, offsets, available, ranges, progress, cancel, checked, on_mismatch)
        _confirm(checked, cancel)
        return proof
    except (OSError, _FileError, OverflowError):
        raise ClientError('Die Quelldateien sind für die Piece-Prüfung nicht sicher lesbar.') from None
    except (TypeError, KeyError, ValueError, IndexError, AttributeError):
        raise ClientError('Ungültige Dateiangaben für die Piece-Prüfung.') from None


def choose_source(metadata, sources, index, candidates, cancel):
    """Find one candidate by bounded piece probes. A full recheck is mandatory."""
    cancel = cancel or Event()
    _check_cancel(cancel)
    try:
        if type(index) is not int or not 0 <= index < len(sources) or not 1 <= len(candidates) <= _MAX_CHOICES:
            return None
        offsets, available = _layout(metadata, sources)
        lo, hi = offsets[index:index + 2]
        choices = [f for f in candidates if isinstance(f, _File) and f.st.st_size == hi - lo]
        if not choices or hi == lo:
            return None
        available[index] = choices[0]
        size = metadata['piece_length']
        # Only a single known run can intersect this file. Keep the probe
        # bounded even for large samples and unusual piece lengths.
        budget = max(1, min(4096, _PROBE_BYTES // size)) * size
        for start, stop in _ranges(offsets, available, size):
            if stop <= lo or start >= hi:
                continue
            left = max(start, lo // size * size)
            right = min(stop, (hi + size - 1) // size * size, left + budget)
            checked, matches = {}, []
            for candidate in choices:
                available[index] = candidate
                counts, bad = _read(metadata, offsets, available, [(left, right)], None, cancel, checked)
                if counts[index] and not bad:
                    matches.append(candidate)
            _confirm(checked, cancel)
            return matches[0] if len(matches) == 1 else None
        return None
    except (OSError, _FileError, OverflowError):
        raise ClientError('Eine alternative Quelldatei ist nicht sicher lesbar.') from None
    except (TypeError, KeyError, ValueError, IndexError, AttributeError):
        raise ClientError('Ungültige Dateiangaben für die Piece-Prüfung.') from None
