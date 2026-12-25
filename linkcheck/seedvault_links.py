"""SeedVault transfers from one live torrent into a selected library."""

from collections import defaultdict
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import re

from .clients import ClientError
from .repair_fs import (_Directory, _content_stamp, _guard, _identity, _path, _roots,
                        _signature, execute_repair)
from .repair_plan import _Planner, _SUBTITLE, _VIDEO, _language_suffix, _sample, _sidecar_suffix
from .scanner import _FileError, _torrent_path
from .seedvault_paths import VIDEO_EXTENSIONS
from .seedvault_scan import _disc
from .seedvault_scan_names import _title, normalized
from .series_match import _EPISODE, _scope_hint, _tail
from .torrent_import_fs import _make_directories


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise ClientError('SeedVault-Übernahme abgebrochen.')


@contextmanager
def _errors():
    try:
        yield
    except _FileError as exc:
        raise ClientError(str(exc)) from None
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            raise ClientError('Kein Hardlink über Dateisystemgrenzen möglich.') from None
        if exc.errno == errno.EROFS:
            raise ClientError('Die Einbindung für die SeedVault-Übernahme ist schreibgeschützt.') from None
        code = errno.errorcode.get(exc.errno, 'OSERROR')
        raise ClientError(f'SeedVault-Dateizugriff fehlgeschlagen ({code}). Ordner und Rechte prüfen.') from None


def _catalog(files, save):
    result = {}
    for row in files:
        if not isinstance(row, dict) or not isinstance(row.get('name'), str):
            raise ClientError('Ungültiger Eintrag in der Torrent-Dateiliste.')
        path = _torrent_path(save, row['name'])
        if path == save or path in result:
            raise ClientError('Die Torrent-Dateiliste enthält keinen eindeutigen Dateipfad.')
        result[path] = row
    return {path: result[path] for path in sorted(result)
            if not _sample(path.relative_to(save)) and not any(
                name.casefold() in {'bdmv', 'video_ts'} for name in path.relative_to(save).parts)}


def _paths(config, item):
    source_root, target_root = _roots(config, item['library'])
    source = _path(item['source'], source_root)
    target = _path(item['target'], target_root)
    ext = source.suffix.casefold()
    if (ext != target.suffix.casefold() or not (
            (item['kind'] == 'video' and ext in VIDEO_EXTENSIONS)
            or (item['kind'] == 'nfo' and ext == '.nfo' and source.name == target.name)
            or (item['kind'] == 'subtitle' and ext in _SUBTITLE))):
        raise ClientError('Unzulässige Dateiart oder Dateiumbenennung in der SeedVault-Übernahme.')
    return source, target, target_root


def _inspect(config, item):
    source, target, root = _paths(config, item)
    _Planner.directory(source.parent)
    with _Directory(source.parent) as folder:
        original = folder.stat(source.name)
    if original is None or original.st_size <= 0 or original.st_size != item['size']:
        raise ClientError('Die Torrent-Datei fehlt oder hat eine andere Größe.')
    # A title/season directory may not exist yet. Never create the configured
    # library root on an absent mount, even if its parent is writable.
    parent = target.parent
    while True:
        try:
            _Planner.directory(parent)
            break
        except FileNotFoundError:
            if parent == root:
                raise ClientError('Der freigegebene Bibliotheksordner fehlt.') from None
            parent = parent.parent
    with _Directory(parent) as folder:
        if original.st_dev != folder.identity[0]:
            raise ClientError('Quelle und Ziel liegen auf verschiedenen Dateisystemen.')
        existing = folder.stat(target.name) if parent == target.parent else None
    return original, existing


