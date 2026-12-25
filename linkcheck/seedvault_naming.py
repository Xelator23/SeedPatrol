"""Use Arr's own rename preview for newly indexed SeedVault files only."""

from pathlib import Path, PurePosixPath
import re

from . import seedvault_arr as arr, seedvault_links as links
from .clients import ClientError
from .scanner import _has_movie_file, _radarr_file
from .seedvault_hint import suggestion
from .seedvault_paths import VIDEO_EXTENSIONS


class MissingMovieLink(ClientError):
    """Offer a separate confirmation before recreating a removed library link."""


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


def _movie_ids(client, title, video):
    """All Radarr records must describe this exact reviewed file, including its size."""
    target = Path(video['target'])
    relative = target.relative_to(title['folder']).as_posix()
    ids = set()
    for row in arr.movie_files(client, title):
        file_id = row.get('id')
        if (not arr.identifier(file_id) or file_id in ids or row.get('movieId') != title['arr_id']
                or row.get('size') != video['size']
                or not (row.get('path') or row.get('relativePath'))
                or row.get('path') and row['path'] != str(target)
                or row.get('relativePath') and str(_relative(row['relativePath'])) != relative):
            raise ClientError('Radarr meldet abweichende Filmdateien. Bitte die Dateipfade in Radarr prüfen.')
        ids.add(file_id)
    return ids


def _movie_proposals(client, title, selected, rows):
    # A refresh and a rescan may have indexed the same path under distinct IDs.
    # Fold only an exact consensus, including the ID confirmed by GET movie/{id}.
    if len(selected) != 1:
        raise ClientError('Die Filmdatei für die Benennung ist nicht eindeutig.')
    file_id, video = next(iter(selected.items()))
    records = _movie_ids(client, title, video)
    if not rows and records == {file_id}:
        return []
    ids = set()
    paths = set()
    for row in rows:
        candidate = row.get('movieFileId')
        if not arr.identifier(candidate) or row.get('movieId') != title['arr_id']:
            raise ClientError('Ungültige Zuordnung im Benennungsvorschlag von Radarr.')
        ids.add(candidate)
        paths.add((_relative(row.get('existingPath')), _relative(row.get('newPath'))))
    if len(paths) != 1 or file_id not in ids or records != ids:
        raise ClientError('Radarr bestätigt die Benennung nicht eindeutig. Bitte die Dateipfade und '
                          'Benennungsvorschläge in Radarr prüfen und keine Datei löschen.')
    return [next(row for row in rows if row['movieFileId'] == file_id)]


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
        rows = client._list('api/v3/rename', params=params)
        if not series:
            rows = _movie_proposals(client, title, selected, rows)
        for row in rows:
            file_id = row.get(field)
            if not arr.identifier(file_id) or row.get(owner) != title['arr_id']:
                raise ClientError('Ungültige Zuordnung im Benennungsvorschlag der Bibliothek.')
            if file_id not in selected:
                continue  # Other Sonarr episodes in the same season.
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


def completed_movie(client, config, proof, video, files):
    """Read-only check of a later successful import, even after Radarr renamed the file."""
    title = proof['title']
    row = arr.confirm_title(client, title)
    data, path = _radarr_file(row)
    if (not path or not _has_movie_file(row, data) or Path(path).parent != Path(title['folder'])
            or not arr.identifier(data.get('id'))):
        raise ClientError('Radarr bestätigt die aktuelle Filmdatei noch nicht eindeutig.')
    video['target'] = path
    if _movie_ids(client, title, video) != {data['id']}:
        raise ClientError('Radarr muss genau eine passende Filmdatei bestätigen.')
    for item in files:
        if item['kind'] == 'video':
            if item['source'] != video['source']:
                raise ClientError('Die Filmdatei gehört nicht zur offenen Übernahme.')
            item['target'] = path
    links.verify_links(config, files)
    if rules(client, title) != proof['naming'] or client._list('api/v3/rename', params={'movieId': title['arr_id']}):
        raise ClientError('Radarr bestätigt die endgültige Benennung noch nicht.')
    return Path(path).name


def _restore_movie(client, config, proof, initial, row, guard, restore_link):
    title = proof['title']
    if len(proof['videos']) != 1:
        return
    video = proof['videos'][0]
    item = next((i for i in initial if _new_video(i) and i['source'] == video['source']), None)
    if (not item or item.get('target_signature') is not None or item['target'] != video['target']
            or Path(item['target']) != Path(title['folder']) / Path(item['source']).name):
        return
    missing = links.missing_movie(config, item)
    if not missing:
        return
    if (row.get('hasFile') is not False or row.get('movieFileId') or row.get('movieFile')
            or arr.movie_files(client, title)):
        raise ClientError('Der Hardlink fehlt, aber Radarr meldet noch eine Filmdatei. '
                          'Bitte in Radarr nur diesen Film neu scannen und die Benennung erneut fortsetzen.')
    guard(initial)
    if not restore_link:
        raise MissingMovieLink('Der Film-Hardlink fehlt. Die ursprüngliche Torrent-Datei ist vorhanden. '
                               'Hardlink wiederherstellen und die Benennung für diesen Film fortsetzen?')
    links.apply_links(config, [missing], None)


def finish(client, config, proof, checkpoint, guard, *, restore_link=False):
    """Persist the mapping before touching any provisional link and before rescanning."""
    files = proof['files']
    initial = initial_files(files)
    stage = proof.get('naming_stage', 'index')
    # A previous attempt may already have moved part of a season. Check ownership
    # without requiring Arr to have indexed either side of every pending change.
    title = proof['title']
    movie = title['library'] == 'radarr'
    row = arr.confirm_title(client, title)
    if stage in ('index', 'retarget') and rules(client, proof['title']) != proof['naming']:
        raise ClientError('Die Benennungsregeln haben sich geändert. Ursprüngliche Einstellungen prüfen.')
    if stage == 'index':
        if movie:
            _restore_movie(client, config, proof, initial, row, guard, restore_link)
        links.verify_links(config, initial)
        if movie and row.get('movieFile'):
            ids = arr.confirm(client, title, proof['videos'], verified=True)
        else:
            ids = _scan(client, proof)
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
    if movie:
        ids = arr.confirm(client, title, proof['videos'], verified=True)
        for video in proof['videos']:
            if _movie_ids(client, title, video) != {ids[video['source']]}:
                raise ClientError('Radarr bestätigt noch keinen einzelnen Dateieintrag für den Film. '
                                  'Bitte keine Datei löschen. Den Film in Radarr neu scannen und fortsetzen.')
    links.verify_links(config, files)
    proof['names'] = [Path(i['target']).name for i in files if _new_video(i)]
    proof.pop('moves', None)
    proof.pop('naming_stage')
    proof.pop('naming')
    checkpoint(proof)
