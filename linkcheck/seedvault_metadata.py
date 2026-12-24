"""Read-only SeedVault catalog matches. A poster never proves file identity."""

import re
import unicodedata

from .clients import ClientError
from .seedvault_arr import catalog_matches, catalog_rows, exact_matches, identifier, lookup_movie_variants
from .seedvault_artwork import poster_url
from .seedvault_scan_names import SPELLED, german_query, localized_titles, movie_title_variants, normalized


_SUBTITLE = re.compile(r'\s+[-–—]\s+|:\s+')
_CONTROL = re.compile(r'[\x00-\x1f\x7f\ud800-\udfff]')
_FILM_NUMBER = re.compile(r'\b(?:(?:film|movie)\s*#?\s*(\d{1,3})|(\d{1,3})\.?\s+(?:film|movie))\b', re.I)
_ARTICLE = re.compile(r'^(?:Der|Die|Das)\s+', re.I)
_MAX_REQUESTS = 3


def _spellings(title):
    """Display only. Do not fold these forms into inventory keys or import checks."""
    title = unicodedata.normalize('NFC', title).casefold()
    title = re.sub(r'\b(?:und|and)\b|&', ' und ', title)
    return {''.join(c for c in unicodedata.normalize('NFKD', text) if c.isalnum())
            for text in (title, title.translate(SPELLED))} - {''}


def _main_title(title):
    main = _SUBTITLE.split(title, maxsplit=1)[0].strip()
    return main if main != title and len(normalized(main)) >= 8 else ''


def _numbered_movie(title):
    """Split a franchise label such as 'Film 08' from a distinctive subtitle."""
    number = _FILM_NUMBER.search(title)
    if number:
        prefix = title[:number.start()].strip(' .:-–—')
        subtitle = title[number.end():].strip(' .:-–—')
        if len(normalized(prefix)) >= 5 and len(normalized(subtitle)) >= 10:
            return prefix, int(number[1] or number[2]), subtitle


def _movie_variant(title, name):
    # Display only, with an exact release year. Keep both the franchise and
    # subtitle, and reject a different film number even if the rest matches.
    film = _numbered_movie(title)
    if film:
        prefix, number, subtitle = film
        other = _numbered_movie(name)
        if other:
            if other[1] != number:
                return False
            name = other[0] + ' ' + other[2]
        return bool(_spellings(prefix + ' ' + subtitle) & _spellings(name))
    for longer, shorter in ((title, name), (name, title)):
        base = _ARTICLE.sub('', longer)
        if base != longer and len(normalized(base)) >= 10 and _spellings(base) & _spellings(shorter):
            return True
    return False


def _requested_seasons(item):
    requested = item.get('cover_seasons') or [item.get('season')]
    return {n for n in requested if identifier(n)}


def _season_evidence(row, item):
    """True for confirmed seasons, False for a contradiction, None for missing data."""
    required = _requested_seasons(item)
    seasons = row.get('seasons')
    if not required or not isinstance(seasons, list):
        return None
    available = {s['seasonNumber'] for s in seasons if isinstance(s, dict) and identifier(s.get('seasonNumber'))}
    return required <= available if available else None


def _poster(row, item):
    url = poster_url(row)
    if url or item['library'] != 'sonarr' or not isinstance(row.get('seasons'), list):
        return url
    requested = _requested_seasons(item)
    # A season-specific fallback must not represent several seasons.
    if len(requested) == 1:
        for season in row['seasons']:
            if (isinstance(season, dict) and identifier(season.get('seasonNumber'))
                    and season['seasonNumber'] in requested):
                return poster_url(season)
    return ''


def _series_prefix(title):
    """A search term, never sufficient on its own to identify a series."""
    if main := _main_title(title):
        return main
    words = title.split()
    if len(words) < 4:
        return ''
    if len(words[0]) >= 7 and words[1].casefold() in ('mein', 'meine', 'dein', 'deine'):
        return words[0]
    return ' '.join(words[:3])


def _series_variant(title, name):
    # A possessive studio name, or the same pair of hosts with different
    # localized subtitles. Both still require explicit matching seasons.
    prefix = _series_prefix(title)
    if len(normalized(prefix)) >= 7 and _spellings(prefix) & (_spellings(name) | _spellings(_main_title(name))):
        return True
    if len(title.split()) >= 2 and len(normalized(title)) >= 8:
        base = re.sub(r"^\w+['’]s\s+", '', name, flags=re.I)
        if base != name and _spellings(base) & _spellings(title):
            return True
    parts = prefix.split()
    other = name.split()
    return (len(parts) == 3 and parts[1].casefold() in ('und', 'and', '&')
            and len(normalized(prefix)) >= 10 and len(other) > 3
            and bool(_spellings(prefix) & _spellings(' '.join(other[:3]))))