def _prepare(config, item, row, video=None):
    if (not row or row.get('priority') == 0 or type(row.get('progress')) not in (int, float) or row['progress'] != 1
            or type(row.get('size')) is not int or row['size'] != item['size']):
        raise ClientError('Die Datei ist im Torrent nicht vollständig oder fehlt in der Dateiliste.')
    source, target = _inspect(config, item)
    same = target is not None and _identity(source) == _identity(target) and source.st_nlink >= 2
    item.update(source_signature=_signature(source), target_signature=_signature(target) if target else None,
                stamp=list(_content_stamp(source)), action='linked' if same else 'link')
    if video is not None:
        status = video['status']
        if (status not in {'missing', 'unlisted', 'copy', 'linked'}
                or status == 'linked' and not same
                or video.get('source_signature') and video['source_signature'] != item['source_signature']
                or video.get('target_signature') and video['target_signature'] != item['target_signature']):
            raise ClientError('Die Videozuordnung hat sich geändert. SeedVault erneut abgleichen.')
        if status == 'copy':
            # The scanner established equality for this exact pair. The existing
            # journalled repair will rehash both files before replacing the copy.
            if (not target or target.st_nlink != 1 or source.st_size != target.st_size
                    or not video.get('source_signature') or not video.get('target_signature')
                    or not re.fullmatch('[0-9a-f]{64}', video.get('sha256') or '')
                    or type(video.get('movie_id')) is not int or video['movie_id'] <= 0):
                raise ClientError('Die Kopie hat weitere Hardlinks oder keinen gültigen SHA-256-Nachweis.')
            item.update(action='replace', movie_id=video['movie_id'], sha256=video['sha256'])
            return
    if target is not None and not same:
        raise ClientError('Ziel bereits belegt. Die vorhandene Datei bleibt unverändert.')


def _episode_suffix(sidecar, video):
    """Match e.g. S01E02.de.forced.srt to Show.S01E02.1080p.mkv."""
    token = _EPISODE.search(sidecar.stem)
    if not token:
        return None
    prefix = sidecar.stem[:token.start()].casefold()
    suffix = sidecar.stem[token.end():]
    if prefix and not video.stem.casefold().startswith(prefix):
        return None
    if not suffix or suffix[0] in '. _-' and _language_suffix(suffix):
        return suffix
    return None


def _include_language(sidecar, video, suffix):
    """Keep the language in paths like Subs/de/Release.forced.srt."""
    parent = sidecar.parent
    if (parent == video.parent or not _language_suffix(parent.name)
            or not any(p.casefold() in {'subs', 'subtitles'} for p in parent.parts)):
        return suffix
    tokens = re.split(r'[ ._-]+', suffix.casefold())
    prefix = [p for p in re.split(r'[ ._-]+', parent.name) if p and p.casefold() not in tokens]
    return ('.' + '.'.join(prefix) if prefix else '') + suffix


def _movie_sidecar_target(sidecar, folder):
    """Keep the original filename and the subtitle tree, without the release directory."""
    for index, part in enumerate(sidecar.parts[:-1]):
        if part.casefold() in {'subs', 'subtitles', 'untertitel'}:
            return folder.joinpath(*sidecar.parts[index:])
    return folder / sidecar.name


def _sidecar_target(sidecar, videos, selected, series, *, item=None):
    """Resolve against *all* torrent videos, even for a single selected episode."""
    is_nfo = sidecar.suffix.casefold() == '.nfo'
    season, episodes = _scope_hint(sidecar, None)[1:] if series else (None, None)
    title, year = _title(sidecar.stem)
    # A release-specific sidecar belongs to that release, even if it is
    # located closer to a different video or the release wasn't selected.
    named = [path for path in videos if _tail(sidecar, path) is not None]
    candidates = []
    for path in named or videos:
        if not named and title:
            owner, released = _title(path.stem)
            if owner and (normalized(owner) != normalized(title) or year and released and year != released):
                continue
        if series and (season is not None or episodes):
            if path in selected:
                number, numbers = selected[path]['season'], set(selected[path]['episodes'])
            else:
                _, number, numbers = _scope_hint(path, None)
            if season is not None and number != season or episodes and episodes != numbers:
                continue
        candidates.append(path)
    # Prefer the nearest video directory (including nested Subs folders).
    for parent in sidecar.parents:
        local = [path for path in candidates if path.parent == parent]
        if local:
            candidates = local
            break
    if not candidates:
        raise ClientError('Kein passender Titel oder keine passende Folge für die Begleitdatei.')
    if not any(path in selected for path in candidates):
        return None
    if len(candidates) == 1:
        path = candidates[0]
        target = Path(selected[path]['target'])
        if is_nfo and (named or episodes or sidecar.parent == path.parent
                       or sidecar.parent in path.parents or path.parent in sidecar.parents):
            return target.with_name(sidecar.name)
        if is_nfo:
            raise ClientError('Die NFO liegt außerhalb des zugehörigen Release-Ordners.')
        suffix = _sidecar_suffix(sidecar, path, candidates)
        if suffix is None and episodes:
            suffix = _episode_suffix(sidecar, path)
        if suffix is not None:
            suffix = _include_language(sidecar, path, suffix)
            if item is not None:
                item.update(video_source=selected[path]['source'], subtitle_suffix=suffix + sidecar.suffix)
            return target.with_name(target.stem + suffix + sidecar.suffix)
    if series and is_nfo and not episodes and not named and season is not None:
        # A season NFO goes to the common season directory once.
        owners = {(selected[path].get('key'), Path(selected[path]['target']).parent)
                  for path in candidates if path in selected}
        if len(owners) == 1:
            return next(iter(owners))[1] / sidecar.name
    raise ClientError('Begleitdatei nicht eindeutig einem Video zuzuordnen.')


