"""Arr's interactive import API, restricted to a confirmed, single-file copy."""

from collections import Counter
from pathlib import Path
import re
import time

from .clients import ClientError
from .scanner import _media_info, _media_text, enrich_media_info
from .seedvault_arr import identifier


_REPLACEABLE = re.compile(
    r'Not (?:an|a (?:quality revision|custom format)) upgrade for existing '
    r'(?:episode|movie) file(?:\(s\))?(?:\..*)?|'
    r'(?:episode|movie) file already (?:exists\.?|imported at .+)', re.I)
_EPISODE_TAG = re.compile(r'(?<![a-z0-9])s\d{1,4}e\d{1,4}(?:e\d{1,4})*(?![a-z0-9])', re.I)


def _object(client, method, route, **kwargs):
    try:
        result = client._request(method, 'api/v3/' + route, **kwargs).json()
    except ValueError:
        result = None
    if not isinstance(result, dict):
        raise ClientError('Ungültige Antwort der Bibliothek beim Release-Wechsel.')
    return result


def validate_settings(client, library):
    """Keep naming under Arr's control. Never change global client settings."""
    management = _object(client, 'GET', 'config/mediamanagement')
    if management.get('copyUsingHardlinks') is not True:
        raise ClientError('In der Bibliothek unter Media Management „Use Hardlinks instead of Copy“ aktivieren.')
    naming = _object(client, 'GET', 'config/naming')
    flag = 'renameEpisodes' if library == 'sonarr' else 'renameMovies'
    if type(naming.get(flag)) is not bool:
        raise ClientError('Die Bibliothek hat die Einstellungen zur Dateibenennung nicht bestätigt.')
    return {key: value for key, value in naming.items() if key != 'id'}


def _quality(row):
    model = row.get('quality')
    quality = model.get('quality') if isinstance(model, dict) else None
    return quality if isinstance(quality, dict) else {}


def describe(row):
    """Only public comparison fields, distinguishing filename tags from measured values."""
    path = row.get('path') or ''
    name = Path(path).name
    # Anime and TV release names often carry an episode marker instead of a year.
    if match := _EPISODE_TAG.search(name):
        name = '[' + Path(name).stem[match.end():] + ']'
    info, sources = enrich_media_info(_media_info(row), {}, name)

    def label(*keys):
        text = ' '.join(info[key] for key in keys if info[key])
        return text + ' (Dateiname)' if any(sources[key] == 'filename' for key in keys) else text

    quality = _quality(row)
    resolution = label('resolution')
    if not resolution and quality.get('resolution') in (480, 576, 720, 1080, 2160):
        resolution = str(quality['resolution']) + 'p'
    score, size = row.get('customFormatScore'), row.get('size')
    return dict(path=path, quality=_media_text(quality.get('name')), resolution=resolution,
                video=label('video_codec', 'dynamic_range'), audio=label('audio_codec', 'audio_channels'),
                group=_media_text(row.get('releaseGroup')), score=score if type(score) is int else None,
                size=size if type(size) is int and size > 0 else None)


def _episode_ids(row, owner_id):
    episodes = row.get('episodes')
    if not isinstance(episodes, list) or not episodes:
        return []
    ids = set()
    for episode in episodes:
        if (not isinstance(episode, dict) or not identifier(episode.get('id')) or episode['id'] in ids
                or not identifier(episode.get('seriesId', owner_id)) or episode.get('seriesId', owner_id) != owner_id
                or row.get('seasonNumber') is not None
                and episode.get('seasonNumber', row['seasonNumber']) != row['seasonNumber']):
            return []
        ids.add(episode['id'])
    return sorted(ids)


