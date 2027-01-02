"""Read-only pairing of Sonarr episode files. The shared piece reader proves content."""

from collections import defaultdict
from pathlib import Path, PurePosixPath
import re

from .candidate_files import Choices, assemble
from .clients import ClientError
from .repair_plan import _SUBTITLE, _VIDEO, _language_suffix, _sample, _sidecar_suffix
from .scanner import _FileError, _check_cancel, _radarr_file
from .torrent_meta import MAX_FILES


# An explicit episode token constrains a pairing, but never proves the bytes.
# Untagged releases still work when size and source scope are unambiguous.
_SEASON = re.compile(r'(?<![a-z0-9])(?:s|season[ ._-]*|staffel[ ._-]*)(\d{1,4})(?![a-z0-9])', re.I)
_SEASON_RANGE = re.compile(r'(?<![a-z0-9])(?:s|seasons?[ ._-]*|staffel(?:n)?[ ._-]*)'
                           r'(\d{1,4})\s*[-–]\s*s?(\d{1,4})(?![a-z0-9])', re.I)
_EPISODE = re.compile(r'(?<![a-z0-9])(?:s(\d{1,4})[ ._-]*e|(\d{1,2})x|e)'
                      r'(\d{1,6})((?:[ ._-]?e\d{1,6}|-\d{1,6})*)(?![a-z0-9])', re.I)


def _release_hint(relative, season=None):
    """Recognize S02E03, S02E03E04, S02E03-04, S02E03-E04, 2x03 and E03."""
    hint = None
    for part in relative.parts:
        part = part.replace('–', '-')
        for value in _SEASON.findall(part):
            if season is not None and int(value) != season:
                raise ClientError('Der Torrent enthält eine andere Staffel.')
            season = int(value)
        for s, x, first, tail in _EPISODE.findall(part):
            if s or x:
                if season is not None and int(s or x) != season:
                    raise ClientError('Der Torrent enthält eine andere Staffel.')
                season = int(s or x)
            numbers = {int(first)}
            for separator, value in re.findall(r'([ ._-]?[eE]?)(\d+)', tail):
                n = int(value)
                if n <= max(numbers) or n - int(first) >= MAX_FILES:
                    raise ClientError('Die Mehrfachfolge im Torrent ist nicht eindeutig.')
                if separator.startswith('-'):
                    numbers.update(range(max(numbers) + 1, n + 1))
                else:
                    numbers.add(n)
            if hint is not None and numbers != hint:
                raise ClientError('Widersprüchliche Folgenangaben im Torrent.')
            hint = numbers
    return season, hint


def _hint(relative, season):
    return _release_hint(relative, season)[1]


def _scope_hint(relative, season):
    """A collection folder such as Show.S01-S03 bounds each child's explicit season."""
    root, *children = relative.parts
    bounds = _SEASON_RANGE.findall(root) if children else []
    if bounds:
        relative = PurePosixPath(_SEASON_RANGE.sub('_', root), *children)
    season, numbers = _release_hint(relative, season)
    if bounds:
        first, last = map(int, bounds[0])
        if (len(bounds) != 1 or first >= last or season is not None and not first <= season <= last
                or season is None and (numbers or relative.suffix.casefold() != '.nfo')):
            raise ClientError('Die Staffel des Torrents ist nicht eindeutig oder außerhalb des angegebenen Bereichs.')
    return relative, season, numbers


def _numbers(row):
    episodes = row.get('episodes')
    if not isinstance(episodes, list) or not episodes:
        raise ClientError('Sonarr meldet keine eindeutige Folge für die Datei.')
    seen, numbers = set(), set()
    for ep in episodes:
        if (not isinstance(ep, dict) or type(ep.get('id')) is not int or ep['id'] <= 0
                or type(ep.get('number')) is not int or ep['number'] < 0
                or type(ep.get('season', row['season'])) is not int or ep.get('season', row['season']) != row['season']
                or ep['id'] in seen or ep['number'] in numbers):
            raise ClientError('Sonarr meldet widersprüchliche oder doppelte Folgen.')
        seen.add(ep['id'])
        numbers.add(ep['number'])
    return seen, numbers