def _check_sidecars(items):
    destinations, pairs = defaultdict(list), defaultdict(list)
    for item in items:
        if item['target']:
            destinations[item['target'].casefold()].append(item)
        path = Path(item['source'])
        if path.suffix.casefold() in {'.idx', '.sub'}:
            pairs[str(path.with_suffix('')).casefold()].append(item)
    for group in destinations.values():
        if len(group) > 1:
            for item in group:
                item.update(action='skip', reason='Mehrere Begleitdateien haben denselben Zielnamen.')
    for group in pairs.values():
        if (len(group) != 2 or any(item['action'] == 'skip' for item in group)
                or {Path(item['source']).suffix.casefold() for item in group} != {'.idx', '.sub'}
                or len({Path(item['target']).with_suffix('') for item in group}) != 1):
            for item in group:
                item.update(action='skip', reason=item['reason'] or 'IDX und SUB nur als vollständiges Paar übernehmen.')


def plan_links(config, videos, torrent_files, save_path, cancel):
    """Build a deterministic, JSON-safe plan without creating any files."""
    if not videos:
        raise ClientError('Keine Videodatei für die SeedVault-Übernahme ausgewählt.')
    library = videos[0]['library']
    source_root, _ = _roots(config, library)
    save = _path(save_path)
    if not save.is_relative_to(source_root):
        raise ClientError('Der Speicherpfad liegt außerhalb des Torrent-Ordners.')
    with _errors():
        files = _catalog(torrent_files, save)
        selected, targets, plan = {}, set(), []
        for video in sorted(videos, key=lambda row: row['source']):
            _check(cancel)
            source = _path(video['source'], save)
            relative = source.relative_to(save)
            target = video['target']
            if (video['library'] != library or relative in selected or target.casefold() in targets):
                raise ClientError('Uneindeutige Videozuordnung für die SeedVault-Übernahme.')
            selected[relative] = video
            targets.add(target.casefold())
            item = dict(kind='video', source=str(source), target=target, library=library,
                        size=video['size'], reason='')
            _prepare(config, item, files.get(source), video)
            plan.append(item)
        paths = [path.relative_to(save) for path in files if path.suffix.casefold() in _VIDEO]
        # Count all videos in the torrent, including unselected files. A single
        # movie needs no filename match, and its extras never follow video renames.
        movie_folder = None
        if (library == 'radarr' and len(paths) == 1 and paths[0] in selected
                and not any(_disc(Path(row['name'].replace('\\', '/')), '') for row in torrent_files)):
            movie_folder = Path(selected[paths[0]]['target']).parent
        video_ids = {tuple(item['stamp'][:2]) for item in plan}
        extras = []
        for source, row in files.items():
            _check(cancel)
            ext = source.suffix.casefold()
            if ext != '.nfo' and ext not in _SUBTITLE:
                continue
            item = dict(kind='nfo' if ext == '.nfo' else 'subtitle', source=str(source), target='',
                        size=row.get('size'), library=library, reason='')
            try:
                with _errors():
                    relative = source.relative_to(save)
                    if movie_folder is not None:
                        target = _movie_sidecar_target(relative, movie_folder)
                    else:
                        target = _sidecar_target(relative, paths, selected, library == 'sonarr', item=item)
                    if target is None:
                        continue
                    item['target'] = str(target)
                    _prepare(config, item, row)
                    if tuple(item['stamp'][:2]) in video_ids:
                        raise ClientError('Die Begleitdatei verweist auf eine Videodatei.')
            except ClientError as exc:
                item.update(action='skip', reason=str(exc))
            extras.append(item)
        _check_sidecars(extras)
        return plan + extras