def _candidate(row, folder, library, owner_id):
    series = library == 'sonarr'
    owner = row.get('series' if series else 'movie')
    path = row.get('path')
    if (not isinstance(owner, dict) or not identifier(owner.get('id')) or owner['id'] != owner_id
            or not isinstance(path, str) or re.search(r'[\x00-\x1f\x7f\ud800-\udfff]', path)
            or '..' in Path(path).parts or not Path(path).is_relative_to(folder)):
        return None
    rejections = row.get('rejections', [])
    # A user may deliberately replace a higher-scoring file. All other
    # objections (sample, damaged file, ambiguous match, etc.) still block it.
    if not isinstance(rejections, list) or any(
            not isinstance(r, dict) or not isinstance(r.get('reason'), str)
            or not _REPLACEABLE.fullmatch(r['reason']) for r in rejections):
        return None
    episode_ids = _episode_ids(row, owner_id) if series else []
    if series and not episode_ids:
        return None
    languages = row.get('languages', [])
    if (not identifier(_quality(row).get('id')) or not isinstance(languages, list)
            or any(not isinstance(lang, dict) or type(lang.get('id')) is not int for lang in languages)):
        return None
    # Never echo downloadId, file IDs, or the full movie/series resource. An
    # attached download could trigger cleanup of the seeding directory in Arr.
    payload = {key: row[key] for key in ('path', 'quality', 'releaseGroup', 'folderName', 'indexerFlags')
               if row.get(key) is not None}
    payload['languages'] = languages
    if series:
        payload.update(seriesId=owner_id, episodeIds=episode_ids)
        if row.get('releaseType') is not None:
            payload['releaseType'] = row['releaseType']
    else:
        payload.update(movieId=owner_id)
    return dict(describe(row), owner_id=owner_id, episode_ids=episode_ids, payload=payload)


def inspect_import(client, library, folder, owner_id):
    """GET accepts a folder or file path. Passing an owner ID here would
    select the library's existing files instead of parsing the torrent."""
    folder = Path(folder)
    if (library not in ('radarr', 'sonarr') or not identifier(owner_id)
            or not folder.is_absolute() or '..' in folder.parts):
        raise ClientError('Ungültige Quelle oder Bibliothekskennung für den Release-Wechsel.')
    rows = client._list('api/v3/manualimport', params={'folder': str(folder), 'filterExistingFiles': 'false'})
    counts = Counter(Path(row['path']) for row in rows if isinstance(row.get('path'), str))
    return [candidate for row in rows if (candidate := _candidate(row, folder, library, owner_id))
            and counts[Path(candidate['path'])] == 1]


def submit(client, library, payload):
    """One explicit copy command. A timeout must not trigger resubmission."""
    if not isinstance(payload, dict) or not isinstance(payload.get('path'), str):
        raise ClientError('Ungültiger Importplan für den Release-Wechsel.')
    owner = 'seriesId' if library == 'sonarr' else 'movieId'
    allowed = {'path', 'quality', 'releaseGroup', 'folderName', 'indexerFlags', 'languages', owner}
    if library == 'sonarr':
        allowed.update(('episodeIds', 'releaseType'))
        ids = payload.get('episodeIds')
        if not isinstance(ids, list) or not ids or not all(map(identifier, ids)) or len(set(ids)) != len(ids):
            raise ClientError('Folgen für den Release-Wechsel sind nicht eindeutig.')
    if (library not in ('radarr', 'sonarr') or set(payload) - allowed or not identifier(payload.get(owner))
            or not identifier(_quality(payload).get('id')) or not Path(payload['path']).is_absolute()
            or '..' in Path(payload['path']).parts):
        raise ClientError('Ungültiger Importplan für den Release-Wechsel.')
    body = dict(name='ManualImport', importMode='copy', files=[payload])
    command = _object(client, 'POST', 'command', json=body)
    if not identifier(command.get('id')) or command.get('name', 'ManualImport') != 'ManualImport':
        raise ClientError('Die Bibliothek hat den Importauftrag nicht eindeutig bestätigt.')
    return command['id']


def wait_for_command(client, command_id):
    """The caller must also verify library membership and hardlink identity."""
    if not identifier(command_id):
        raise ClientError('Ungültige Importkennung.')
    deadline = time.monotonic() + 120
    for _ in range(120):
        result = _object(client, 'GET', f'command/{command_id}')
        if (not identifier(result.get('id')) or result['id'] != command_id
                or result.get('name', 'ManualImport') != 'ManualImport'):
            raise ClientError('Die Bibliothek meldet einen anderen Importauftrag.')
        if result.get('status') == 'completed' and result.get('result') in (None, 'successful'):
            return
        if result.get('status') not in ('queued', 'started'):
            raise ClientError('Die Bibliothek hat den Importauftrag nicht erfolgreich abgeschlossen.')
        if time.monotonic() >= deadline:
            break
        time.sleep(1)
    raise ClientError('Der Importauftrag ist noch nicht bestätigt. Den Status in der Bibliothek prüfen.')
