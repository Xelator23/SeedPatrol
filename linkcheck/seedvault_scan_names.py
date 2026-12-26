"""Conservative title and episode hints. These never prove file identity."""

import re
import unicodedata
from hashlib import sha256
from pathlib import PurePosixPath

from .clients import ClientError
from .scanner import _filename_media_info
from .seedvault_paths import VIDEO_EXTENSIONS
from .series_match import _EPISODE, _SEASON, _scope_hint


_YEAR = re.compile(r'(?<!\w)((?:18|19|20)\d{2})(?!\w)')
_DBID = re.compile(r'(?<![a-z0-9])(tmdb|tvdb)(?:id)?[ =:_-]+(\d{1,10})(?![a-z0-9])', re.I)
_RESOLUTION = re.compile(r'(?<![0-9])(?:4320|2160|1080|720|576|480)[pi](?![a-z0-9])', re.I)
_UHD = re.compile(r'(?<![a-z0-9])(?:4k|uhd|ultra[ ._-]?hd)(?![a-z0-9]|[ ._-]*remaster)', re.I)
_TECH = re.compile(r'(?<!\w)(?:GERMAN|MULTI|DL|UHD|Blu[ .-]?ray|WEB[ .-]?DL|WEBRIP|'
                   r'DVDRIP|HEVC|[hx]26[45]|(?:4320|2160|1080|720|576|480)[pi])(?!\w)', re.I)
_SCENE_TAG = re.compile(r'(?<![a-z0-9])(?:\d{2,4}[pi]|[hx]26[45]|hevc|web[ .-]?(?:dl|rip)|hdtv)(?![a-z0-9])', re.I)
_GROUP_PREFIX = re.compile(r'^([a-z0-9]{2,24})-', re.I)
_SERIES_GROUP_PREFIX = re.compile(r'^([a-z0-9]{2,24})([-._])', re.I)
_GROUP_SUFFIX = re.compile(r'-([a-z0-9]{2,24})(?:\.(?:mkv|mp4))?\Z', re.I)
_SCENE_DIGITS = str.maketrans('013457', 'oieast')
_SCENE_CODEC = re.compile(r'(?<![a-z0-9])x26[45](?![a-z0-9])')
_ARTICLES = {'a', 'an', 'the', 'der', 'die', 'das', 'ein', 'eine'}
_LEADING_ARTICLES = _ARTICLES | {'el', 'la', 'los', 'las', 'le', 'les', 'il', 'lo', 'gli'}
_OMITTED = _ARTICLES | {'des', 'dein', 'in', 'im', 'und'}
_UMLAUTS = {'ae': 'ä', 'oe': 'ö', 'ue': 'ü'}
SPELLED = str.maketrans({char: pair for pair, char in _UMLAUTS.items()})


def normalized(title):
    return ''.join(c for c in unicodedata.normalize('NFKC', title).casefold() if c.isalnum())


def umlaut_key(title):
    """Compare full titles across German umlaut spellings, never choose between remakes."""
    return normalized(title).translate(SPELLED)


def german_query(title):
    """A search hint only. Compare results with the unmodified release title."""
    def umlaut(match):
        pair = match[0]
        char = _UMLAUTS[pair.lower()]
        return char.upper() if pair[0].isupper() else char

    return re.sub('ae|oe|(?<![aeiou])ue', umlaut, title, flags=re.I | re.ASCII)


def catalog_titles(row):
    yield row['title']
    yield row.get('originalTitle')
    aliases = row.get('alternateTitles')
    if isinstance(aliases, list):
        for alias in aliases:
            yield alias.get('title') if isinstance(alias, dict) else alias


def localized_titles(row):
    yield from catalog_titles(row)
    translations = row.get('translations')
    if isinstance(translations, list):
        for translation in translations:
            if isinstance(translation, dict):
                yield translation.get('title')


def movie_title_variants(item):
    """Three possible language titles, never a split at a single subtitle or word hyphen."""
    if (item.get('library') != 'radarr' or item.get('external_id') or not item.get('year')
            or not isinstance(item.get('title'), str)):
        return ()
    parts = re.split(r'\s+[-–—]\s+', item['title'])
    if len(parts) != 3 or len({umlaut_key(part) for part in parts}) != 3:
        return ()
    if any(re.match(r'(?:episode|teil|part|kapitel|chapter|film|movie)\s+(?:\d+|[ivxl]+)\b', part, re.I)
           for part in parts):
        return ()
    if any(len(normalized(part)) < 5 or not any(c.isalpha() for c in part)
           or _SCENE_TAG.search(part) or _YEAR.search(part) for part in parts):
        return ()
    return tuple(parts)


