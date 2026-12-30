"""Name-independent hardlink discovery and optional sequential SHA-256 checks."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import time
from urllib.parse import urlsplit

from .clients import ClientError, create_torrent_client as QbitClient, RadarrClient, movie_url
from .series_scope import in_scope, validate_series_scope


class _Cancelled(Exception):
    pass


class _FileError(Exception):
    pass


@dataclass
class _File:
    path: Path
    st: os.stat_result
    data_root: Path
    allowed_roots: tuple

    @property
    def identity(self):
        return self.st.st_dev, self.st.st_ino

    @property
    def signature(self):
        return "sha256:" + json.dumps([
            self.st.st_dev, self.st.st_ino, self.st.st_size,
            self.st.st_mtime_ns, self.st.st_ctime_ns,
        ], separators=(",", ":"))


def _under(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _inspect(path, data_root, allowed_roots):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts or not _under(path, data_root):
        raise _FileError("Dateipfad liegt außerhalb des freigegebenen Datenordners.")
    if not any(_under(path, root) for root in allowed_roots):
        raise _FileError("Dateipfad liegt außerhalb der konfigurierten Film-/Torrent-Ordner.")
    try:
        current = data_root
        if current.is_symlink():
            raise _FileError("Symbolische Verknüpfung; kein bestätigter Hardlink.")
        for component in path.relative_to(data_root).parts:
            current = current / component
            if current.is_symlink():
                raise _FileError("Symbolische Verknüpfung; kein bestätigter Hardlink.")
        resolved = path.resolve(strict=True)
        if not _under(resolved, data_root.resolve(strict=True)) or not any(
            _under(resolved, root.resolve(strict=False)) for root in allowed_roots
        ):
            raise _FileError("Aufgelöster Dateipfad liegt außerhalb der freigegebenen Ordner.")
        st = path.stat(follow_symlinks=False)
        if not stat.S_ISREG(st.st_mode) or st.st_ino <= 0:
            raise _FileError("Keine reguläre Datei mit verlässlicher Dateikennung.")
        return _File(path, st, data_root, tuple(allowed_roots))
    except (OSError, RuntimeError, ValueError):
        raise _FileError("Datei nicht erreichbar oder keine Leseberechtigung.") from None


def _torrent_path(save_path, name):
    name = str(name).replace("\\", "/")
    relative = PurePosixPath(name)
    if not name or "\x00" in name or ":" in name or relative.is_absolute() or ".." in relative.parts:
        raise _FileError("Unsicherer relativer Torrent-Dateipfad.")
    return Path(str(save_path)).joinpath(*relative.parts)


def _domain(url):
    try:
        parsed = urlsplit(str(url))
        if parsed.scheme.lower() not in {"http", "https", "udp"} or not parsed.hostname:
            return None
        return parsed.hostname.rstrip(".").lower().encode("idna").decode("ascii")
    except (ValueError, UnicodeError):
        return None


def _number(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _media_text(value):
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    if len(text) > 120 or text.casefold() in {"", "unknown", "n/a", "none", "null", "undefined", "0"}:
        return ""
    return text


def _media_resolution(value, scan_type):
    text = _media_text(value)
    if text.casefold() in {"4k", "uhd", "2160p"}:
        return "4K"
    if re.fullmatch(r"(?:480|576|720|1080)[pi]", text, re.IGNORECASE):
        return text.lower()
    dimensions = re.fullmatch(r"(\d{1,5})\s*[x×]\s*(\d{1,5})", text, re.IGNORECASE)
    if not dimensions:
        return ""
    width, height = (int(value) for value in dimensions.groups())
    if not width or not height:
        return ""
    if (width, height) in {(3840, 2160), (4096, 2160)}:
        return "4K"
    if (width, height) in {(1920, 1080), (1280, 720), (720, 576), (720, 480)}:
        scan = _media_text(scan_type).casefold()
        if scan == "progressive":
            return f"{height}p"
        if scan == "interlaced":
            return f"{height}i"
    # Cropped or nonstandard frames keep their actual dimensions. In particular,
    # absence of scanType is not evidence that a 1080-line frame is progressive.
    return f"{width}×{height}"


def _media_channels(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    text = str(value).strip()
    if not re.fullmatch(r"\d{1,3}(?:\.\d{1,4})?", text):
        return ""
    try:
        channels = Decimal(text)
    except InvalidOperation:
        return ""
    if not channels.is_finite() or channels <= 0:
        return ""
    normalized = format(channels, "f")
    return normalized.rstrip("0").rstrip(".") if "." in normalized else normalized


def _media_info(movie_file):
    """Display metadata from the existing Radarr movieFile.mediaInfo response.

    Radarr's formatted audioCodec/audioChannels represent its primary audio
    stream. No codec, HDR mode or channel layout is guessed from release names.
    """
    source = movie_file.get("mediaInfo")
    if not isinstance(source, dict):
        source = {}
    # Current Radarr still fills the flattened fields from the first audio
    # stream, but marks them obsolete. Its stream codec is already formatted;
    # do not reinterpret profile/title or choose a different, richer track.
    streams = source.get("audioStreams")
    primary = streams[0] if isinstance(streams, list) and streams and isinstance(streams[0], dict) else {}
    dynamic_range = _media_text(source.get("videoDynamicRangeType")) or _media_text(source.get("videoDynamicRange"))
    range_labels = {
        "dv": "Dolby Vision", "dolby vision": "Dolby Vision",
        "dv hdr10": "Dolby Vision / HDR10", "dv hdr10plus": "Dolby Vision / HDR10+",
        "dv hdr10+": "Dolby Vision / HDR10+", "dv hlg": "Dolby Vision / HLG",
        "dv sdr": "Dolby Vision / SDR", "hdr10plus": "HDR10+", "hdr10+": "HDR10+",
        "hdr10": "HDR10", "hdr": "HDR", "sdr": "SDR", "hlg": "HLG", "pq": "PQ",
    }
    return {
        "resolution": _media_resolution(source.get("resolution"), source.get("scanType")),
        "video_codec": _media_text(source.get("videoCodec")),
        "dynamic_range": range_labels.get(dynamic_range.casefold(), dynamic_range),
        "audio_codec": _media_text(source.get("audioCodec")) or _media_text(primary.get("codec")),
        "audio_channels": _media_channels(source.get("audioChannels")) or _media_channels(primary.get("channels")),
    }


def _filename_media_info(path):
    """Read explicit release tags from a basename, never parent folders/title.

    Tags after the final year or inside metadata brackets are deliberately a
    narrower input than arbitrary filename words. The result is a filename
    claim, not verified media analysis, and callers must retain that provenance.
    """
    fields = ("resolution", "video_codec", "dynamic_range", "audio_codec", "audio_channels")
    result = dict.fromkeys(fields, "")
    if not isinstance(path, str) or not path or len(path) > 8192:
        return result
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"\.(?:mkv|mp4|m4v|avi|mov|ts|m2ts|wmv)$", "", name, flags=re.IGNORECASE)
    years = list(re.finditer(r"(?<![a-z0-9])(?:19\d{2}|20\d{2})(?![a-z0-9])", name, re.IGNORECASE))
    if years:
        tags = name[years[-1].end():]
    else:
        tags = " ".join(re.findall(r"\[([^\[\]]{1,160})\]", name))
    if not tags:
        return result

    def matches(pattern):
        return re.findall(r"(?<![a-z0-9])(?:" + pattern + r")(?![a-z0-9])", tags, re.IGNORECASE)

    resolutions = {"4K" if item.casefold() in {"4k", "2160p", "2160i"} else item.lower()
                   for item in matches(r"4k|2160[pi]|1080[pi]|720p|576[pi]|480[pi]")}
    if len(resolutions) == 1:
        result["resolution"] = resolutions.pop()
    codecs = {label for pattern, label in (
        (r"x265|h[ ._-]?265|hevc", "HEVC"),
        (r"x264|h[ ._-]?264|avc", "AVC"), (r"av1", "AV1"),
    ) if matches(pattern)}
    if len(codecs) == 1:
        result["video_codec"] = codecs.pop()

    dv = bool(matches(r"dv|dovi|dolby[ ._-]*vision"))
    hdr_plus = bool(matches(r"hdr10(?:\+|plus)"))
    hdr10 = bool(matches(r"hdr10(?!\+|plus)"))
    hdr = bool(matches(r"hdr"))
    hlg, sdr = bool(matches(r"hlg")), bool(matches(r"sdr"))
    ranges = [label for present, label in (
        (hdr_plus or hdr10, "HDR10+" if hdr_plus else "HDR10"), (hlg, "HLG"), (sdr, "SDR")
    ) if present]
    # DV plus its explicit compatibility mode is useful. Incompatible claims
    # such as SDR and HDR10 together are left unset instead of picking one.
    if len(ranges) <= 1 and not (sdr and hdr):
        if not ranges and hdr:
            ranges = ["HDR"]
        if dv:
            ranges.insert(0, "Dolby Vision")
        result["dynamic_range"] = " / ".join(ranges)

    codec_pattern = (r"E[ ._-]?AC[ ._-]?3|DDP|DD\+|TrueHD|DTS[ ._-]?HD[ ._-]?MA|"
                     r"DTS[ ._:-]?X|DTS[ ._-]?HD|DTS|AC[ ._-]?3|DD|AAC|FLAC")
    audio = list(re.finditer(r"(?<![a-z0-9])(" + codec_pattern + r")(?=$|[^a-z0-9]|[1-9]\.[01])", tags, re.IGNORECASE))
    audio_values, channel_values = set(), set()
    codec_labels = {"EAC3": "EAC3", "DDP": "EAC3", "DD+": "EAC3", "TRUEHD": "TrueHD",
                    "DTSHDMA": "DTS-HD MA", "DTSX": "DTS:X", "DTSHD": "DTS-HD",
                    "DTS": "DTS", "AC3": "AC3", "DD": "AC3", "AAC": "AAC", "FLAC": "FLAC"}
    for match in audio:
        codec = codec_labels[re.sub(r"[ ._:-]", "", match.group(1)).upper()]
        suffix = tags[match.end():]
        detail = re.match(r"(?:(?:[ ._-]*)(?:Atmos(?![a-z0-9])|[1-9]\.[01](?!\d|\.\d))){0,2}", suffix, re.IGNORECASE).group()
        if re.search(r"Atmos", detail, re.IGNORECASE):
            if codec not in {"EAC3", "TrueHD"}:
                return result  # Conflicting audio tags do not establish a usable track.
            codec += " Atmos"
        audio_values.add(codec)
        channel_values.update(re.findall(r"[1-9]\.[01](?!\d|\.\d)", detail))
    if len(audio_values) == 1:
        result["audio_codec"] = audio_values.pop()
        if len(channel_values) == 1:
            result["audio_channels"] = _media_channels(channel_values.pop())
    return result


def enrich_media_info(media_info, media_info_sources, path):
    """Return new display/source dictionaries, filling only missing values.

    Older snapshots with values but no source map were produced exclusively
    from Radarr. This pure helper also lets the API enrich saved snapshots
    without opening files, contacting upstream services or changing the store.
    """
    supplied = media_info if isinstance(media_info, dict) else {}
    old_sources = media_info_sources if isinstance(media_info_sources, dict) else {}
    fallback = _filename_media_info(path)
    # Codec/channels form one audio claim. Never create an unsupported hybrid,
    # e.g. Radarr AAC plus 5.1 from an explicitly different EAC3 filename track.
    def audio_identity(value):
        return re.sub(r"[ ._:\-/]", "", _media_text(value)).casefold()
    codec_conflict = (_media_text(supplied.get("audio_codec")) and fallback["audio_codec"]
                      and audio_identity(supplied["audio_codec"]) != audio_identity(fallback["audio_codec"]))
    channels_conflict = (_media_channels(supplied.get("audio_channels")) and fallback["audio_channels"]
                         and _media_channels(supplied["audio_channels"]) != fallback["audio_channels"])
    if codec_conflict or channels_conflict:
        fallback["audio_codec"] = fallback["audio_channels"] = ""
    info, sources = {}, {}
    for key, filename_value in fallback.items():
        value = _media_text(supplied.get(key))
        info[key] = value or filename_value
        sources[key] = (old_sources.get(key) if old_sources.get(key) in ("radarr", "filename") else "radarr") if value else (
            "filename" if filename_value else "")
    return info, sources


def _complete(torrent, item):
    try:
        return (float(torrent.get("progress", 0)) >= 1
                and float(item.get("progress", 0)) >= 1
                and torrent.get("state") not in {
                    "checkingDL", "checkingUP", "checkingResumeData", "moving",
                    "allocating", "metaDL", "forcedMetaDL", "missingFiles", "error",
                })
    except (TypeError, ValueError):
        return False


def _check_cancel(cancel):
    if cancel.is_set():
        raise _Cancelled()


def _cached_digest(file, store):
    current = _inspect(file.path, file.data_root, file.allowed_roots)
    if current.signature != file.signature:
        raise _FileError("Datei wurde während des Scans geändert; erneut prüfen.")
    cached = store.hash_get(current.signature)
    if cached and len(cached) == 64 and all(ch in "0123456789abcdef" for ch in cached):
        return cached
    return None


def _descriptor_matches(path_stat, descriptor_stat):
    fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns")
    # Windows Python may expose creation time in stat().st_ctime but change
    # time in fstat().st_ctime. Compare both API-specific ctimes before/after,
    # never conflate their meanings. Linux uses change time in both APIs.
    if os.name != "nt":
        fields += ("st_ctime_ns",)
    return all(getattr(path_stat, field) == getattr(descriptor_stat, field) for field in fields)


def _hash_file(file, store, cancel, on_bytes):
    """Hash stable complete files, checking the descriptor and path before/after."""
    _check_cancel(cancel)
    before = _inspect(file.path, file.data_root, file.allowed_roots)
    if before.signature != file.signature:
        raise _FileError("Datei wurde während des Scans geändert; erneut prüfen.")
    cached = _cached_digest(before, store)
    if cached:
        return cached
    fd = None
    try:
        fd = os.open(file.path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb", closefd=True) as handle:
            fd = None
            opened = _File(file.path, os.fstat(handle.fileno()), file.data_root, file.allowed_roots)
            if not _descriptor_matches(before.st, opened.st):
                raise _FileError("Datei wurde während des Öffnens geändert; erneut prüfen.")
            digest = hashlib.sha256()
            done = 0
            last_report = 0.0
            while True:
                _check_cancel(cancel)
                block = handle.read(4 * 1024 * 1024)
                if not block:
                    break
                digest.update(block)
                done += len(block)
                now = time.monotonic()
                if now - last_report >= 0.25 or done >= file.st.st_size:
                    on_bytes(done, file.st.st_size)
                    last_report = now
            after_fd = _File(file.path, os.fstat(handle.fileno()), file.data_root, file.allowed_roots)
            after_path = _inspect(file.path, file.data_root, file.allowed_roots)
            if (after_fd.signature != opened.signature or after_path.signature != before.signature
                    or done != file.st.st_size):
                raise _FileError("Datei wurde während der SHA-Prüfung geändert; Ergebnis verworfen.")
        _check_cancel(cancel)
        result = digest.hexdigest()
        store.hash_put(before.signature, result)
        return result
    except OSError:
        raise _FileError("Datei konnte für die SHA-Prüfung nicht gelesen werden.") from None
    finally:
        if fd is not None:
            os.close(fd)


def _status(status, reason, candidates=()):
    return {"status": status, "reason": reason,
            "torrent_names": sorted({str(c["name"]) for c in candidates})}


def _radarr_file(raw):
    movie_file = raw.get("movieFile") or {}
    if not isinstance(movie_file, dict):
        movie_file = {}
    path = movie_file.get("path")
    if not isinstance(path, str):
        path = None
    if (not path and isinstance(movie_file.get("relativePath"), str) and movie_file["relativePath"]
            and isinstance(raw.get("path"), str) and raw["path"]):
        path = str(Path(raw["path"]) / movie_file["relativePath"])
    return movie_file, path


def _has_movie_file(raw, movie_file):
    return not (raw.get("hasFile") is False or (
        raw.get("hasFile") is not True and not movie_file and _number(raw.get("movieFileId")) <= 0))


def _path_key(path):
    # Lexical comparison only: resolving unrelated Radarr paths would touch
    # their filesystem entries, contrary to the single-movie scan boundary.
    return os.path.normcase(os.path.abspath(str(path)))


def _series_selection(known, live, scope):
    """Bind the selected Sonarr records before inspecting any media files."""
    saved = [row for row in known if in_scope(row, scope)]
    selected = [row for row in live if in_scope(row, scope)]
    by_id = {row['id']: row for row in saved}
    if (not saved or len(by_id) != len(saved) or len(selected) != len(saved)
            or {row['id'] for row in selected} != by_id.keys()
            or any(_radarr_file(row)[1] != by_id[row['id']].get('path')
                   or any(row.get(k) != by_id[row['id']].get(k) for k in ('tvdb_id', 'season', 'episodes'))
                   for row in selected)):
        raise ClientError('Die Episodendateien der Auswahl haben sich geändert. Bitte Sonarr erneut scannen.')
    return selected


def scan(config, store, progress, cancel, deep=False, movie_id=None, library='radarr', series_scope=None,
         *, release=None, repair_evidence=None, single=False):
    """Return a snapshot; never replace the caller's prior result on global failure.

    Missing means no corresponding file was found in the checked local torrents.
    A release refresh is limited to known candidates for the affected media.
    Targeted scans default to SHA. single=True requests a normal title refresh.
    A release refresh supplies fresh Arr records and the relevant torrent hashes.
    It must not depend on the old episode file IDs or start a deep scan.
    Callers must merge a successful partial result rather than replace a library.
    """
    if library not in ('radarr', 'sonarr'):
        raise ClientError('Unbekannte Bibliothek.')
    series = library == 'sonarr'
    service = 'Sonarr' if series else 'Radarr'
    if single and (deep or release is not None
                   or series and (series_scope is None or movie_id is not None)
                   or not series and (movie_id is None or series_scope is not None)):
        raise ClientError('Für den Einzelscan einen Film oder eine vollständige Serie auswählen.')
    if release is not None and (deep or movie_id is not None or series_scope is not None
                                or not release.files or not release.hashes):
        raise ClientError('Ungültige Auswahl für den Nachscan.')
    if series_scope is not None:
        if not series or movie_id is not None or not single and deep is not True:
            raise ClientError('Eine Serienprüfung benötigt Sonarr, SHA und genau eine Serien- oder Staffelauswahl.')
        series_scope = validate_series_scope(series_scope)
        if single and 'season' in series_scope:
            raise ClientError('Der Einzelscan prüft alle Staffeln einer Serie.')
    if movie_id is not None:
        if isinstance(movie_id, bool) or not isinstance(movie_id, int) or movie_id <= 0:
            raise ClientError("Für die Einzelprüfung ist eine positive Film-ID erforderlich.")
        deep = not single
    movies = []
    warnings = []
    result = {"movies": movies, "warnings": warnings, "scanned_at": None,
              "complete": True, "cancelled": False, "deep": bool(deep), "tracker_counts": {},
              "tracker_torrents": {}, "library_count": 0, "excluded_no_file": 0}
    if movie_id is not None:
        result.update(partial=True, movie_id=movie_id)
    if series_scope is not None:
        result.update(partial=True, series_scope=series_scope)
    radarr = qbit = None
    target_signatures, target_sizes = {}, set()
    other_movie_paths, selected_paths = set(), set()

    def emit(phase, current, total, detail, **extra):
        progress({"phase": phase, "current": current, "total": total, "detail": detail, **extra})

    def warn(message):
        result["complete"] = False
        if message not in warnings:
            warnings.append(message)

    try:
        _check_cancel(cancel)
        data_root = Path(config.data_root).absolute()
        movie_root = Path(config.series_root if series else config.movie_root).absolute()
        torrent_root = Path(config.torrent_root).absolute()
        if not _under(movie_root, data_root) or not _under(torrent_root, data_root):
            raise ClientError("Film- und Torrent-Ordner müssen innerhalb des Datenordners liegen.")
        backend_name = 'Qui' if getattr(config, 'torrent_backend', 'qbit') == 'qui' else 'qBittorrent'
        emit("connect", 0, 0, f"{service} und {backend_name} werden gelesen.")
        if release is not None:
            result.update(partial=True, library=library, verified_links={})
            library = release.files
        elif series:
            from .sonarr import SonarrClient
            radarr = SonarrClient(config)
            result['library'] = 'sonarr'
            if series_scope is not None:
                known = (store.snapshot('sonarr') or {}).get('movies', [])
                if single:
                    library, missing = radarr.series_inventory(series_scope['series_id'])
                    saved = [row for row in known if in_scope(row, series_scope)]
                    if (not saved or not library or any(not in_scope(row, series_scope) for row in library)
                            or {row.get('tvdb_id') for row in saved} != {row.get('tvdb_id') for row in library}):
                        raise ClientError('Die gewählte Serie hat keine Dateien oder wurde geändert. Bitte Sonarr erneut scannen.')
                    result.update(no_file_episodes=missing, excluded_no_file=len(missing))
                else:
                    live = radarr.series_files(series_scope['series_id'])
                    library = _series_selection(known, live, series_scope)
                _check_cancel(cancel)
                result.update(series_count=1, episode_count=result['excluded_no_file'] + sum(
                    len(row['episodes']) for row in library))
            elif movie_id is None:
                listing = radarr.library(check_cancel=lambda: _check_cancel(cancel),
                                         progress=lambda i, n, title: emit("series", i, n, title))
                library = listing['files']
                for key in ('series_count', 'episode_count', 'excluded_no_file', 'no_file_episodes'):
                    result[key] = listing[key]
            else:
                known = (store.snapshot('sonarr') or {}).get('movies', [])
                saved = next((r for r in known if r.get('id') == movie_id), None)
                if saved is None:
                    raise ClientError('Folgendatei fehlt im letzten Sonarr-Scan.')
                other_movie_paths.update(_path_key(r['path']) for r in known
                                         if r.get('path') and r['path'] != saved['path'])
                library = radarr.series_files(saved['series_id'])
                if not any(row['id'] == movie_id and row['series_id'] == saved['series_id']
                           and row.get('tvdb_id') == saved.get('tvdb_id')
                           and row['episodes'] == saved['episodes']
                           and _radarr_file(row)[1] == saved['path'] for row in library):
                    raise ClientError('Folgendatei wurde geändert. Bitte Sonarr erneut scannen.')
        else:
            radarr = RadarrClient(config)
            library = [radarr.movie(movie_id)] if single else radarr.movies()
        _check_cancel(cancel)
        if movie_id is not None:
            selected = [raw for raw in library if raw.get("id") == movie_id]
            if len(selected) != 1:
                raise ClientError("Der gewählte Film wurde in Radarr nicht eindeutig gefunden.")
            raw = selected[0]
            movie_file, target_path = _radarr_file(raw)
            if not _has_movie_file(raw, movie_file):
                raise ClientError("Für den gewählten Film ist in Radarr keine Filmdatei vorhanden.")
            for other in library:
                if other.get("id") != movie_id:
                    _, other_path = _radarr_file(other)
                    if other_path and _path_key(other_path) != _path_key(target_path):
                        other_movie_paths.add(_path_key(other_path))
            library = selected
        if result.get("partial"):
            # Inventory qBittorrent once, but only inspect candidates matching
            # an actual selected file size. Recheck signatures after inventory.
            for raw in library:
                _check_cancel(cancel)
                target_path = _radarr_file(raw)[1]
                try:
                    if not target_path:
                        raise _FileError(f"{service} liefert keinen Dateipfad.")
                    target_file = _inspect(target_path, data_root, (movie_root,))
                    if target_file.st.st_size == 0:
                        raise _FileError("Die Folgendatei ist leer." if series else "Die Filmdatei ist leer.")
                except _FileError as exc:
                    if movie_id is not None:
                        raise ClientError(f"Einzelprüfung nicht möglich: {exc}") from None
                    # The normal per-file pass below will mark this episode unknown.
                    continue
                target_signatures[raw['id']] = target_file.signature
                target_sizes.add(target_file.st.st_size)
                selected_paths.add(_path_key(target_path))
        result["library_count"] = result.get('episode_count', len(library))
        _check_cancel(cancel)
        qbit = QbitClient(config)
        qbit.login()
        unknown_tracker_assignment = False
        if release is None:
            torrents = qbit.torrents()  # A global failure raises: previous snapshot stays intact.
        else:
            torrents = []
            for infohash in release.hashes:
                _check_cancel(cancel)
                try:
                    torrent = qbit.torrent_by_hash(infohash)
                except ClientError:
                    unknown_tracker_assignment = True
                    warn("Ein Torrent konnte beim Nachscan nicht abgefragt werden.")
                    continue
                if torrent:
                    torrents.append(torrent)
        _check_cancel(cancel)
        if release is None and getattr(config, 'torrent_backend', 'qbit') == 'qui':
            from .tracker_sources import sync_qui_trackers
            store.configure_torrent_backend(config)
            sync_qui_trackers(qbit, store)
            _check_cancel(cancel)

        discovered = set()
        inventories = []
        for index, torrent in enumerate(torrents, 1):
            _check_cancel(cancel)
            emit("trackers", index, len(torrents), "Tracker-Zuordnungen werden gelesen.")
            domains = set()
            try:
                torrent_hash = torrent.get("hash")
                if not torrent_hash:
                    raise ClientError("qBittorrent: Torrent-Kennung fehlt.")
                for tracker in qbit.trackers(torrent_hash):
                    domain = _domain(tracker.get("url"))
                    if domain:
                        domains.add(domain)
            except ClientError:
                unknown_tracker_assignment = True
                fallback = _domain(torrent.get("tracker"))
                if fallback:
                    domains.add(fallback)
                warn("Tracker-Zuordnungen konnten nicht vollständig gelesen werden; fehlende Treffer bleiben unklar.")
            discovered.update(domains)
            inventories.append((torrent, domains))
        if release is None:
            store.register_trackers(sorted(discovered))
        # Evidence stays keyed by raw announce hostname. Logical tracker groups
        # are a reversible read-time projection, not a destructive scan mapping.
        host_rows = (store.list_tracker_hosts() if hasattr(store, "list_tracker_hosts")
                     else store.list_trackers())
        active = sorted(str(row["id"]) for row in host_rows if not row.get("ignored"))
        active_set = set(active)
        by_identity = defaultdict(list)
        by_size = defaultdict(list)
        uncertain = defaultdict(set)
        tracker_torrents = defaultdict(set)

        for index, (torrent, domains) in enumerate(inventories, 1):
            _check_cancel(cancel)
            torrent_hash = str(torrent.get("hash") or "").strip().lower()
            for domain in domains:
                if torrent_hash:
                    tracker_torrents[domain].add(torrent_hash)
            domains = domains & active_set
            if not domains:
                continue
            emit("files", index, len(inventories), "Torrent-Dateien werden geprüft.")
            try:
                items = qbit.files(torrent.get("hash", ""))
                if not items:
                    raise ClientError("qBittorrent: Dateiliste fehlt.")
            except ClientError:
                for domain in domains:
                    uncertain[domain].add(None)
                warn("Mindestens eine Torrent-Dateiliste ist nicht verfügbar; betroffene Tracker bleiben teilweise unklar.")
                continue
            for item in items:
                _check_cancel(cancel)
                size = _number(item.get("size"), -1)
                if result.get("partial"):
                    if size < 0:
                        for domain in domains:
                            uncertain[domain].add(None)
                        warn("Eine Torrent-Dateigröße fehlt. Die Prüfung bleibt teilweise unklar.")
                        continue
                    if size not in target_sizes:
                        continue
                if not _complete(torrent, item):
                    # Incomplete/skipped files are not hashable evidence. Only films
                    # of this byte size could be affected; unrelated samples do not
                    # render the entire library indeterminate.
                    for domain in domains:
                        uncertain[domain].add(size if size >= 0 else None)
                    continue
                try:
                    torrent_path = _torrent_path(torrent.get("save_path", ""), item.get("name", ""))
                    # A client may use a Sonarr file in place, even a file
                    # absent from the last snapshot. Keep the scope boundary.
                    if (((single or series_scope is not None or release is not None) and _under(torrent_path, movie_root)
                         and _path_key(torrent_path) not in selected_paths)
                            or other_movie_paths and _path_key(torrent_path) in other_movie_paths):
                        for domain in domains:
                            uncertain[domain].add(size)
                        warn("Eine Torrent-Datei verweist auf eine Sonarr-Folge außerhalb der Auswahl. Sie wird nicht gelesen."
                             if series else "Eine Torrent-Datei verweist auf einen anderen Radarr-Film; dieser wird bei der Einzelprüfung nicht gelesen.")
                        continue
                    file = _inspect(torrent_path, data_root, (torrent_root, movie_root))
                    if size < 0 or file.st.st_size != size:
                        raise _FileError("Torrent-Dateigröße stimmt nicht mit der gespeicherten Datei überein.")
                except _FileError:
                    for domain in domains:
                        uncertain[domain].add(size if size >= 0 else None)
                    warn("Mindestens eine Torrent-Datei ist nicht sicher prüfbar; passende Filmgrößen bleiben unklar.")
                    continue
                entry = {"file": file, "domains": domains, "name": str(torrent.get("name") or "Torrent")}
                if release is not None or repair_evidence is not None:
                    entry["hash"] = torrent_hash
                by_identity[file.identity].append(entry)
                by_size[file.st.st_size].append(entry)

        result["tracker_torrents"] = {str(row["id"]): sorted(tracker_torrents[str(row["id"])])
                                      for row in host_rows}
        result["tracker_counts"] = {host: len(hashes) for host, hashes in result["tracker_torrents"].items()}

        for index, raw in enumerate(library, 1):
            _check_cancel(cancel)
            title = str(raw.get("title") or "Unbekannter Film")
            emit("episodes" if series else "movies", index, len(library), title)
            movie_file, path = _radarr_file(raw)
            # A wanted/unreleased Radarr entry has no file to audit. Explicit
            # hasFile=False also wins over stale movieFile metadata. A claimed
            # file without usable metadata must remain an actionable unknown.
            if not _has_movie_file(raw, movie_file):
                result["excluded_no_file"] += 1
                continue
            quality = movie_file.get("quality") or {}
            quality = (quality.get("quality") or {}) if isinstance(quality, dict) else {}
            if not isinstance(quality, dict):
                quality = {}
            media_info, media_info_sources = enrich_media_info(
                _media_info(movie_file), None, movie_file.get("path") or movie_file.get("relativePath"))
            movie = {"id": raw.get("id"), "title": title, "year": raw.get("year"),
                     "quality": quality.get("name", "Unbekannt"), "size": _number(movie_file.get("size")),
                     "path": str(path or ""), "media_info": media_info,
                     "media_info_sources": media_info_sources, "statuses": {}}
            if release_group := _media_text(movie_file.get("releaseGroup")):
                movie["release_group"] = release_group
            if series:
                movie.update({key: raw[key] for key in
                              ('series_id', 'series_title', 'tvdb_id', 'season', 'episodes', 'sonarr_url')})
                movie['poster_url'] = f"/api/sonarr/posters/{raw['series_id']}"
            else:
                movie.update(radarr_url=movie_url(config, raw), poster_url=f"/api/posters/{raw.get('id')}")
            movies.append(movie)
            try:
                if not path:
                    raise _FileError(f"{service} liefert keinen Dateipfad." if series else "Radarr meldet eine Filmdatei, liefert aber keinen Dateipfad.")
                file = _inspect(path, data_root, (movie_root,))
                if file.st.st_size == 0:
                    raise _FileError("Die Folgendatei ist leer und nicht prüfbar." if series else "Die Radarr-Filmdatei ist leer und nicht prüfbar.")
                if result.get("partial") and file.signature != target_signatures.get(raw['id']):
                    raise _FileError("Die Datei wurde während der Einzelprüfung geändert. Bitte erneut prüfen.")
                movie["size"] = file.st.st_size
            except _FileError as exc:
                for domain in active:
                    movie["statuses"][domain] = _status("unknown", str(exc))
                warn("Mindestens eine Sonarr-Folgendatei ist nicht prüfbar." if series else "Mindestens eine Radarr-Filmdatei ist nicht prüfbar.")
                continue

            movie_digest = None
            movie_hash_error = None
            for domain in active:
                _check_cancel(cancel)
                linked = [entry for entry in by_identity[file.identity] if domain in entry["domains"]]
                # Refresh matched file stats: changed or moved files must never
                # produce a positive based on stale inode evidence.
                stable_linked = []
                unstable = False
                for entry in linked:
                    try:
                        fresh = _inspect(entry["file"].path, data_root, (torrent_root, movie_root))
                        current_movie = _inspect(file.path, data_root, (movie_root,))
                        if fresh.signature == entry["file"].signature and current_movie.signature == file.signature:
                            stable_linked.append(entry)
                        else:
                            unstable = True
                    except _FileError:
                        unstable = True
                if stable_linked:
                    distinct = [entry for entry in stable_linked
                                if entry["file"].path.resolve() != file.path.resolve()
                                and file.st.st_nlink > 1 and entry["file"].st.st_nlink > 1]
                    if release is not None and distinct:
                        # Two torrents can share a display name. Cleanup requires the
                        # exact hash and path. This evidence stays out of stored rows.
                        result["verified_links"].setdefault(movie["id"], set()).update(
                            (entry["hash"], str(entry["file"].path)) for entry in distinct)
                    movie["statuses"][domain] = _status(
                        "linked" if distinct else "shared",
                        "Hardlink zur Torrent-Datei bestätigt." if distinct else f"qBittorrent und {service} verwenden dieselbe Datei.",
                        stable_linked,
                    )
                    continue
                candidates = [entry for entry in by_size[file.st.st_size] if domain in entry["domains"]]
                is_uncertain = (unknown_tracker_assignment or unstable or None in uncertain[domain]
                                or file.st.st_size in uncertain[domain])
                matched = []
                hash_failed = False
                pending = False
                if candidates and not deep:
                    # Previously verified copies remain verified in a quick scan
                    # when every metadata field in their cache key is unchanged.
                    try:
                        cached_movie = _cached_digest(file, store)
                        if cached_movie is None:
                            pending = True
                        else:
                            for entry in candidates:
                                cached_candidate = _cached_digest(entry["file"], store)
                                if cached_candidate is None:
                                    pending = True
                                elif cached_candidate == cached_movie:
                                    matched.append(entry)
                                    break
                    except _FileError:
                        hash_failed = True
                if candidates and deep:
                    def on_bytes(done, total):
                        emit("hash", index, len(library), title, bytes_done=done, bytes_total=total)
                    if movie_digest is None and movie_hash_error is None:
                        try:
                            movie_digest = _hash_file(file, store, cancel, on_bytes)
                        except _FileError as exc:
                            movie_hash_error = str(exc)
                            warn("Mindestens eine SHA-Prüfung konnte nicht sicher abgeschlossen werden.")
                    if movie_hash_error:
                        hash_failed = True
                    else:
                        for entry in candidates:
                            try:
                                digest = _hash_file(entry["file"], store, cancel, on_bytes)
                                if digest == movie_digest:
                                    if (_inspect(file.path, data_root, (movie_root,)).signature != file.signature
                                            or _inspect(entry["file"].path, data_root, (torrent_root, movie_root)).signature != entry["file"].signature):
                                        raise _FileError("Datei wurde während des Vergleichs geändert; Ergebnis verworfen.")
                                    matched.append(entry)
                                    break
                            except _FileError:
                                hash_failed = True
                                warn("Mindestens eine SHA-Prüfung konnte nicht sicher abgeschlossen werden.")
                if matched:
                    # This also guards cached-only quick scans: the movie might
                    # change while the candidate cache entry is being inspected.
                    try:
                        if (_inspect(file.path, data_root, (movie_root,)).signature != file.signature
                                or any(_inspect(entry["file"].path, data_root, (torrent_root, movie_root)).signature
                                       != entry["file"].signature for entry in matched)):
                            raise _FileError("Datei wurde während des Vergleichs geändert.")
                    except _FileError:
                        matched = []
                        hash_failed = True
                if hash_failed or is_uncertain:
                    reason = ("Identische Kopie gefunden; weitere Torrent-/Dateizuordnungen sind nicht vollständig prüfbar."
                              if matched else movie_hash_error or "Torrent-/Dateidaten sind unvollständig oder nicht erreichbar; keine sichere Aussage möglich.")
                    movie["statuses"][domain] = _status("unknown", reason, matched)
                    result["complete"] = False
                elif matched:
                    movie["statuses"][domain] = _status("copy", "Identischer Dateiinhalt durch SHA-256 bestätigt; separate Datei, kein Hardlink.", matched)
                    # The scan stops at the first matching digest. Only one candidate
                    # can prove an unambiguous source. Keep this proof in memory only.
                    if repair_evidence is not None and len(candidates) == 1:
                        source = matched[0]["file"]
                        repair_evidence[(movie["id"], domain)] = (
                            file.signature, str(source.path), source.signature, matched[0]["hash"],
                            movie_digest if deep else cached_movie)
                elif pending:
                    movie["statuses"][domain] = _status("candidate", "Gleiche Dateigröße; Dateiinhalt noch nicht mit SHA-256 geprüft.", candidates)
                else:
                    reason = ("Für diesen Tracker ist kein Torrent in qBittorrent vorhanden." if not tracker_torrents[domain]
                              else "Keine zugehörige identische Torrent-Datei in qBittorrent gefunden.")
                    if release is not None:
                        reason = "Im Nachscan wurde keine passende Torrent-Datei für diesen Tracker gefunden."
                    movie["statuses"][domain] = _status("missing", reason)
        emit("done", len(library), len(library), "Scan abgeschlossen.")
    except _Cancelled:
        result["complete"] = False
        result["cancelled"] = True
        warnings.append("Scan abgebrochen; vorheriges Ergebnis bleibt erhalten.")
    finally:
        result["scanned_at"] = datetime.now(timezone.utc).isoformat()
        for client in (radarr, qbit):
            if client is not None and hasattr(client, "close"):
                client.close()
    return result
