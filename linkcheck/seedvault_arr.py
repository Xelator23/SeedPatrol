"""SeedVault's read-only library planning and explicitly confirmed Arr requests."""

import os
import re
import time
from pathlib import Path
from typing import NamedTuple

from .clients import ClientError, RadarrClient
from .scanner import _radarr_file, _has_movie_file
from .seedvault_scan_names import (
    catalog_titles, german_query, localized_titles, movie_title_variants, normalized, umlaut_key,
)
from .sonarr import SonarrClient


SERIES_TYPES = ('standard', 'daily', 'anime')
_ENDPOINT = {'radarr': 'api/v3/movie', 'sonarr': 'api/v3/series'}
_EXTERNAL = {'radarr': 'tmdbId', 'sonarr': 'tvdbId'}


def identifier(value):
    return type(value) is int and 0 < value <= 2147483647


def client_for(config, library):
    if library == 'sonarr':
        return SonarrClient(config)
    if not config.radarr_api_key:
        raise ClientError('Radarr ist nicht eingerichtet.')
    return RadarrClient(config)


def _root(config, library):
    return Path(config.series_root if library == 'sonarr' else config.movie_root)


def _allowed(path, base):
    return (isinstance(path, str) and path and '\0' not in path and Path(path).is_absolute()
            and '..' not in Path(path).parts and Path(path).is_relative_to(base))


def options(client, config, library):
    profiles = [dict(id=p['id'], name=p['name']) for p in client._list('api/v3/qualityprofile')
                if identifier(p.get('id')) and isinstance(p.get('name'), str) and p['name'].strip()]
    roots = [str(Path(r['path'])) for r in client._list('api/v3/rootfolder')
             if _allowed(r.get('path'), _root(config, library)) and r.get('accessible') is not False]
    return dict(profiles=profiles, roots=sorted(set(roots)))


def _object(client, method, route, **kwargs):
    try:
        value = client._request(method, route, **kwargs).json()
    except ValueError:
        raise ClientError('Ungültige Antwort aus der Bibliothek.') from None
    if not isinstance(value, dict) or not identifier(value.get('id')):
        raise ClientError('Die Bibliothek hat keine gültige Kennung bestätigt.')
    return value


def catalog_rows(client, item, *, german=False):
    """Read the catalog. Only Sonarr accepts a language for its search."""
    library = item['library']
    field = _EXTERNAL[library]
    external = item.get('external_id')
    params = {'term': f"{field[:-2]}:{external}" if external else item['title']}
    if german and library == 'sonarr' and not external:
        params['language'] = 4
    for row in client._list(_ENDPOINT[library] + '/lookup', params=params):
        if identifier(row.get(field)) and isinstance(row.get('title'), str):
            yield row[field], row


def matching_movie_title(row, title):
    """Keep the complete matching alias for display, even if the primary title is in English."""
    expected = umlaut_key(title)
    year = row.get('year')
    for name in localized_titles(row):
        if isinstance(name, str):
            name = name.strip().removesuffix(f' ({year})')
            if expected and umlaut_key(name) == expected:
                return name
    return None


def _subtitle_match(row, title):
    """A complete, distinctive main title may suggest a movie for explicit review."""
    words = [umlaut_key(word) for word in title.split()]
    if len(words) < 3 or not all(words) or len(normalized(title)) < 14:
        return None
    for alias in localized_titles(row):
        if not isinstance(alias, str) or len(alias) > 512 or re.search(r'[\x00-\x1f\x7f\ud800-\udfff]', alias):
            continue
        name = alias.strip().removesuffix(f" ({row.get('year')})")
        parts = re.split(r'\s+[-–—]\s+|:\s+', name, maxsplit=1)
        if len(parts) != 2 or [umlaut_key(word) for word in parts[0].split()] != words:
            continue
        # A part number, sequel or franchise label is not a descriptive subtitle.
        if (len(parts[1].split()) >= 2 and len(normalized(parts[1])) >= 8
                and not re.search(r'\d|\b(?:[ivxl]+|teil|part|kapitel|chapter|episode|folge|staffel|season)\b',
                                  name, re.I)):
            return name
    return None