def release_resolution(relative, label):
    """Prefer the actual file over a shared pack label. A 4K master can be released at 1080p."""
    names = (*reversed(PurePosixPath(relative).parts), label)
    for name in names:
        tags = {tag.lower() for tag in _RESOLUTION.findall(name)}
        if tags:
            return tags.pop() if len(tags) == 1 else ''
    return '2160p' if any(_UHD.search(name) for name in names) else ''


def release_range(item):
    """Only show explicit release tags. The library version may be a different encode."""
    for name in (PurePosixPath(item['relative_path']).name, item['torrent']):
        if not re.search(r'dv|dolby|hdr|hlg', name, re.I):
            continue
        marker = _EPISODE.search(name) or _SEASON.search(name)
        if marker:
            # The shared parser also recognizes bracketed tags on releases with no year.
            name = '[' + name[marker.end():].strip(' .-') + ']'
        value = _filename_media_info(name)['dynamic_range']
        if value:
            return value
    return ''


def _title(name):
    name = re.sub(r'\.(?:mkv|mp4)$', '', name, flags=re.I).replace('_', ' ')
    markers = [m.start() for m in (_EPISODE.search(name), _SEASON.search(name), _DBID.search(name)) if m]
    prefix = name[:min(markers)] if markers else name
    # In "1917.2019" the first number is the title, not a release year.
    years = [m for m in _YEAR.finditer(prefix) if normalized(prefix[:m.start()])]
    year = int(years[-1].group()) if years else None
    if years:
        prefix = prefix[:years[-1].start()]
    elif not markers:
        tech = _TECH.search(prefix)
        if not tech:
            return '', None
        prefix = prefix[:tech.start()]
    return ' '.join(prefix.replace('.', ' ').strip(' -([{').split()), year


def _matches_movie_stem(stem, title, *, allow_short):
    """Only expand shortened stems at word boundaries in a confirmed release."""
    key = normalized(stem)
    if not key:
        return False
    if normalized(title) == key:
        return True
    words = title.split()
    if allow_short and len(words) >= 3 and len(key) >= 6 and key.isalpha():
        # Some groups keep only the main word, others take two letters per word.
        if key == normalized(words[0]) or key == ''.join(normalized(word)[:2] for word in words):
            return True
        # A long title may stop before a conjunction and add a leading article.
        head = stem.casefold().split()
        if head and head[0] in _ARTICLES and head[0] != words[0].casefold():
            head = head[1:]
        if (4 <= len(head) < len(words) and len(''.join(head)) >= 15
                and words[len(head)].casefold() in {'und', 'and', 'oder', 'or'}
                and head == [word.casefold() for word in words[:len(head)]]):
            return True
    if sum(word.casefold() not in _ARTICLES for word in words) < 2:
        return False
    return any(word.casefold() in _ARTICLES and normalized(''.join(words[:i] + words[i + 1:])) == key
               for i, word in enumerate(words))


def _abbreviable_words(title):
    words = [normalized(word) for word in title.split()]
    # A short name must not hide a sequel number or a multipart title.
    if any(not w.isalpha() or w in {'teil', 'part'} or re.fullmatch(r'[ivx]+', w) for w in words):
        return []
    return words


def _compact_stem(stem, title, release, file_year, *, exact_group):
    """Recognize word-based scene abbreviations only in a verified single-video release."""
    words = _abbreviable_words(title)
    if len(words) < 2:
        return False
    if re.search(r'\bwidescreen\b', release, re.I):
        stem = re.sub(r'-ws$', '', stem, flags=re.I)
    key = normalized(stem)
    if len(key) < 5 or not key.isalpha() or key in _OMITTED:
        return False
    if len(words) == 2:
        return exact_group and words[0] in _LEADING_ARTICLES and key == words[1]
    # A shortened group name needs both full boundary words from the torrent.
    # Weaker abbreviations below still require the complete release group.
    if (len(words[0]) >= 4 and len(words[-1]) >= 4 and words[0] not in _OMITTED and words[-1] not in _OMITTED
            and stem.casefold().replace('-', ' ').split() == [words[0], words[-1]]):
        return True
    if not exact_group:
        return False
    # One intact boundary word. A short first word needs the video's own year.
    if key == words[-1] or (file_year and key == words[0]):
        return True
    # Groups omit connecting words, shorten "seine" to "s", or take the
    # first three letters of each word except the last one.
    parts = ['s' if w == 'seine' else w for w in words if w not in _OMITTED]
    return len(parts) >= 2 and key in {''.join(parts), ''.join(w[:3] for w in parts[:-1]) + parts[-1]}