def _video_sources(paths, movie, library, expected_path, hints, cancel):
    from .torrent_import_plan import _absolute

    selected = _absolute(_radarr_file(movie)[1], 'Sonarr-Datei')
    if (type(movie.get('series_id')) is not int or movie['series_id'] <= 0
            or type(movie.get('id')) is not int or movie['id'] <= 0
            or type(movie.get('season')) is not int or movie['season'] < 0
            or movie.get('hasFile') is False or selected != _absolute(expected_path, 'Gespeicherte Sonarr-Datei')
            or not selected.is_relative_to(paths.movies) or selected.parent == paths.movies):
        raise ClientError('Die Sonarr-Zuordnung hat sich geändert. Zuerst neu scannen.')

    files, identities, episodes, numbers = {}, set(), set(), set()
    file_ids, file_paths = set(), set()
    tagged = all(hints)
    other_folders = set()
    for row in library:
        _check_cancel(cancel)
        if (not isinstance(row, dict) or type(row.get('series_id')) is not int
                or row['series_id'] != movie['series_id'] or type(row.get('season')) is not int):
            raise ClientError('Die Dateien gehören nicht eindeutig zu derselben Serie.')
        file, name = _radarr_file(row)
        if not name or Path(name).parent != selected.parent or row['season'] != movie['season']:
            if row.get('id') == movie['id'] or (name and Path(name) == selected):
                raise ClientError('Die ausgewählte Sonarr-Datei ist nicht eindeutig.')
            if name and Path(name).parent != selected.parent and Path(name).is_relative_to(selected.parent):
                other_folders.add(Path(name).parent)
            continue
        path = _absolute(name, 'Sonarr-Datei')
        if (type(row.get('id')) is not int or row['id'] <= 0 or row['id'] in file_ids or path in file_paths
                or file.get('id', row['id']) != row['id'] or row.get('hasFile') is False
                or path.suffix.casefold() not in _VIDEO or _sample(path.relative_to(paths.movies))):
            raise ClientError('Ungültige oder mehrfache Sonarr-Dateizuordnung.')
        ids, nums = _numbers(row)
        if row['id'] == movie['id'] and (path != selected or movie.get('episodes') != row['episodes']):
            raise ClientError('Die Sonarr-Folgenzuordnung hat sich geändert. Zuerst neu scannen.')
        if episodes & ids or numbers & nums:
            raise ClientError('Sonarr meldet dieselbe Folge oder Datei mehrfach.')
        file_ids.add(row['id'])
        file_paths.add(path)
        episodes.update(ids)
        numbers.update(nums)
        # With one video an anchored import can only match the selected file.
        if (len(hints) == 1 and row['id'] != movie['id']) or (tagged and nums not in hints):
            continue
        source = paths.source(path)
        if source.identity in identities:
            raise ClientError('Sonarr meldet dieselbe Datei mehrfach.')
        files[row['id']] = (source, nums)
        identities.add(source.identity)
    if movie['id'] not in files:
        raise ClientError('Die ausgewählte Datei fehlt in Sonarr.')
    return files, other_folders


def _tail(sidecar, video):
    head = sidecar.stem[:len(video.stem)]
    tail = sidecar.stem[len(head):]
    if head.casefold() == video.stem.casefold() and (not tail or tail[0] in '. _-' and _language_suffix(tail)):
        return tail
    return None


def _sidecar(relative, length, inventory, pairs, season):
    """Limit local and linked alternatives to the relevant season and episodes."""
    suffix = relative.suffix.casefold()
    hint = _hint(relative, season)
    names = {relative.name.casefold()}
    if hint and not any(hint == nums for _, nums in pairs.values()):
        raise ClientError('Eine Begleitdatei gehört zu einer anderen Folge.')
    owners = []
    for video, (source, nums) in pairs.items():
        tail = _tail(relative, video)
        if tail is None and len(pairs) == 1 and suffix in _SUBTITLE:
            tail = _sidecar_suffix(relative, video, [video])
        if tail is not None:
            if hint and hint != nums:
                raise ClientError('Die Begleitdatei passt nicht zur angegebenen Folge.')
            owners.append(source.path)
            names.add((source.path.stem + tail + suffix).casefold())
    if len(owners) > 1:
        raise ClientError('Die Begleitdatei passt zu mehreren Folgen.')

    allowed = owners or [source.path for source, nums in pairs.values() if not hint or hint == nums]
    candidates = Choices(relative, length, names)
    candidates.allowed_videos = {source.identity for source, _ in pairs.values() if source.path in allowed}
    foreign = [v for v in inventory if v.path.suffix.casefold() in _VIDEO
               and v.path not in allowed and not _sample(Path(v.path.parent.name, v.path.name))]
    for file in inventory:
        if file.path.suffix.casefold() != suffix:
            continue
        if any(source.identity == file.identity for source, _ in pairs.values()):
            continue
        try:
            _, numbers = _release_hint(PurePosixPath(file.path.name), season)
        except ClientError:
            continue
        if ((numbers and not any(nums == numbers and source.path in allowed for source, nums in pairs.values()))
                or any(_tail(file.path, video.path) is not None for video in foreign)):
            if file.path.name.casefold() in names:
                raise ClientError('Die Begleitdatei gehört zu einer anderen Videodatei.')
            continue
        candidates.add(file, sample=_sample(Path(file.path.parent.name, file.path.name)))
    return candidates


