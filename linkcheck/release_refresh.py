"""Quick scan after an Arr import. The old file ID and path may both have changed."""

from dataclasses import dataclass

from . import release_plan
from .clients import ClientError
from .seedvault_arr import identifier


@dataclass(frozen=True)
class _Selection:
    files: list
    hashes: tuple


_INVALID = 'Der Nachscan konnte die betroffenen Dateien nicht eindeutig zuordnen.'


def _key(row):
    if 'series_id' not in row:
        return row['id']
    episodes = tuple(sorted((ep['id'], ep['season'], ep['number']) for ep in row['episodes']))
    if not episodes or any(not identifier(ep[0]) for ep in episodes):
        raise ClientError(_INVALID)
    return row['series_id'], row['tvdb_id'], episodes


def _by_key(rows):
    by_key = {_key(row): row for row in rows}
    if not by_key or len(by_key) != len(rows) or any(not identifier(row['id']) for row in rows):
        raise ClientError(_INVALID)
    return by_key


def _merge(previous, result, saved, submitted):
    """Update file rows without advancing the global scan or losing unrelated SHA evidence."""
    if (result.get('partial') is not True or result.get('cancelled') or not result.get('scanned_at')
            or not isinstance(result.get('movies'), list)):
        raise ClientError(_INVALID)
    fresh = _by_key(result['movies'])
    if fresh.keys() != saved.keys():
        raise ClientError(_INVALID)
    replacements = {}
    for key, current in fresh.items():
        prior = saved[key]
        if (key not in submitted and all(prior.get(k) == current.get(k) for k in ('id', 'path', 'size'))
                and prior.get('sha_scanned_at')):
            current['sha_scanned_at'] = prior['sha_scanned_at']
        replacements[prior['id']] = current
    merged = [replacements.get(r['id'], r) for r in previous['movies']]
    if len({r['id'] for r in merged}) != len(merged):
        raise ClientError(_INVALID)
    previous['movies'] = merged
    if result.get('complete') is not True:
        previous['complete'] = False
    for warning in result.get('warnings', []):
        if warning not in previous.setdefault('warnings', []):
            previous['warnings'].append(warning)
    return {old['id']: fresh[key] for key, old in saved.items()}


def refresh(scans, planner, job, client, submitted, inventory):
    """Read only the affected media and recheck known downloads once per batch."""
    library = job['library']
    previous = scans.store.snapshot(library)
    owner = release_plan.owner(client, job, planner)
    if release_plan.owner_identity(owner) != job['owner']:
        raise ClientError(_INVALID)
    rows = previous['movies']
    if library == 'sonarr':
        seasons = {choice['row']['season'] for choice in submitted}
        season = next(iter(seasons)) if len(seasons) == 1 else None
        label = f'Staffel {season}' if season is not None else 'Serie'
        files, _ = client._episodes(owner, season=season)
        files = [r for r in files if r['season'] in seasons]
        saved = _by_key([r for r in rows if r.get('series_id') == owner['id'] and r.get('season') in seasons])
    else:
        label = 'Film'
        files = [owner]
        saved = _by_key([r for r in rows if r['id'] == owner['id']])
    changed = {_key(choice['row']) for choice in submitted}
    if (not changed or not changed.issubset(saved) or _by_key(files).keys() != saved.keys()
            or len({row['id'] for row in files}) != len(files)):
        raise ClientError(_INVALID)

    # Reuse the preflight inventory. Re-read torrent state, trackers and files
    # only for this scope's candidates and earlier tracker evidence.
    names = {name for row in saved.values() for status in row.get('statuses', {}).values()
             for name in status.get('torrent_names', [])}
    hashes = {item['source']['hash'] for item in job['choices'].values() if _key(item['row']) in saved}
    hashes.update(t['hash'].lower() for t in inventory if t.get('name') in names)
    scans.progress(dict(detail=f'{label} nach dem Wechsel prüfen', current=0, total=len(files)))
    result = scans.scanner(scans.config, scans.store, scans.progress, scans.cancel, deep=False, library=library,
                           release=_Selection(files, tuple(sorted(hashes))))
    if result.get('library') != library:
        raise ClientError(_INVALID)
    refreshed = _merge(previous, result, saved, changed)
    scans.store.set_snapshot(previous, library)
    verified = result.get('verified_links', {})
    return {old_id: (row, verified.get(row['id'], set())) for old_id, row in refreshed.items()}