def _same_resolution(filename, release, *, allow_missing=False):
    resolutions = {r.casefold() for r in _RESOLUTION.findall(filename)}
    expected = {r.casefold() for r in _RESOLUTION.findall(release)}
    if len(expected) != 1:
        return False
    if allow_missing and not resolutions:
        return not _UHD.search(filename)
    return resolutions == expected


def _short_group_stem(stem, title, file_year, release_year):
    """Require recognizable title words in addition to the three-letter group code."""
    words = _abbreviable_words(title)
    if len(words) < 2:
        return False
    key = normalized(stem)
    # Some filenames append the year directly to the last word. Only strip
    # the year already present in the torrent, never infer it from digits.
    attached_year = key.endswith(str(release_year))
    if attached_year:
        key = key[:-4]
    if len(key) < 5 or not key.isalpha() or key in _OMITTED:
        return False
    if len(words) == 2:
        return words[0] in _LEADING_ARTICLES and key == words[1]
    # An intact main title before an article introducing a subtitle.
    head = stem.casefold().split()
    if (2 <= len(head) < len(words) - 1 and len(key) >= 8 and head == words[:len(head)]
            and words[len(head)] in _ARTICLES and sum(w not in _OMITTED for w in head) >= 2):
        return True
    # Joined words with a missing connector need independent year evidence.
    # Compare simplified umlauts locally, keeping the torrent's spelling.
    if ((file_year or attached_year) and len(words) == 3 and words[1] in {'und', 'and', 'nach'}
            and min(len(words[0]), len(words[2])) >= 4):
        joined = words[0] + words[2]
        return key in {joined, re.sub(r'([aou])e', r'\1', umlaut_key(joined))}
    return False


def _single_release_matches(filename, prefix, stem, file_year, release, group, title, release_year):
    # Groups use their first three letters or the first two plus the last.
    folded = group.casefold()
    if (len(prefix) == 3 and prefix not in _ARTICLES and len(folded) > 3
            and prefix in {folded[:3], folded[:2] + folded[-1]}
            and _short_group_stem(stem, title, file_year, release_year)):
        # A dated file can omit its resolution. Never use a conflicting one.
        if _same_resolution(filename, release, allow_missing=bool(file_year)):
            return True
        if _RESOLUTION.search(release) and (_RESOLUTION.search(filename) or _UHD.search(filename)):
            raise ClientError('Widersprüchliche Auflösungen in Datei und Torrent.')
        return False
    if not _same_resolution(filename, release):
        return False
    exact_group = folded == prefix
    if exact_group or (len(prefix) >= 4 and prefix not in _ARTICLES and folded.startswith(prefix)):
        if _compact_stem(stem, title, release, file_year, exact_group=exact_group):
            return True
    # A two-letter abbreviation must match the group's initials and the
    # complete title. A shared prefix alone is too weak.
    initials = ''.join(c for c in group if c.isupper()).casefold()
    return group[0].isupper() and prefix == initials and normalized(stem) == normalized(title)