class MovieMatch(NamedTuple):
    row: dict
    title: str
    review: bool


def lookup_unique_movie(client, title, *, allow_subtitle=False):
    """Keep the evidence for one ID and year across all accepted Radarr results."""
    if not normalized(title):
        return None
    # Even an exact first result can have a competing ID under the umlaut spelling.
    rows = []
    for term in dict.fromkeys((title, german_query(title))):
        rows.extend(client._list('api/v3/movie/lookup', params={'term': term}))
    match = None
    for row in rows:
        if not isinstance(row.get('title'), str):
            continue
        year = row.get('year')
        full = matching_movie_title(row, title)
        display = full or (allow_subtitle and _subtitle_match(row, title))
        if not display:
            continue
        if (not identifier(row.get('tmdbId')) or not identifier(year) or not 1800 <= year <= 2099
                or not normalized(row['title'])):
            return None
        if match:
            previous = match.row
            if (previous['tmdbId'] != row['tmdbId'] or previous['year'] != year
                    or previous.get('id') and row.get('id') and previous['id'] != row['id']):
                return None
            # Keep the listed record and prefer a complete alias for that same ID.
            if previous.get('id') or not row.get('id'):
                row = previous
            if not full:
                match = match._replace(row=row)
                continue
        match = MovieMatch(row, display, not full)
    return match


def exact_matches(rows, item):
    """Prefer a supplied ID or the exact title in the original query."""
    external = item.get('external_id')
    title_key = normalized(item['title']) if not external else None
    matches = {}
    for key, row in rows:
        if item.get('year') and row.get('year') != item['year']:
            continue
        if external and key != external:
            continue
        if not external and not any(normalized(n) == title_key for n in catalog_titles(row) if isinstance(n, str)):
            continue
        matches[key] = row
    return matches


def catalog_matches(client, item, rows):
    """Share the live transfer checks with the candidate picker. Return any extra rows for artwork."""
    matches = exact_matches(rows, item)
    if matches or item.get('external_id') or not identifier(item.get('year')) or item.get('cover_key'):
        return matches, None

    term = german_query(item['title'])
    retry = None
    if term != item['title']:
        retry = list(catalog_rows(client, dict(item, title=term), german=True))
    # Keep competing IDs across both spellings. Never infer identity from a
    # poster, partial title, approximate date or the order of the results.
    title_key = umlaut_key(item['title'])
    for key, row in rows + (retry or []):
        if row.get('year') != item['year'] or not title_key:
            continue
        if any(umlaut_key(n) == title_key for n in localized_titles(row) if isinstance(n, str)):
            if key not in matches or row.get('id'):
                matches[key] = row
    return matches, retry


def lookup_movie_variants(client, item, variants):
    """Return all responses, verified import matches, and display-only rows separately."""
    rows = []
    for term in (german_query(variants[0]), *variants[1:]):
        rows.extend(catalog_rows(client, dict(item, title=term)))
    # A genuine, complete multi-part title still takes precedence.
    exact = exact_matches(rows, item)
    if exact:
        return rows, exact, exact
    names = {umlaut_key(title) for title in variants}
    hits, records = {}, {}
    for key, row in rows:
        if row.get('year') != item['year']:
            continue
        for name in localized_titles(row):
            if isinstance(name, str) and (token := umlaut_key(name)) in names:
                hits.setdefault(key, {})[token] = name
                if key not in records or row.get('id'):
                    records[key] = row
    if len(hits) != 1:
        return rows, {}, {}
    key, aliases = next(iter(hits.items()))
    # The same result in three queries is still just one spelling. Two distinct
    # titles must be documented for this ID and year before a transfer is allowed.
    verified = records if len(aliases) >= 2 else {}
    title = aliases.get(umlaut_key(variants[0]), german_query(variants[0]))
    return rows, verified, {key: dict(records[key], title=title)}


