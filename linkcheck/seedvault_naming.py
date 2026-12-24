"""Use Arr's own rename preview for newly indexed SeedVault files only."""

from pathlib import Path, PurePosixPath
import re

from . import seedvault_arr as arr, seedvault_links as links
from .clients import ClientError
from .seedvault_hint import suggestion
from .seedvault_paths import VIDEO_EXTENSIONS


def _new_video(item):
    return item['kind'] == 'video' and item['action'] == 'link'


def _defer(item):
    return item['kind'] in ('nfo', 'subtitle') and item['action'] == 'link'


def initial_files(files):
    # A missing provisional path can trigger Arr's cleanup of associated extras.
    return [item for item in files if not _defer(item)]


def rules(client, title):
    series = title['library'] == 'sonarr'
    service = 'Sonarr' if series else 'Radarr'
    flag = 'renameEpisodes' if series else 'renameMovies'
    field = (title['series_type'] or 'standard') + 'EpisodeFormat' if series else 'standardMovieFormat'
    try:
        config = client._request('GET', 'api/v3/config/naming').json()
    except ValueError:
        config = None
    if not isinstance(config, dict) or type(config.get(flag)) is not bool:
        raise ClientError(f'{service} hat die Einstellungen zur Dateibenennung nicht bestätigt.')
    if not config[flag]:
        return dict(enabled=False, service=service, pattern='')
    pattern = config.get(field)
    if not isinstance(pattern, str) or not pattern.strip():
        raise ClientError(f'{service} hat kein gültiges Schema zur Dateibenennung geliefert.')
    keys = ('replaceIllegalCharacters', 'colonReplacementFormat', 'customColonReplacementFormat',
            'multiEpisodeStyle', 'standardEpisodeFormat', 'seasonFolderFormat', 'specialsFolderFormat')
    return dict(enabled=True, service=service, pattern=pattern, options={key: config.get(key) for key in keys})


def plan_rules(client, title, files):
    return rules(client, title) if any(map(_new_video, files)) else None


def preview_files(plan):
    videos = {v['source']: v for v in plan['videos']}
    new = {item['source'] for item in plan['files'] if _new_video(item)}
    rule = plan['naming']
    for item in plan['files']:
        public = {key: item[key] for key in ('source', 'target', 'kind', 'action', 'reason')}
        if _new_video(item):
            video = videos[item['source']]
            hint = suggestion(plan['title'], video, rule['pattern']) if rule['enabled'] else Path(item['source']).name
            public['naming'] = dict(enabled=rule['enabled'], service=rule['service'],
                                    pattern=rule['pattern'], suggestion=hint)
        elif (item['kind'] == 'subtitle' and item['action'] == 'link'
              and item.get('video_source') in new and rule['enabled']):
            public['follows_naming'] = True
        yield public


def _relative(value):
    if (not isinstance(value, str) or re.search(r'[\x00-\x1f]', value)
            or re.match(r'^[a-zA-Z]:[\\/]', value)):
        raise ClientError('Ungültiger Dateiname im Benennungsvorschlag der Bibliothek.')
    parts = value.replace('\\', '/').split('/')
    path = PurePosixPath(*parts)
    if any(p in ('', '.', '..') for p in parts) or path.suffix.casefold() not in VIDEO_EXTENSIONS:
        raise ClientError('Ungültiger relativer Videopfad im Benennungsvorschlag der Bibliothek.')
    return path