def _movie_title(filename, hints, single_release):
    """Only treat GROUP- as a prefix if the release confirms both group and title."""
    file_title, year = hints[filename]
    # A single group letter is weak evidence. Require every title initial,
    # including articles, plus a dated single release at the same resolution.
    initials = re.fullmatch(r'([a-z])-([a-z]{4,})', file_title.casefold())
    if initials and single_release:
        title, release_year = hints[single_release]
        suffix = _GROUP_SUFFIX.search(single_release)
        if (release_year and suffix and suffix[1][0].casefold() == initials[1]
                and _same_resolution(filename, single_release)
                and ''.join(word[0] for word in _abbreviable_words(title)) == initials[2]):
            return title, year
    group = _GROUP_PREFIX.match(filename.replace('_', '-', 1))
    if group:
        stem = file_title[group.end():]
        prefix = group[1].casefold()
        candidates = {}
        for name, (title, release_year) in hints.items():
            if name == filename or '/' in name or '\\' in name:
                continue
            suffix = _GROUP_SUFFIX.search(name)
            if not suffix:
                continue
            release_group = suffix[1].casefold()
            scene_release = bool(_SCENE_TAG.search(name))
            if name == single_release and release_year and _single_release_matches(
                    filename, prefix, stem, year, name, suffix[1], title, release_year):
                candidates.setdefault(normalized(title), title)
                continue
            if release_group != prefix and not (
                    scene_release and len(prefix) >= 3 and prefix not in _ARTICLES and release_group.startswith(prefix)):
                continue
            allow_short = scene_release and year is None and bool(_SCENE_TAG.search(filename))
            if _matches_movie_stem(stem, title, allow_short=allow_short):
                candidates.setdefault(normalized(title), title)
        if len(candidates) > 1:
            raise ClientError('Widersprüchliche Filmtitel in den Release-Namen.')
        if candidates:
            # Keep the file year so a conflicting release year is still detected.
            return next(iter(candidates.values())), year
    if file_title.islower():
        # The release folder often keeps the casing lost in a lower-case filename.
        for name, (title, _) in hints.items():
            if ('/' not in name and '\\' not in name and _SCENE_TAG.search(name)
                    and title.casefold() == file_title.casefold() and not title.islower() and not title.isupper()):
                return title, year
    return file_title, year


def _movie_label(name, year):
    # Some releases place the language between the title and year.
    return re.sub(r'\s+German(?:\s+DL)?$', '', name, flags=re.I) if year else name


def _compact_group(prefix, group):
    return (len(prefix) >= 3 and prefix not in _ARTICLES and group.startswith(prefix[0])
            and group.endswith(prefix[-1]) and prefix[1:-1] in group[1:-1])


def _scene_lookup(filename, file_title, release, release_hint):
    """Require independent filename evidence before asking Radarr to confirm a single release."""
    prefix = _GROUP_PREFIX.match(file_title)
    suffix = _GROUP_SUFFIX.search(release)
    if not prefix or not suffix or filename == release or '/' in release or '\\' in release:
        return None
    code, group = prefix[1].casefold(), suffix[1].casefold()
    name, year = release_hint
    if code in _ARTICLES or len(code) < 3 or _SCENE_TAG.search(name):
        return None
    stem = file_title[prefix.end():].casefold()
    key = normalized(stem)
    if not _same_resolution(filename, release):
        # Older DVD releases can omit the resolution on both sides. Require the
        # same codec and a long, encoded final word, including its genitive form.
        text = f'{filename} {release}'
        if not year or code != group or _RESOLUTION.search(text) or _UHD.search(text):
            return None
        # Only strip a language before the year if the filename independently
        # confirms the preceding title word. "German" can itself end a title.
        name = _movie_label(name, year)
        words = _abbreviable_words(name)
        tags = set(_SCENE_CODEC.findall(filename.casefold()))
        decoded = key.translate(_SCENE_DIGITS)
        if (words and len(tags) == 1 and tags == set(_SCENE_CODEC.findall(release.casefold()))
                and decoded != key and len(decoded) >= 9 and decoded.isalpha()
                and (words[-1] == decoded or words[-2:] == ['des', decoded + 's'])):
            return name, year
        return None
    words = _abbreviable_words(name)
    if not words:
        return None
    if not year:
        if len(key) >= 6 and key == normalized(name) and (code == group or _compact_group(code, group)):
            return name, None
        # A long main word may precede a subtitle, with a shortened group prefix.
        if (len(words) >= 3 and len(key) >= 8 and key == words[0]
                and (code == group or (len(code) == 3 and group.startswith(code)))):
            return name, None
    elif code == group:
        # A source tag is removable only when it also occurs after the release year.
        if (stem.endswith('-web') and normalized(stem[:-4]) == normalized(name)
                and re.search(r'(?<!\w)web(?!\w)', release[:suffix.start()].rsplit(str(year), 1)[-1], re.I)):
            return name, year
        if (len(words) >= 3 and len(words[0]) >= 6
                and key == words[0] + ''.join(w[0] for w in words[1:]) + str(year)):
            return name, year
    return None