def _lookup(client, item):
    if variants := movie_title_variants(item):
        _, matches, _ = lookup_movie_variants(client, item, variants)
    else:
        matches, _ = catalog_matches(client, item, list(catalog_rows(client, item)))
    service = 'Radarr' if item['library'] == 'radarr' else 'Sonarr'
    if item.get('chosen_id'):
        # A manual SeedVault choice still has to match the live lookup at preview and apply.
        if item['chosen_id'] not in matches:
            raise ClientError(f'{service} bestätigt die gewählte Zuordnung nicht mehr. Bitte die Zuordnung prüfen.')
        matches = {item['chosen_id']: matches[item['chosen_id']]}
    if not matches:
        year = f" ({item['year']})" if item.get('year') else ''
        raise ClientError(f'{service} liefert keinen passenden Treffer für „{item["title"]}“{year}. '
                          f'Titel und Jahr prüfen oder den Titel in {service} anlegen und erneut abgleichen.')
    if len(matches) > 1:
        raise ClientError(f'Titel in {service} nicht eindeutig. {len(matches)} passende Treffer. '
                          'Bitte in SeedVault „Zuordnung prüfen“ öffnen und den richtigen Titel wählen.')
    row = next(iter(matches.values()))
    if row.get('id'):
        raise ClientError('Titel ist bereits gelistet. SeedVault erneut abgleichen.')
    return row


def _profile(choices, profile_id):
    return next((p['name'] for p in choices['profiles'] if p['id'] == profile_id), '')


def _existing(client, config, item, choices):
    library, arr_id = item['library'], item['arr_id']
    row = _object(client, 'GET', f'{_ENDPOINT[library]}/{arr_id}')
    external = row.get(_EXTERNAL[library])
    path = row.get('path')
    if (row['id'] != arr_id or not identifier(external)
            or item.get('external_id') and external != item['external_id']
            or not _allowed(path, _root(config, library)) or Path(path) == _root(config, library)
            or Path(path) != Path(item['folder']) or row.get('qualityProfileId') != item['profile_id']):
        raise ClientError('Titel, Pfad oder Profil hat sich geändert. SeedVault erneut abgleichen.')
    return dict(library=library, arr_id=arr_id, external_id=external, title=row['title'], year=row.get('year'),
                folder=str(Path(path)), root=str(Path(path).parent), profile_id=item['profile_id'],
                profile_name=_profile(choices, item['profile_id']), series_type=row.get('seriesType', ''),
                seasons=row.get('seasonFolder', True) is not False)


def _new(client, item, selection, choices, inferred=None):
    library = item['library']
    root, profile_id = selection.get('root'), selection.get('profile_id')
    series_type = selection.get('series_type') if library == 'sonarr' else ''
    if (not identifier(profile_id) or not _profile(choices, profile_id) or root not in choices['roots']
            or library == 'sonarr' and series_type not in SERIES_TYPES):
        raise ClientError('Gültiges Profil, freigegebenen Bibliotheksordner und ggf. Serientyp auswählen.')
    row = inferred or _lookup(client, item)
    field = _EXTERNAL[library]
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', ' ', row['title']).strip(' .')
    if not name or not identifier(row.get('year')):
        raise ClientError('Titel oder Jahr fehlen in der Bibliothekssuche.')
    folder = Path(root) / f"{name} ({row['year']}) [{field.lower()}-{row[field]}]"
    if not Path(root).is_dir() or os.path.lexists(folder):
        raise ClientError('Bibliotheksordner fehlt oder der neue Titelordner ist bereits belegt.')
    title = dict(library=library, arr_id=None, external_id=row[field], title=row['title'], folder=str(folder),
                 root=root, profile_id=profile_id, profile_name=_profile(choices, profile_id),
                 series_type=series_type, seasons=True, year=row['year'])
    metadata = {k: row[k] for k in ('title', 'titleSlug', 'year', field, 'images', 'seasons') if k in row}
    return title, metadata