def _videos(metadata):
    videos = {}
    for item in metadata['files']:
        relative = PurePosixPath(item['relative_path'])
        extension = relative.suffix.casefold()
        if extension in _VIDEO and not _sample(relative):
            videos[relative] = item['length']
    if not videos:
        raise ClientError('Der Torrent enthält keine Episodendatei.')
    return videos


def _sidecar_inventory(paths, folder, other_folders, cancel):
    from .torrent_import_plan import _inventory

    inventory = []
    folders = {'subs', 'subtitles', 'nfo', 'nfos', 'sample', 'samples', 'extras', 'proof', 'proofs'}
    for file in _inventory(paths, folder, other_folders, cancel):
        subpath = file.path.relative_to(folder)
        if all(part.casefold() in folders or _language_suffix(part) for part in subpath.parts[:-1]):
            inventory.append(file)
    return inventory


def _pair_video(relative, length, matches, used):
    from .torrent_import_plan import _ContentMismatch

    if not matches or length <= 0:
        raise ClientError('Keine passende Sonarr-Folge für eine Videodatei im Torrent.')
    same_size = [pair for pair in matches if pair[0].st.st_size == length]
    if not same_size:
        raise _ContentMismatch('Die Größe einer Episodendatei weicht vom Torrent ab.',
                               [source for source, _ in matches], video=str(relative))
    if len(same_size) != 1 or same_size[0][0].identity in used:
        raise ClientError('Die Torrentdateien lassen sich den Folgen nicht eindeutig zuordnen.')
    used.add(same_size[0][0].identity)
    return same_size[0]


def match_series_sources(paths, metadata, movie, library, expected_path, cancel):
    """Map one episode file or a pack to the same Sonarr season folder, in torrent order."""
    _check_cancel(cancel)
    videos = _videos(metadata)

    hints = {video: _hint(video, movie.get('season')) for video in videos}
    sources, other_folders = _video_sources(paths, movie, library, expected_path, hints.values(), cancel)
    selected, _ = sources[movie['id']]
    pairs, used = {}, set()
    for relative, length in videos.items():
        _check_cancel(cancel)
        hint = hints[relative]
        matches = [(source, nums) for source, nums in sources.values() if not hint or hint == nums]
        pairs[relative] = _pair_video(relative, length, matches, used)
    if selected.identity not in used:
        raise ClientError('Der Torrent enthält die ausgewählte Episodendatei nicht.')

    inventory = []
    if len(videos) < len(metadata['files']):
        inventory = _sidecar_inventory(paths, selected.path.parent, other_folders, cancel)
    return assemble(paths, metadata, {rel: pair[0] for rel, pair in pairs.items()},
                    lambda rel, length: _sidecar(rel, length, inventory, pairs, movie['season']), cancel)


def _special_part(relative):
    """Only explicit S00E… / 0x… numbering can override a pack's season."""
    for index, part in enumerate(relative.parts):
        if any((s or x) and int(s or x) == 0 for s, x, _, _ in _EPISODE.findall(part)):
            return index
    return None


def _pack_hint(relative, season, regular_seasons):
    """Ignore a containing season label only for a special accompanying that season."""
    index = _special_part(relative)
    if index is not None and regular_seasons and not _SEASON_RANGE.search(relative.parts[0]):
        parent = PurePosixPath(*relative.parts[:index])
        outer, episode = _release_hint(parent, season)
        if episode is None and (outer is None or outer in regular_seasons):
            # Parsing the child again rejects contradictory numbers in the file
            # itself. Only hints change; the original torrent path is immutable.
            return _scope_hint(PurePosixPath(*relative.parts[index:]), 0)
    return _scope_hint(relative, season)