def _movie_cover_hint(filename, hints, single_release):
    """These weaker patterns may supply artwork only."""
    title = hints[filename][0]
    group = _GROUP_PREFIX.match(title)
    if not group or not _SCENE_TAG.search(filename):
        return title, None
    prefix = group[1].casefold()
    word = normalized(title[group.end():])
    decoded = word.translate(_SCENE_DIGITS)
    candidates = set()
    for release, (name, year) in hints.items():
        if release == filename or '/' in release or '\\' in release or not _SCENE_TAG.search(release):
            continue
        suffix = _GROUP_SUFFIX.search(release)
        if not suffix:
            continue
        group_name = suffix[1].casefold()
        name = _movie_label(name, year)
        if (release == single_release and prefix == group_name and _same_resolution(filename, release)
                and not re.search(r'\b(?:teil|part|[ivx]+|\d+)\b', name, re.I)):
            # We can show the client title even for an unfamiliar scene stem.
            # This path only supplies artwork, never a library or transfer ID.
            return name, year
        if (decoded != word and len(decoded) >= 9 and decoded.isalpha() and prefix == group_name
                and {decoded, decoded + 's'}.intersection(map(normalized, name.split()))):
            candidates.add((name, year))
        # A compact group signature needs the entire title as corroboration.
        elif len(word) >= 6 and word == normalized(name) and _compact_group(prefix, group_name):
            candidates.add((name, year))
    return candidates.pop() if len(candidates) == 1 else (title, None)


def _series_title(path, hints):
    """Expand a scene abbreviation only from an unambiguous season or episode release."""
    file_title, _ = hints[path.name]
    key = normalized(file_title)
    # Read the original separator before _title turns dots and underscores into spaces.
    group = _SERIES_GROUP_PREFIX.match(path.name)
    abbreviated = bool(_SCENE_TAG.search(file_title))
    candidates = {}
    for name, (title, year) in hints.items():
        if name == path.name or '/' in name or '\\' in name:
            continue
        candidate = normalized(title)
        if not candidate or candidate == key or _SCENE_TAG.search(title):
            continue
        if not (_SEASON.search(name) or _EPISODE.search(name)):
            continue
        words = title.split()
        suffix = _GROUP_SUFFIX.search(name)
        same_group = group and suffix and suffix[1].casefold() == group[1].casefold()
        if same_group and group[2] != '-':
            # A dot may just separate ordinary title words. One word only
            # suffices when it is a distinct name before a conjunction.
            short = file_title[group.end():].casefold().split()
            full = title.casefold().split()
            first_name = (len(short) == 1 and len(short[0]) >= 5 and short[0].isalpha()
                          and len(full) >= 3 and full[1] in {'und', 'and', '&'})
            same_group = short == full or ((len(short) >= 2 or first_name) and short == full[:len(short)])
        initials = len(words) > 1 and key == normalized(''.join(word[0] for word in words))
        if same_group or initials:
            abbreviated = True
        candidates.setdefault(candidate, (title, year))
    if not abbreviated or not candidates:
        return hints[path.name]
    if len(candidates) != 1:
        raise ClientError('Widersprüchliche Serientitel in den Release-Namen.')
    return next(iter(candidates.values()))


def _torrent_title(path, label, hints, *, series, single_video):
    """Prefer the client release name when the video belongs to that title."""
    title, year = hints[label]
    if not normalized(title) or '/' in label or '\\' in label or _SCENE_TAG.search(title):
        return None
    if series:
        if not (_SEASON.search(label) or _EPISODE.search(label)):
            return None
        if label not in path.parts:
            _scope_hint(PurePosixPath(label, *path.parts), None)
    elif not single_video:
        return None
    # Check the resolved file title, or the nearest named folder for bare
    # filenames like E01.mp4. A renamed torrent must not override a clear title.
    for part in reversed(path.parts):
        other, _ = hints[part]
        if normalized(other):
            if normalized(other) != normalized(title):
                return None
            break
    return title, year