def _artwork_matches(rows, item):
    """A full spelling/translation match outranks a series with a localized subtitle."""
    keys = _spellings(item['title'])
    series = item['library'] == 'sonarr'
    main = _spellings(_main_title(item['title'])) if series else set()
    full, near_year, shorter = {}, {}, {}
    for key, row in rows:
        year = row.get('year')
        season = _season_evidence(row, item) if series else None
        if season is False:
            continue
        different = item.get('year') and year != item['year'] and (series or row.get('secondaryYear') != item['year'])
        if different and not (season and identifier(year) and abs(year - item['year']) == 1):
            continue
        for name in localized_titles(row):
            if not isinstance(name, str) or len(name) > 512 or _CONTROL.search(name):
                continue
            name = name.strip()
            if identifier(year):
                name = name.removesuffix(f' ({year})')
            variants = _spellings(name)
            if keys & variants:
                # Prefer the spelling that actually matched, e.g. a German translation.
                bucket = near_year if different else full
                bucket[key] = dict(row, title=name)
                break
            if different:
                continue
            if series:
                supported = main & variants or season and _series_variant(item['title'], name)
            else:
                supported = item.get('year') and (keys & _spellings(_main_title(name))
                             or year == item['year'] and _movie_variant(item['title'], name))
            if supported:
                shorter[key] = dict(row, title=item['title'])
    return full or near_year or shorter


def _year_term(title, year):
    plain = ' '.join(title.replace('-', ' ').split())
    return f'{plain} ({year})'


def _retry_terms(item, tried_german):
    title = item['title']
    german = german_query(title)
    if item['library'] == 'sonarr':
        if not tried_german:
            yield german, True
        if short := _series_prefix(german):
            yield re.sub(r'\bund\b', 'and', short, flags=re.I), False
    else:
        if german != title and not tried_german:
            yield german, False
        year = item.get('year')
        if identifier(year):
            film = _numbered_movie(title)
            if film:
                yield f'{film[0]} {film[2]} ({year})', False
                yield f'{film[2]} ({year})', False
                return
            # Keep the original spelling here. The optional umlaut search
            # can also change real letter pairs such as the "ue" in "Duell".
            plain = ' '.join(title.replace('-', ' ').split())
            yield _year_term(plain, year), False
            # A shorter query can surface a translated alias. The result
            # must still match the full release or an allowed display variant.
            short = _ARTICLE.sub('', plain)
            if short == plain:
                short = re.split(r'\s+(?:der|die|das)\s+', plain, maxsplit=1, flags=re.I)[0]
            if short != plain and len(normalized(short)) >= 5:
                yield f'{short} ({year})', False
        elif '-' in german:
            yield ' '.join(german.replace('-', ' ').split()), False


def _candidates(matches, item):
    candidates = []
    for key, row in matches.items():
        title = row['title'].strip()
        if len(title) > 512 or not normalized(title) or _CONTROL.search(title):
            continue
        year = row.get('year')
        if not identifier(year) or not 1800 <= year <= 9999:
            year = None
        # A supplied ID may resolve a localized title, but never a conflicting year.
        if item.get('external_id') and item.get('year') and year != item['year']:
            continue
        candidates.append(dict(external_id=key, title=title, year=year, url=_poster(row, item)))
        if len(candidates) == 8:
            break
    return candidates


def _nfo_query(item):
    """Look up only a validated ID through Radarr. Never fetch a URL from a release."""
    hint = item.get('cover_hint')
    if item['library'] != 'radarr' or not isinstance(hint, dict) or not hint or item.get('external_id'):
        return None
    imdb, tmdb = hint.get('imdbId'), hint.get('tmdbId')
    if (set(hint) - {'imdbId', 'tmdbId'} or 'tmdbId' in hint and not identifier(tmdb)
            or 'imdbId' in hint and (not isinstance(imdb, str) or not re.fullmatch(r'tt[0-9]{7,12}', imdb))):
        return None
    return dict(item, external_id=tmdb, title=f'imdb:{imdb}' if imdb else item['title'])