def confirm_title(client, title):
    library, arr_id = title['library'], title['arr_id']
    row = _object(client, 'GET', f'{_ENDPOINT[library]}/{arr_id}')
    if (row['id'] != arr_id or row.get(_EXTERNAL[library]) != title['external_id']
            or row.get('path') != title['folder'] or row.get('qualityProfileId') != title['profile_id']
            or library == 'sonarr' and row.get('seriesType', '') != title['series_type']):
        raise ClientError('Die Bibliothek bestätigt die gewählte Zuordnung, das Profil oder den Pfad nicht.')
    return row


def _assignment(client, title, videos, *, verified=False, find_folders=False):
    """Prove every episode's assignment, including the complete set of a multi-episode file."""
    library = title['library']
    row = confirm_title(client, title)
    if library == 'sonarr':
        groups, missing = client._episodes(row)
        absent = {(e['season'], e['number']) for e in missing}
    file_ids = {}
    for video in videos:
        expected = verified or video['status'] in ('copy', 'linked')
        if library == 'sonarr':
            season, numbers = video['season'], set(video['episodes'])
            matches = [g for g in groups if g['season'] == season
                       and numbers.intersection(e['number'] for e in g['episodes'])]
            if not numbers or (not expected and (matches or not all((season, n) in absent for n in numbers))):
                raise ClientError('Sonarr bestätigt die fehlenden Folgen nicht eindeutig.')
            if not expected:
                if find_folders:
                    video['episode_titles'] = [e['title'] for e in sorted(missing, key=lambda e: e['number'])
                                               if e['season'] == season and e['number'] in numbers]
                    parents = {Path(path).parent for g in groups if g['season'] == season
                               and (path := _radarr_file(g)[1])}
                    if len(parents) > 1:
                        raise ClientError('Die Staffel ist auf mehrere Ordner verteilt. Ziel ist nicht eindeutig.')
                    if parents:
                        parent = parents.pop()
                        if '..' in parent.parts or not parent.is_relative_to(Path(title['folder'])):
                            raise ClientError('Ungültiger Staffelordner in Sonarr.')
                        video['target'] = str(parent / Path(video['source']).name)
                continue
            if len(matches) != 1 or numbers != {e['number'] for e in matches[0]['episodes']}:
                raise ClientError('Sonarr bestätigt die Episodendatei noch nicht eindeutig.')
            row_file = matches[0]
        else:
            row_file = row
        data, path = _radarr_file(row_file)
        if expected:
            if not _has_movie_file(row_file, data) or not path or Path(path) != Path(video['target']):
                raise ClientError('Die Bibliothek bestätigt die Datei am vorgesehenen Ziel noch nicht.')
            file_ids[video['source']] = data.get('id') or row_file.get('id' if library == 'sonarr' else 'movieFileId')
        elif _has_movie_file(row_file, data) or data or row_file.get('movieFileId'):
            raise ClientError('Inzwischen liegt eine andere Datei in der Bibliothek.')
    return file_ids


def _target(title, item):
    folder = Path(title['folder'])
    if item['status'] in ('copy', 'linked'):
        target = Path(item['target'])
        if not target.is_relative_to(folder) or '..' in target.parts:
            raise ClientError('Der bestehende Dateipfad gehört nicht zum gewählten Titel.')
        return str(target)
    if title['library'] == 'sonarr' and title['seasons']:
        season = item['season']
        folder /= f'Season {season:02d}' if season else 'Specials'
    return str(folder / Path(item['source']).name)