def release(item, *, single_video=False):
    """Return a live Radarr query and whether both names support reviewing a subtitle."""
    path = PurePosixPath(item['relative_path'])
    label = item['torrent']
    text = f'{path} {label}'
    ids = {(db.lower(), int(value)) for db, value in _DBID.findall(text)}
    if len(ids) > 1:
        raise ClientError('Widersprüchliche TMDB- oder TVDB-Kennungen.')
    db, external = next(iter(ids), ('', None))
    if external is not None and not 0 < external <= 2147483647:
        raise ClientError('Ungültige Titelkennung.')

    if (not single_video and label not in path.parts and _EPISODE.search(label)
            and PurePosixPath(label).suffix.casefold() in VIDEO_EXTENSIONS):
        # A pack named after its first episode still provides ID evidence,
        # but that filename's episode number cannot constrain the other files.
        label = ''
    _, season, numbers = _scope_hint(path, None)
    if season is None or numbers is None:
        # Some clients expose just "E03.mkv" for an outer "Show.S02" torrent.
        if label and '/' not in label and label not in path.parts:
            _, season, numbers = _scope_hint(PurePosixPath(label, *path.parts), None)
    series = season is not None or numbers or db == 'tvdb'
    if series and (season is None or not numbers or db == 'tmdb'):
        raise ClientError('Staffel und Folgen sind nicht eindeutig erkennbar.')

    hints = {name: _title(name) for name in (label, *reversed(path.parts))}
    if series:
        if normalized(hints[path.name][0]):
            file_year = hints[path.name][1]
            show, _ = _series_title(path, hints)
            hints[path.name] = show, file_year
    else:
        # A collection or a renamed torrent cannot lend its title to short filenames.
        root_matches = len(path.parts) == 2 and path.parent.name.casefold() == label.casefold()
        single_release = label if single_video and (len(path.parts) == 1 or root_matches) else None
        original_title = hints[path.name][0]
        hints[path.name] = _movie_title(path.name, hints, single_release)
        if not single_video and not normalized(hints[path.name][0]):
            raise ClientError('Der Filmtitel ist für diese Datei im Torrent nicht eindeutig.')
    preferred = _torrent_title(path, label, hints, series=series, single_video=single_video)
    titles = [hints[name] for name in (*reversed(path.parts), label) if normalized(hints[name][0])]
    if not titles and series:
        # A plain enclosing title is enough with a separate Season 01/E02.
        for folder in reversed(path.parts[:-1]):
            if not (_SEASON.search(folder) or _EPISODE.search(folder) or _TECH.search(folder)):
                plain = ' '.join(folder.replace('.', ' ').replace('_', ' ').split())
                if normalized(plain):
                    titles.append((plain, None))
                    break
    if not titles:
        raise ClientError('Kein eindeutiger Titel in Datei, Ordner oder Torrent.')
    title, year = preferred or titles[0]
    # Only borrow a year from releases referring to the chosen title.
    years = {y for name, y in titles if y and normalized(name) == normalized(title)}
    if len(years) > 1:
        raise ClientError('Widersprüchliche Jahresangaben für diesen Titel.')
    if not series and re.search(r'(?<![a-z0-9])(?:cd|disc|disk)[ ._-]*\d{1,2}(?![a-z0-9])', str(path), re.I):
        raise ClientError('Möglicher Teil eines auf mehrere Dateien verteilten Films.')
    year = next(iter(years), year)
    if not series and not year and not external:
        # Keep the display-only hint unless a separate catalog lookup succeeds.
        # For abbreviations, require a matching release folder as well as the editable client label.
        scene = None
        if single_video and root_matches:
            scene = _scene_lookup(path.name, original_title, label, hints[label])
        hint_title, hint_year = scene or _movie_cover_hint(path.name, hints, single_release)
        if scene or not preferred:
            title = hint_title or title
        if item.get('id') and len(normalized(title)) > 2 and not _SCENE_TAG.search(title):
            # A corrected title must not reuse a cached miss for the old filename.
            identity = title.casefold() + (f':{hint_year}' if hint_year else '')
            hint = sha256(identity.encode()).hexdigest()
            item.update(title=title, year=hint_year, library='radarr', cover_key='radarr:hint:' + hint)
            if scene:
                return title, False
            if hint_year:
                raise ClientError('Titel und Jahr sind nur Hinweise für das Cover. Die Videodatei ist nicht sicher zugeordnet.')
            # Otherwise both full titles must agree independently of any artwork suggestion.
            if single_release and preferred and normalized(original_title) == normalized(title):
                resolutions = {release_resolution(name, '') for name in (path.name, label)}
                if len(resolutions - {''}) > 1:
                    raise ClientError('Widersprüchliche Auflösungen in Datei und Torrent.')
                return title, True
        raise ClientError('Film ohne eindeutiges Erscheinungsjahr oder TMDB-Kennung.')
    item.update(library='sonarr' if series else 'radarr', external_id=external,
                title=title, year=year, season=season, episodes=sorted(numbers or []))