def _active(plan):
    entries = [item for item in plan if item['action'] != 'skip']
    if not any(item['kind'] == 'video' for item in entries):
        raise ClientError('Keine Videodatei für die SeedVault-Übernahme ausgewählt.')
    return entries


def verify_links(config, plan):
    """Revalidate both ends after linking and again before moving the category."""
    with _errors():
        for item in _active(plan):
            source, target = _inspect(config, item)
            if (not target or source.st_nlink < 2 or target.st_nlink < 2
                    or list(_content_stamp(source)) != item['stamp']
                    or _content_stamp(target) != _content_stamp(source)):
                raise ClientError('Der Hardlink zur ursprünglichen SeedVault-Datei ist nicht bestätigt.')


def missing_movie(config, item):
    """Revalidate the original inode, allowing ctime to change as links come and go."""
    with _errors():
        source, target = _inspect(config, item)
        if target is not None:
            return None
        if list(_content_stamp(source)) != item['stamp']:
            raise ClientError('Die Torrent-Datei hat sich geändert. Kein Hardlink wurde erstellt.')
        folder = Path(item['target']).parent
        if folder.is_dir() and any(p.suffix.casefold() in _VIDEO for p in folder.iterdir()):
            raise ClientError('Im Filmordner liegt bereits eine Videodatei. Bitte die Zuordnung prüfen.')
        return dict(item, source_signature=_signature(source))


def check_existing_extras(videos, moves):
    """Arr may clean up associated extras when a provisional path disappears."""
    with _errors():
        for video in videos:
            if video['target'] not in moves:
                continue
            old = Path(video['target'])
            with _Directory(old.parent) as folder:
                if folder.stat(old.name) is None:
                    continue
                for path in old.parent.iterdir():
                    if path.suffix.casefold() not in _SUBTITLE and path.suffix.casefold() != '.nfo':
                        continue
                    if video['library'] == 'sonarr':
                        _, season, numbers = _scope_hint(Path(path.name), None)
                        if season is not None and season != video['season']:
                            continue
                        if numbers and not numbers.intersection(video['episodes']):
                            continue
                        if not numbers and not path.stem.casefold().startswith(old.stem.casefold()):
                            continue
                    raise ClientError(f'„{path.name}“ liegt bereits im Zielordner. Vor der Umbenennung '
                                      'die Zuordnung dieser Begleitdatei prüfen.')


def add_sidecars(config, files):
    """Only add missing links after Arr has indexed the final video names."""
    with _errors():
        for item in files:
            source, target, root = _paths(config, item)
            if item['action'] != 'link' or item['kind'] not in ('nfo', 'subtitle'):
                raise ClientError('Ungültige Begleitdatei für die Übernahme.')
            with _Directory(source.parent) as src:
                original = src.stat(source.name)
                if original is None or list(_content_stamp(original)) != item['stamp']:
                    raise ClientError('Die Begleitdatei hat sich seit der Vorschau geändert.')
                _make_directories(root, target.parent, [])
                with _Directory(target.parent) as dst:
                    if dst.stat(target.name) is None:
                        dst.link(src, source.name, target.name)
                        dst.sync()
                    _guard(src, source.name, original)
                    _guard(dst, target.name, original)