def _scope_candidates(paths, library, scope, videos, hints, cancel):
    """Index relevant live files by explicit release hints, without choosing an anchor."""
    from .torrent_import_plan import _absolute

    requested = defaultdict(list)
    for relative, (_, season, numbers) in hints.items():
        requested[season, frozenset(numbers) if numbers else None].append(relative)
    include_specials = any(season == 0 for season, _ in requested)

    root = None
    candidates, seasons, folders = defaultdict(list), {}, set()
    file_ids, file_paths, episode_ids, episode_numbers = set(), set(), set(), set()
    for row in library:
        _check_cancel(cancel)
        if (not isinstance(row, dict) or type(row.get('series_id')) is not int
                or row['series_id'] != scope['series_id'] or type(row.get('season')) is not int
                or row['season'] < 0):
            raise ClientError('Die Dateien gehören nicht eindeutig zur gewählten Serie.')
        folder = _absolute(row.get('path'), 'Sonarr-Serienordner')
        if (folder == paths.movies or not folder.is_relative_to(paths.movies)
                or root is not None and root != folder):
            raise ClientError('Die Serie muss einen eigenen, eindeutigen Ordner innerhalb des Serienpfads haben.')
        root = folder
        record, name = _radarr_file(row)
        if not name:
            continue
        path = _absolute(name, 'Sonarr-Datei')
        if not path.is_relative_to(root) or path == root:
            raise ClientError('Eine Folgendatei liegt außerhalb des gewählten Serienordners.')
        folders.add(path.parent)
        season = row['season']
        if 'season' in scope and season != scope['season'] and not (season == 0 and include_specials):
            continue
        if (type(row.get('id')) is not int or row['id'] <= 0 or row['id'] in file_ids or path in file_paths
                or record.get('id', row['id']) != row['id'] or row.get('hasFile') is False):
            raise ClientError('Ungültige oder mehrfache Sonarr-Dateizuordnung.')
        ids, nums = _numbers(row)
        keys = {(season, number) for number in nums}
        if episode_ids & ids or episode_numbers & keys:
            raise ClientError('Sonarr meldet dieselbe Folge mehrfach.')
        file_ids.add(row['id'])
        file_paths.add(path)
        episode_ids.update(ids)
        episode_numbers.update(keys)

        # A tagged episode is always checked on disk. Untagged releases only
        # require a stat for potentially matching lengths or unknown metadata.
        eligible = []
        size = record.get('size')
        for s in (season, None):
            eligible.extend(requested.get((s, frozenset(nums)), ()))
            eligible.extend(rel for rel in requested.get((s, None), ())
                            if type(size) is not int or size <= 0 or size == videos[rel])
        if not eligible:
            continue
        if path.suffix.casefold() not in _VIDEO or _sample(path.relative_to(root)):
            raise ClientError('Sonarr meldet eine ungültige Episodendatei.')
        try:
            source = paths.source(path)
        except FileNotFoundError:
            continue
        except _FileError:
            # An unrelated stale entry with unknown size needn't prevent a
            # match. A required file will still fail the mandatory pairing.
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            raise
        seasons[path] = season
        for relative in eligible:
            candidates[relative].append((source, nums))
    return candidates, seasons, folders, root


def match_scoped_sources(paths, metadata, library, scope, cancel):
    """Pair a release to a series or season, with every video mandatory and no anchor."""
    from .series_scope import validate_series_scope

    _check_cancel(cancel)
    scope = validate_series_scope(scope)
    videos = _videos(metadata)
    selected = scope.get('season')
    hints = {rel: _scope_hint(rel, selected) for rel in videos if _special_part(rel) is None}
    regular = {season for _, season, _ in hints.values() if season}
    for rel in videos:
        if rel not in hints:
            hints[rel] = _pack_hint(rel, selected, regular)
    candidates, seasons, folders, root = _scope_candidates(paths, library, scope, videos, hints, cancel)
    pairs, used = {}, set()
    for relative, length in videos.items():
        _check_cancel(cancel)
        _, season, numbers = hints[relative]
        if season == 0 and numbers and not candidates[relative]:
            label = 'S00' + ''.join(f'E{n:02d}' for n in sorted(numbers))
            raise ClientError(f'Special {label} fehlt in Sonarr oder ist nicht verfügbar.')
        pairs[relative] = _pair_video(relative, length, candidates[relative], used)

    inventories = {}

    def find_sidecar(relative, length):
        relative, season, nums = _pack_hint(relative, selected, regular)
        relevant = {video: pair for video, pair in pairs.items()
                    if season is None or seasons[pair[0].path] == season}
        if not relevant:
            raise ClientError('Eine Begleitdatei gehört zu einer anderen Staffel.')
        parents = {source.path.parent for source, numbers in relevant.values() if not nums or nums == numbers}
        include_root_nfo = (relative.suffix.casefold() == '.nfo' and season is None
                            and not nums and root not in parents)
        inventory = []
        for parent in parents | ({root} if include_root_nfo else set()):
            if parent not in inventories:
                # Never traverse another season while looking up an NFO in the series root.
                skip = {p for p in folders if p != parent and p.is_relative_to(parent)}
                inventories[parent] = _sidecar_inventory(paths, parent, skip, cancel)
            inventory.extend(file for file in inventories[parent]
                             if parent in parents or file.path.parent == root)
        return _sidecar(relative, length, inventory, relevant, season)

    return assemble(paths, metadata, {rel: pair[0] for rel, pair in pairs.items()}, find_sidecar, cancel)