def _proposals(client, proof, file_ids):
    title = proof['title']
    series = title['library'] == 'sonarr'
    owner, field = ('seriesId', 'episodeFileId') if series else ('movieId', 'movieFileId')
    sources = {i['source'] for i in proof['files'] if _new_video(i)}
    selected = {}
    for video in proof['videos']:
        if video['source'] not in sources:
            continue
        file_id = file_ids.get(video['source'])
        if not arr.identifier(file_id) or file_id in selected:
            raise ClientError('Die Bibliothek hat keine eindeutige Datei-ID zur Benennung bestätigt.')
        selected[file_id] = video

    # Arr only lists changes. Never send a bulk rename command for the movie or season:
    # it could rename existing files or unrelated NFOs in that directory as well.
    proposals = {}
    seasons = sorted({v['season'] for v in selected.values()}) if series else [None]
    for season in seasons:
        params = {owner: title['arr_id']}
        if series:
            params['seasonNumber'] = season
        for row in client._list('api/v3/rename', params=params):
            file_id = row.get(field)
            if not arr.identifier(file_id) or row.get(owner) != title['arr_id']:
                raise ClientError('Ungültige Zuordnung im Benennungsvorschlag der Bibliothek.')
            if file_id not in selected:
                if series:
                    continue
                raise ClientError('Radarr meldet eine andere Filmdatei für die Umbenennung.')
            video = selected[file_id]
            if series and (row.get('seasonNumber') != season or video['season'] != season
                           or not isinstance(row.get('episodeNumbers'), list)
                           or sorted(row['episodeNumbers']) != sorted(video['episodes'])):
                raise ClientError('Sonarr hat die Folgen für die Umbenennung nicht bestätigt.')
            current = Path(video['target']).relative_to(title['folder']).as_posix()
            if video['source'] in proposals or str(_relative(row.get('existingPath'))) != current:
                raise ClientError('Der Benennungsvorschlag passt nicht eindeutig zur neuen Videodatei.')
            proposed = _relative(row.get('newPath'))
            extension = Path(video['source']).suffix
            if proposed.suffix.casefold() != extension.casefold():
                raise ClientError('Die Bibliothek schlägt eine andere Dateiendung für das Video vor.')
            proposals[video['source']] = proposed.with_suffix(extension).name
    return proposals


def _moves(config, files, proposals):
    moves = {}
    occupied = {i['target'].casefold() for i in files if i['target']}
    with links._errors():
        for item in files:
            if _new_video(item):
                name = proposals.get(item['source'])
            elif item['kind'] == 'subtitle' and item['action'] == 'link' and item.get('video_source') in proposals:
                name = Path(proposals[item['video_source']]).stem + item['subtitle_suffix']
            else:
                continue
            old = Path(item['target'])
            if not name or old.name == name:
                continue
            target = str(old.with_name(name))
            key = target.casefold()
            if (key in occupied and key != str(old).casefold()
                    or links._inspect(config, dict(item, target=target))[1] is not None):
                raise ClientError(f'Der Zielname „{name}“ ist bereits belegt. Keine Datei wurde überschrieben.')
            occupied.add(key)
            moves[item['target']] = target
    return moves


def _scan(client, proof):
    arr.rescan(client, proof['title'], wait=True)
    return arr.confirm(client, proof['title'], proof['videos'], verified=True, wait=True)


def finish(client, config, proof, checkpoint, guard):
    """Persist the mapping before touching any provisional link and before rescanning."""
    files = proof['files']
    initial = initial_files(files)
    stage = proof.get('naming_stage', 'index')
    # A previous attempt may already have moved part of a season. Check ownership
    # without requiring Arr to have indexed either side of every pending change.
    arr.confirm_title(client, proof['title'])
    if stage == 'index':
        links.verify_links(config, initial)
        ids = _scan(client, proof)
    if stage in ('index', 'retarget') and rules(client, proof['title']) != proof['naming']:
        raise ClientError('Die Benennungsregeln haben sich geändert. Ursprüngliche Einstellungen prüfen.')
    if stage == 'index':
        proposals = _proposals(client, proof, ids)
        moves = _moves(config, files, proposals)
        proof.update(moves=moves, naming_stage='retarget' if moves else 'extras')
        checkpoint(proof)
    if proof['naming_stage'] == 'retarget':
        moves = proof['moves']
        guard([dict(i, target=moves.get(i['target'], i['target'])) for i in files])
        links.check_existing_extras(proof['videos'], moves)
        links.retarget(config, initial, moves)
        for item in files + proof['videos']:
            item['target'] = moves.get(item['target'], item['target'])
        proof.update(moves={}, naming_stage='rescan')
        checkpoint(proof)
    if proof['naming_stage'] == 'rescan':
        links.verify_links(config, initial)
        _scan(client, proof)
        proof['naming_stage'] = 'extras'
        checkpoint(proof)
    extras = [i for i in files if _defer(i)]
    if stage == 'extras':
        arr.confirm(client, proof['title'], proof['videos'], verified=True)
    if extras:
        guard(files)
        links.verify_links(config, initial)
        links.add_sidecars(config, extras)
        _scan(client, proof)
    links.verify_links(config, files)
    proof['names'] = [Path(i['target']).name for i in files if _new_video(i)]
    proof.pop('moves', None)
    proof.pop('naming_stage')
    proof.pop('naming')
    checkpoint(proof)
