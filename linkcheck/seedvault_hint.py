"""Display-only approximation. Never use these strings as filesystem paths."""

import re
from pathlib import PurePosixPath

from .scanner import _filename_media_info
from .seedvault_paths import VIDEO_EXTENSIONS
from .seedvault_scan_names import _RESOLUTION, _YEAR
from .series_match import _EPISODE


_VIDEO = r'[xh][. ]?26[45]|hevc|avc|av1'
_SOURCE = r'blu[. -]?ray|web[. -]?dl|web[. -]?rip|web|hdtv|dvd|bdrip'


def _one(values):
    choices = set(values)
    return choices.pop() if len(choices) == 1 else ''


def _release(stem):
    # Avoid reading codec names in a movie title, parent folder or release group.
    years = list(_YEAR.finditer(stem.replace('_', ' ')))
    marker = _EPISODE.search(stem) or (years[-1] if years else None)
    tags = stem[marker.end():] if marker else ' '.join(re.findall(r'\[([^\[\]]+)\]', stem))
    group = re.search(r'-([a-z0-9]{2,40})$', stem, re.I)
    release = ''
    if (group and not re.fullmatch(rf'{_VIDEO}|{_SOURCE}|dl|hd|ma|ray|rip|hdr(?:10)?|dv|e?ac3|dts|\d+[pi]', group[1], re.I)
            and re.search(rf'\d{{3,4}}[pi]|{_VIDEO}|dvd|\]', stem[:group.start()], re.I)):
        release = group[1]
        tags = tags.removesuffix(group[0])

    def matches(regex):
        return [s.lower().replace('.', '').replace(' ', '').replace('-', '')
                for s in re.findall(r'(?<![a-z0-9])(?:' + regex + r')(?![a-z0-9])', tags, re.I)]

    video = _one(matches(_VIDEO))
    resolution = _one(value.lower() for value in _RESOLUTION.findall(tags))
    source = _one(matches(_SOURCE))
    source = {'bluray': 'Bluray', 'webrip': 'WEBRip', 'bdrip': 'BDRip'}.get(source, source.upper())
    quality = f'{source or "…"}-{resolution or "…"}' if source or resolution else ''
    info = _filename_media_info('[' + tags + ']')
    hdr = info['dynamic_range'].replace('Dolby Vision', 'DV').replace(' / ', ' ')
    return {'releasegroup': release, 'qualityfull': quality, 'qualitytitle': quality,
            'mediainfovideocodec': video, 'mediainfovideodynamicrangetype': hdr,
            'mediainfoaudiocodec': info['audio_codec'], 'mediainfoaudiochannels': info['audio_channels']}


def suggestion(title, video, pattern):
    """Render the common Arr tokens whose values we know before the library scan."""
    source = PurePosixPath(video['source'].replace('\\', '/'))
    stem = source.stem
    name = title.get('title') or '…'
    year = str(title.get('year') or video.get('year') or '…')
    episodes = video.get('episodes') or []
    names = video.get('episode_titles') or []
    episode = ' + '.join(names) if len(names) == len(episodes) and all(names) else ''
    kind = 'series' if title['library'] == 'sonarr' else 'movie'
    tokens = _release(stem)
    tokens.update({'originalfilename': stem, 'releaseyear': year, 'year': year,
                   'episodetitle': episode, 'episodecleantitle': episode})
    for key in ('title', 'cleantitle'):
        tokens[kind + key] = name
        tokens[kind + key + 'year'] = f'{name} ({year})'

    def token(match):
        # Arr permits delimiters inside a token, e.g. {[Quality Full]} or {-Release Group}.
        before, body, after = match.groups()
        field, _, spec = body.partition(':')
        key = re.sub(r'[ ._-]', '', field.casefold())
        value = tokens.get(key) if not spec else None
        if key in ('season', 'episode') and spec in ('', '0', '00', '000', '0000'):
            numbers = [video.get('season')] if key == 'season' else episodes
            if all(type(n) is int and n >= 0 for n in numbers):
                value = 'E'.join(str(n).zfill(len(spec)) for n in numbers)
        for separator in '._-':
            if value and separator in field:
                value = value.replace(' ', separator)
                break
        return before + (value or '…') + after

    result = re.sub(r'\{([^\w{}]*?)([a-zA-Z0-9][^{}]*?)([^\w{}]*)\}', token, pattern or '…')
    result = re.sub(r'[\\/:*?"<>|\x00-\x1f]', ' ', result).strip(' .')
    if PurePosixPath(result).suffix.casefold() in VIDEO_EXTENSIONS:
        result = PurePosixPath(result).stem
    return (result or '…') + source.suffix