def retarget(config, plan, moves):
    """Finish journalled name changes, including interrupted link/unlink pairs."""
    with _errors():
        for item in _active(plan):
            if item['target'] not in moves:
                continue
            source, old, _ = _paths(config, item)
            _, new, _ = _paths(config, dict(item, target=moves[item['target']]))
            if (item['action'] != 'link' or item['kind'] != 'video'
                    or new.parent != old.parent or old == new or old == source or new == source):
                raise ClientError('Nur neu erstellte Bibliothekslinks dürfen im Zielordner umbenannt werden.')
            with _Directory(source.parent) as src, _Directory(old.parent) as dst:
                original = src.stat(source.name)
                if original is None or list(_content_stamp(original)) != item['stamp']:
                    raise ClientError('Die Torrent-Datei hat sich vor der Umbenennung geändert.')
                previous = dst.stat(old.name)
                if previous is not None:
                    _guard(dst, old.name, original)
                    if dst.stat(new.name) is None:
                        dst.link(src, source.name, new.name)
                        dst.sync()
                _guard(dst, new.name, original)
                if previous is not None:
                    # The source and final link must survive removal of the temporary name.
                    if _guard(src, source.name, original).st_nlink < 3:
                        raise ClientError('Der neue Bibliothekslink ist nicht eindeutig bestätigt.')
                    _guard(dst, old.name, original)
                    dst.unlink(old.name)
                _guard(src, source.name, original)
                _guard(dst, new.name, original)


def _create(config, item, created, directories):
    source, target, root = _paths(config, item)
    _make_directories(root, target.parent, directories)
    with _Directory(source.parent) as src, _Directory(target.parent) as dst:
        original = src.stat(source.name)
        if original is None or _signature(original) != item['source_signature']:
            raise ClientError('Die Torrent-Datei hat sich seit der Vorschau geändert.')
        _guard(dst, target.name, None)
        dst.link(src, source.name, target.name)
        created.append((source, target, original))
        dst.sync()
        _guard(src, source.name, original)
        _guard(dst, target.name, original)


def _undo(created, directories):
    """Remove only paths created by this invocation that still point to the source."""
    for source, target, original in reversed(created):
        with _Directory(source.parent) as src, _Directory(target.parent) as dst:
            _guard(src, source.name, original)
            _guard(dst, target.name, original)
            dst.unlink(target.name)
            dst.sync()
    for path, identity in reversed(directories):
        with _Directory(path) as child:
            if child.identity != identity:
                raise ClientError('Ein neu erstellter Zielordner wurde ausgetauscht.')
        with _Directory(path.parent) as parent:
            if parent.fd is not None:
                os.rmdir(path.name, dir_fd=parent.fd)
            else:
                os.rmdir(path)
            parent.sync()


def apply_links(config, plan, cancel):
    """Create missing files without overwrite. Each copy repair owns its journal."""
    with _errors():
        entries = _active(plan)
        for item in entries:
            _check(cancel)
            source, target = _inspect(config, item)
            if (item['action'] not in {'link', 'linked', 'replace'}
                    or item['action'] == 'replace' and item['kind'] != 'video'
                    or _signature(source) != item['source_signature']
                    or (_signature(target) if target is not None else None) != item['target_signature']):
                raise ClientError('Quelle oder Ziel seit der Vorschau geändert. Erneut abgleichen.')
        created, directories = [], []
        try:
            for item in entries:
                _check(cancel)
                if item['action'] == 'link':
                    _create(config, item, created, directories)
            # Do additive writes first. Existing copies are replaced only by the
            # regular, recoverable, SHA-checked transaction per video.
            for item in entries:
                _check(cancel)
                if item['action'] == 'replace':
                    result = execute_repair(config, dict(library=item['library'], movie_id=item['movie_id'],
                                                         tracker_id='seedvault', files=[item]), None, cancel)
                    if not result['verified']:
                        raise ClientError('Die Verknüpfung der Kopie wurde abgebrochen.')
            verify_links(config, plan)
        except Exception as exc:
            try:
                _undo(created, directories)
            except (OSError, ClientError):
                if getattr(exc, 'blocked', False):
                    raise exc
                raise ClientError('Übernahme fehlgeschlagen. Neu angelegte Pfade konnten nicht vollständig '
                                  'zurückgenommen werden. Bitte den Zielordner prüfen.') from None
            raise