def _nfo_rows(client, query):
    hint = query['cover_hint']
    return [(key, row) for key, row in catalog_rows(client, query)
            if all(row.get(field) == value for field, value in hint.items())
            and (not query.get('year') or row.get('year') == query['year'])]


def _same_poster(rows, candidate, item):
    # Different search responses for one ID can contain different image fields.
    for key, row in rows:
        if key != candidate['external_id'] or candidate['year'] and row.get('year') != candidate['year']:
            continue
        if item['library'] == 'sonarr' and _season_evidence(row, item) is False:
            continue
        if url := _poster(row, item):
            return url
    return ''


def lookup(client, item):
    """Keep only the fields needed for display and server-side poster requests."""
    external = item.get('external_id')
    missing = dict(status='missing', candidates=[])
    if ((external is not None and not identifier(external)) or
            (not external and not normalized(item['title']))):
        return missing
    artwork = bool(item.get('cover_key'))
    if variants := movie_title_variants(item):
        rows, exact, matches = lookup_movie_variants(client, item, variants)
        requests = len(variants)
        artwork = artwork or not exact
    else:
        rows = list(catalog_rows(client, item))
        try:
            exact, retry = catalog_matches(client, item, rows)
        except ClientError:
            return dict(status='error', candidates=[])
        requests = 1 + int(retry is not None)
        rows.extend(retry or [])
        matches = {key: row for key, row in exact.items()
                   if item['library'] != 'sonarr' or _season_evidence(row, item) is not False}
        if len(matches) == 1 and len(exact) > 1:
            # Season evidence may decide the cover, never the ID for a transfer.
            artwork = True
    if not variants and not external and (not matches or artwork and len(matches) > 1):
        artwork = True
        matches = matches or _artwork_matches(rows, item)
        if len(matches) != 1 and (query := _nfo_query(item)):
            requests += 1
            try:
                nfo = _nfo_rows(client, query)
                ids = dict(nfo)
                if len(ids) == 1 and (not matches or ids.keys() <= matches.keys()):
                    # Preserve the release title even if Radarr returns another language.
                    matches = {key: dict(row, title=item['title']) for key, row in ids.items()}
                    rows.extend(nfo)
            except ClientError:
                pass
        for term, german in _retry_terms(item, retry is not None):
            if matches or requests >= _MAX_REQUESTS:
                break
            try:
                requests += 1
                rows.extend(catalog_rows(client, dict(item, title=term), german=german))
                matches = _artwork_matches(rows, item)
                if (not matches and item['library'] == 'radarr' and identifier(item.get('year'))
                        and requests < _MAX_REQUESTS):
                    # The text result may omit translated titles. A unique
                    # year candidate is a lead only. Verify its full alias.
                    ids = {key for key, row in rows if row.get('year') == item['year']}
                    if len(ids) == 1:
                        movie_id = ids.pop()
                        requests += 1
                        details = catalog_rows(client, dict(item, external_id=movie_id))
                        rows.extend((key, row) for key, row in details
                                    if key == movie_id and row.get('year') == item['year'])
                        matches = _artwork_matches(rows, item)
            except ClientError:
                # The normal lookup worked. A failed optional query must not
                # trip the worker's service-wide failure limit.
                return dict(status='error', candidates=[])
    if not matches or (artwork and len(matches) != 1):
        return missing
    candidates = _candidates(matches, item)
    if not candidates:
        return missing
    if len(candidates) > 1:
        return dict(status='ambiguous', candidates=candidates)
    candidate = candidates[0]
    if not candidate['url']:
        candidate['url'] = _same_poster(rows, candidate, item)
    if not candidate['url'] and not external and requests < _MAX_REQUESTS:
        # A text search can return a sparse record. Ask for the same ID only.
        by_id = dict(item, external_id=candidate['external_id'], year=candidate['year'] or item.get('year'))
        try:
            requests += 1
            details = list(catalog_rows(client, by_id))
            candidate['url'] = _same_poster(details, candidate, item)
            if (not candidate['url'] and requests < _MAX_REQUESTS and item['library'] == 'radarr'
                    and identifier(item.get('year')) and exact_matches(details, by_id)):
                # Try a year-specific text result, but never borrow another film's image.
                term = _year_term(item['title'], item['year'])
                candidate['url'] = _same_poster(catalog_rows(client, dict(item, title=term)), candidate, item)
        except ClientError:
            pass
    return dict(status='artwork' if artwork else 'matched', candidates=candidates)