def prepare(client, config, selected, choices, created):
    """Return a reproducible plan. A prior entry may have created this series in the same batch."""
    item, selection = selected[0]
    metadata = None
    inferred = None
    if item.get('inferred_movie'):
        # Searching by ID or filtering by the inferred year would hide newly found remakes.
        query = item['inferred_movie']
        review = item.get('review_movie', False)
        match = lookup_unique_movie(client, query, allow_subtitle=item.get('check_subtitles', False))
        inferred = match.row if match else None
        if (not inferred or inferred['tmdbId'] != item['external_id'] or inferred['year'] != item['year']
                or item.get('torrent_year') and (not identifier(inferred.get('secondaryYear'))
                                                 or inferred['secondaryYear'] != item['torrent_year'])
                or match.review != review or review and match.title != item['display_title']
                or inferred.get('id') and inferred['id'] != item['arr_id']):
            raise ClientError('Radarr bestätigt die Filmzuordnung nicht mehr eindeutig. Erneut abgleichen.')
    if item['arr_id']:
        title = _existing(client, config, item, choices)
        if inferred and title['year'] != inferred['year']:
            raise ClientError('Das Filmjahr in Radarr hat sich geändert. Erneut abgleichen.')
    elif item['key'] in created:
        title = created[item['key']]
    else:
        title, metadata = _new(client, item, selection, choices, inferred)
    videos = [dict(row, target=_target(title, row)) for row, _ in selected]
    if title['arr_id']:
        _assignment(client, title, videos, find_folders=True)
    return title, videos, metadata


def create(client, title, metadata):
    library = title['library']
    body = dict(metadata, path=title['folder'], rootFolderPath=title['root'],
                qualityProfileId=title['profile_id'], monitored=False)
    if library == 'sonarr':
        body.update(seriesType=title['series_type'], seasonFolder=True,
                    addOptions=dict(searchForMissingEpisodes=False, searchForCutoffUnmetEpisodes=False,
                                    monitor='none'))
    else:
        body.update(addOptions=dict(searchForMovie=False))
    result = _object(client, 'POST', _ENDPOINT[library], json=body)
    return dict(title, arr_id=result['id'])


def confirm(client, title, videos, *, verified=False, wait=False):
    for attempt in range(31 if wait else 1):
        try:
            return _assignment(client, title, videos, verified=verified)
        except ClientError:
            if not wait or attempt == 30:
                raise
            time.sleep(1)


def movie_files(client, title):
    return client._list('api/v3/moviefile', params={'movieId': title['arr_id']})


def wait_movie_scan(client, title):
    """Adding a movie queues a RefreshMovie which can index the new link itself."""
    def active(command):
        body = command.get('body')
        if (not isinstance(body, dict) or command.get('name') not in ('RefreshMovie', 'RescanMovie')
                or command.get('status') not in ('queued', 'started')):
            return False
        ids = body.get('movieIds')
        return (body.get('movieId') == title['arr_id']
                or isinstance(ids, list) and title['arr_id'] in ids)

    for attempt in range(61):
        if not any(active(command) for command in client._list('api/v3/command')):
            return
        if attempt < 60:
            time.sleep(1)
    raise ClientError('Radarr prüft diesen Film noch. Nach Abschluss erneut fortsetzen.')


def rescan(client, title, *, wait=False):
    if title['library'] == 'sonarr':
        command = dict(name='RescanSeries', seriesId=title['arr_id'])
    else:
        command = dict(name='RescanMovie', movieId=title['arr_id'])
    result = _object(client, 'POST', 'api/v3/command', json=command)
    if wait:
        # A second rescan started before the first finishes can be coalesced by Arr.
        command_id = result['id']
        for _ in range(60):
            if result['id'] != command_id or result.get('status') in ('failed', 'aborted', 'cancelled', 'orphaned'):
                raise ClientError('Die Bibliothek konnte den Scan für die Benennung nicht abschließen.')
            if result.get('status') == 'completed':
                return
            time.sleep(1)
            result = _object(client, 'GET', f'api/v3/command/{command_id}')
        raise ClientError('Der Bibliotheksscan für die Benennung ist noch nicht abgeschlossen. Später fortsetzen.')
