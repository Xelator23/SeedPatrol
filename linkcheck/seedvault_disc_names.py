"""Display hints for disc roots. These never identify transferable media."""

from hashlib import sha256
from pathlib import PurePosixPath
import re

from .seedvault_scan_names import _DBID, _title, normalized
from .series_match import _EPISODE, _SEASON, _SEASON_RANGE


_NUMBER = re.compile(r'(?<!\w)(?:disc|disk|cd|d|dvd(?![ .-]?[59]\b))[ .-]*0?([1-9]\d?)(?!\w)', re.I)
_SEASON_DISC = re.compile(r'(?<!\w)(s\d{1,4})(d(?:isc|isk)?\d{1,2})(?!\w)', re.I)
_FORMAT = re.compile(
    r'(?<!\w)(?:bdmv|video[ .-]?ts|iso|bd[ .-]?(?:25|50|66|100)|dvd[ .-]?[59]?|blu[ .-]?ray|'
    r'ultra[ .-]?hd|uhd|4k|complete|full[ .-]?disc|german|multi|dl|pal|ntsc|remux|'
    r'(?:2160|1080|720|576|480)[pi])(?!\w)', re.I)
_SET = re.compile(r'\b(?:collection|kollektion|sammlung|box[ .-]?set|trilog(?:y|ie)|anthology)\b', re.I)
_GENERIC = re.compile(r'(?:disc|disk|cd|dvd|bd|data|image|main|mixed|unknown|untitled|release|'
                      r'collection|boxset|extras?|bonus|sample|vol(?:ume)?)\d*', re.I)
_UNSAFE = re.compile(r'[/\\\x00-\x1f\x7f\ud800-\udfff]')


def _candidate(name):
    """Keep the original title case and remove disc tags on either side of the year."""
    title, year = _title(_SEASON_RANGE.sub(r'S\1', name))
    if not title:
        if _SEASON.search(name) or _EPISODE.search(name) or _DBID.search(name) or _SEASON_RANGE.search(name):
            return '', None
        title = name.replace('.', ' ')
    title = _NUMBER.split(title, 1)[0]
    if year:
        # A word such as "German" in the middle of a film title is meaningful.
        title = re.sub(r'(?:[ .-]+(?:german|dl|complete|uhd|blu[ .-]?ray))+$', '', title, flags=re.I)
    else:
        title = _FORMAT.split(title, 1)[0]
    title = title.strip(' .-([{')
    key = normalized(title)
    if not key or _GENERIC.fullmatch(key) or _FORMAT.fullmatch(title) or key.isdecimal() and len(key) < 3:
        return '', None
    return ' '.join(title.split()), year


def _rank(candidate):
    title, year, name = candidate
    return (not _SET.search(title), bool(year or _DBID.search(name)),
            bool(_SEASON.search(name) or _EPISODE.search(name)))


def disc_identity(relative: PurePosixPath, label: str) -> dict:
    """Prefer a descriptive client name. A dated child release can identify a film in a set."""
    if relative.is_absolute() or '..' in relative.parts:
        return {}
    parts = relative.parts if relative.suffix.casefold() == '.iso' else relative.parts[:-1]
    candidates = []
    season = number = None
    # Take the physical disc number from the innermost folder before looking at the set name.
    for part in (*reversed(parts), label):
        if len(part) > 512 or _UNSAFE.search(part):
            continue
        name = re.sub(r'\.iso$', '', part, flags=re.I).replace('_', ' ')
        name = _SEASON_DISC.sub(r'\1 \2', name)
        if number is None and (disc := _NUMBER.search(name)):
            number = int(disc[1])
        if season is None and not _SEASON_RANGE.search(name):
            if match := _SEASON.search(name):
                season = int(match[1])
            elif (episode := _EPISODE.search(name)) and (episode[1] or episode[2]):
                season = int(episode[1] or episode[2])
        title, year = _candidate(name)
        if title:
            # Break ties in favor of the client release, then the innermost folder.
            if part == label:
                candidates.insert(0, (title, year, name))
            else:
                candidates.append((title, year, name))
    if not candidates:
        return {}
    title, _, _ = max(candidates, key=_rank)
    related = [(year, name) for other, year, name in candidates if normalized(other) == normalized(title)]
    years = {year for year, _ in related if year}
    ids = {(db.lower(), int(value)) for _, name in related for db, value in _DBID.findall(name)}
    if len(ids) > 1 or len(years) > 1:
        return {}
    year = next(iter(years), None)
    db, external = next(iter(ids), ('', None))
    if external is not None and not 0 < external <= 2147483647:
        return {}
    series = season is not None or db == 'tvdb' or any(_SEASON_RANGE.search(n) for _, n in related)
    if series and db == 'tmdb':
        return {}
    library = 'sonarr' if series else 'radarr'
    digest = sha256(f'{title.casefold()}\0{year}\0{external}'.encode()).hexdigest()
    result = dict(title=title, year=year, library=library, season=season, external_id=external,
                  cover_key=f'disc:{library}:{digest}')
    if number is not None:
        result['disc_number'] = number
    return result
