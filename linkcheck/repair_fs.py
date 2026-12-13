"""Journalled, opt-in replacement of Radarr or Sonarr copies by verified hardlinks.

No source contents, modes or ownership are changed. All media mutations use
private sibling names; Linux directory descriptors prevent symlink traversal.
"""

from contextlib import contextmanager, ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import threading
import uuid

from .clients import ClientError
from .config import validate_series_root
from .repair_plan import _VIDEO
from .scanner import _descriptor_matches


class RepairError(ClientError):
    """Safe error for an unsuccessful repair or unresolved recovery."""

    def __init__(self, message, blocked=False):
        super().__init__(message)
        self.blocked = bool(blocked)


class UnstableFileMetadata(RepairError):
    """The complete expected bytes were read, but timestamps were not stable."""

    def __init__(self, changed_fields):
        self.changed_fields = tuple(changed_fields)
        super().__init__('Dateimetadaten wurden während der SHA-Prüfung verändert; '
                         'der vollständig gelesene SHA-Inhalt stimmt überein.')


class _Cancelled(Exception):
    pass


_LOCK = threading.Lock()
_LINUX_DIR_FDS = os.name == 'posix'
_KINDS = {'video', 'subtitle', 'nfo'}
_HASH_RETRY_SECONDS = 0.5


def _identity(st):
    return [st.st_dev, st.st_ino]


def _signature(st):
    return 'sha256:' + json.dumps([st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns], separators=(',', ':'))


def _content_stamp(st):
    # link/rename/unlink can change ctime and nlink themselves. Content size and
    # mtime plus inode identity must still match our freshly hashed descriptor.
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def _path(value, root=None):
    if not isinstance(value, str) or not value or '\x00' in value:
        raise RepairError('Ungültiger Dateipfad im Reparaturplan.')
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts:
        raise RepairError('Reparaturpfade müssen absolut sein und innerhalb der freigegebenen Ordner liegen.')
    if root is not None:
        try:
            path.relative_to(root)
        except ValueError:
            raise RepairError('Ein Reparaturpfad liegt außerhalb des freigegebenen Ordners.') from None
        if path == root:
            raise RepairError('Ein Reparaturpfad bezeichnet keinen Dateinamen.')
    return path


def _check_dirs(path):
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        st = os.stat(current, follow_symlinks=False)
        if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode):
            raise RepairError('Symbolische Verknüpfungen und fehlende Zielordner sind für Reparaturen nicht zulässig.')
    return os.stat(path, follow_symlinks=False)


class _Directory:
    def __init__(self, path):
        self.path = path
        self.fd = None
        before = _check_dirs(path)
        if _LINUX_DIR_FDS:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            fd = os.open(path.anchor, flags)
            try:
                for part in path.parts[1:]:
                    next_fd = os.open(part, flags, dir_fd=fd)
                    os.close(fd)
                    fd = next_fd
                self.fd = fd
            except BaseException:
                os.close(fd)
                raise
            if _identity(os.fstat(self.fd)) != _identity(before):
                self.close()
                raise RepairError('Ein Verzeichnis wurde während der Prüfung geändert.')
        self.identity = _identity(before)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def verify(self):
        if _identity(_check_dirs(self.path)) != self.identity:
            raise RepairError('Ein Reparaturverzeichnis wurde zwischenzeitlich ausgetauscht.')

    def _args(self, name):
        if not name or Path(name).name != name or name in {'.', '..'}:
            raise RepairError('Ungültiger interner Reparaturdateiname.')
        self.verify()
        return (name, {'dir_fd': self.fd}) if self.fd is not None else (self.path / name, {})

    def stat(self, name):
        value, kwargs = self._args(name)
        try:
            st = os.stat(value, follow_symlinks=False, **kwargs)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(st.st_mode) or st.st_ino <= 0:
            raise RepairError('Eine Reparaturdatei ist keine reguläre Datei oder eine symbolische Verknüpfung.')
        return st

    def open(self, name, flags, mode=0o600):
        value, kwargs = self._args(name)
        return os.open(value, flags | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0), mode, **kwargs)

    def link(self, source_dir, source_name, target_name):
        self.verify()
        source_dir.verify()
        if self.fd is not None:
            os.link(source_name, target_name, src_dir_fd=source_dir.fd, dst_dir_fd=self.fd, follow_symlinks=False)
        else:
            os.link(source_dir.path / source_name, self.path / target_name, follow_symlinks=False)

    def replace(self, source, target):
        self.verify()
        if self.fd is not None:
            os.replace(source, target, src_dir_fd=self.fd, dst_dir_fd=self.fd)
        else:
            os.replace(self.path / source, self.path / target)
        self.sync()

    def unlink(self, name):
        value, kwargs = self._args(name)
        os.unlink(value, **kwargs)
        self.sync()

    def sync(self):
        if self.fd is not None:
            os.fsync(self.fd)


def _cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise _Cancelled()


def _emit(progress, phase, current=0, total=0, detail='', cancellable=True, **extra):
    if progress:
        progress(dict(phase=phase, current=current, total=total, detail=detail,
                      cancellable=cancellable, **extra))


def _hash(directory, name, expected_identity, digest, cancel=None, progress=None):
    before = directory.stat(name)
    if before is None or _identity(before) != expected_identity:
        raise RepairError('Eine geprüfte Datei fehlt oder wurde ausgetauscht.')
    fd = directory.open(name, os.O_RDONLY)
    try:
        opened = os.fstat(fd)
        if not _descriptor_matches(before, opened):
            raise RepairError('Eine Datei wurde während des Öffnens verändert.')
        hasher = hashlib.sha256()
        done = 0
        while True:
            _cancel(cancel)
            data = os.read(fd, 4 * 1024 * 1024)
            if not data:
                break
            hasher.update(data)
            done += len(data)
            if progress:
                progress(done, before.st_size)
        after = directory.stat(name)
        descriptor_after = os.fstat(fd)
        actual_digest = hasher.hexdigest()
        if (after is None or _signature(after) != _signature(before)
                or _signature(descriptor_after) != _signature(opened) or done != before.st_size):
            # A matching digest does not make an unstable pass acceptable. It
            # only permits an explicitly opted-in caller to read it all again.
            # Identity/size changes and short reads are never retryable here.
            fields = ('st_dev', 'st_ino', 'st_size')
            same_file = (after is not None
                         and all(getattr(after, field) == getattr(before, field) for field in fields)
                         and all(getattr(descriptor_after, field) == getattr(opened, field) for field in fields))
            if same_file and done == before.st_size and actual_digest == digest:
                changed = [field for field in ('st_mtime_ns', 'st_ctime_ns')
                           if getattr(after, field) != getattr(before, field)
                           or getattr(descriptor_after, field) != getattr(opened, field)]
                if changed:
                    raise UnstableFileMetadata(changed)
            raise RepairError('Eine Datei wurde während der SHA-Prüfung verändert.')
        if actual_digest != digest:
            raise RepairError('Dateiinhalte stimmen nicht mit der bestätigten SHA-Prüfung überein.')
        return after
    finally:
        os.close(fd)


def hash_stable_file(directory, name, expected_identity, digest, cancel=None, progress=None):
    """Require a stable full SHA pass; retry timestamp-only churn at most once."""
    try:
        return _hash(directory, name, expected_identity, digest, cancel, progress)
    except UnstableFileMetadata:
        waiter = cancel if cancel is not None else threading.Event()
        waiter.wait(_HASH_RETRY_SECONDS)
        _cancel(cancel)
        return _hash(directory, name, expected_identity, digest, cancel, progress)


def _roots(config, library):
    if not getattr(config, 'repair_enabled', False):
        raise RepairError('Schreibende Hardlink-Reparaturen sind deaktiviert.')
    if library not in ('radarr', 'sonarr'):
        raise RepairError('Ungültige Bibliothek im Reparaturplan.')
    data = _path(config.data_root)
    source = _path(config.torrent_root, data)
    target = _path(config.series_root if library == 'sonarr' else config.movie_root, data)
    if library == 'sonarr':
        try:
            validate_series_root(data, target, Path(config.movie_root), source)
        except ValueError as exc:
            raise RepairError(str(exc)) from None
    if source == target or source in target.parents or target in source.parents:
        raise RepairError('Für Reparaturen müssen Torrent- und Medienordner getrennt sein.')
    return source, target


@contextmanager
def _journal_directory(config):
    if not getattr(config, 'repair_enabled', False):
        raise RepairError('Schreibende Hardlink-Reparaturen sind deaktiviert.')
    config_root = _path(config.config_dir)
    if not _LOCK.acquire(blocking=False):
        raise RepairError('Es läuft bereits eine Hardlink-Reparatur oder Wiederherstellung.')
    lock_fd = None
    try:
        with _Directory(config_root) as root:
            try:
                if root.fd is not None:
                    os.mkdir('repairs', 0o700, dir_fd=root.fd)
                else:
                    os.mkdir(root.path / 'repairs', 0o700)
                root.sync()
            except FileExistsError:
                pass
        with _Directory(config_root / 'repairs') as directory:
            lock_fd = directory.open('.lock', os.O_CREAT | os.O_RDWR)
            if _LINUX_DIR_FDS:
                import fcntl
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise RepairError('Eine andere Hardlink-Reparatur verwendet das Reparaturjournal.') from None
            yield directory
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
        _LOCK.release()


def _journals(directory):
    directory.verify()
    return sorted(name for name in os.listdir(directory.fd if directory.fd is not None else directory.path)
                  if name.endswith('.json'))


def _save(directory, journal):
    name = journal['id'] + '.json'
    temporary = journal['id'] + '-' + uuid.uuid4().hex + '.tmp'
    fd = directory.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    payload = json.dumps(journal, ensure_ascii=False).encode('utf-8')
    with os.fdopen(fd, 'wb') as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    # Windows does not allow rename of this file while our descriptor is open.
    directory.replace(temporary, name)


def _read(directory, name):
    if not re.fullmatch(r'[0-9a-f]{32}\.json', name) or directory.stat(name) is None:
        raise RepairError('Ein Reparaturjournal ist ungültig; weitere Schreibvorgänge sind gesperrt.')
    fd = directory.open(name, os.O_RDONLY)
    try:
        with os.fdopen(fd, 'r', encoding='utf-8', closefd=False) as handle:
            journal = json.load(handle)
    finally:
        os.close(fd)
    if (not isinstance(journal, dict) or journal.get('version') not in {1, 2, 3}
            or journal.get('library', 'radarr') != ('sonarr' if journal.get('version') == 3 else 'radarr')
            or (journal.get('version') == 1 and journal.get('remove_files'))
            or journal.get('id') + '.json' != name or journal.get('state') not in {'prepared', 'committing', 'committed'}):
        raise RepairError('Ein Reparaturjournal ist ungültig; manuelle Prüfung erforderlich.')
    return journal


def _entries(config, journal, stack):
    library = journal.get('library', 'radarr')
    source_root, target_root = _roots(config, library)
    files = journal.get('files')
    if not isinstance(files, list) or not 1 <= len(files) <= 200:
        raise RepairError('Der Reparaturplan enthält keine gültige Dateiliste.')
    if library == 'sonarr':
        if journal.get('roots') != [str(source_root), str(target_root)]:
            raise RepairError('Die freigegebenen Sonarr-Reparaturpfade haben sich geändert.')
        if len(files) != 1 or journal.get('remove_files'):
            raise RepairError('Bei Sonarr darf nur eine einzelne Videodatei repariert werden.')
    entries, targets = [], set()
    for index, item in enumerate(files):
        if not isinstance(item, dict) or item.get('kind') not in _KINDS:
            raise RepairError('Ungültige Dateiart im Reparaturplan.')
        source, target = _path(item.get('source'), source_root), _path(item.get('target'), target_root)
        if library == 'sonarr' and (item['kind'] != 'video' or target.suffix.casefold() not in _VIDEO
                                    or source.suffix.casefold() not in _VIDEO):
            raise RepairError('Die Sonarr-Reparatur erfordert eine Videodatei.')
        key = os.path.normcase(str(target))
        if key in targets:
            raise RepairError('Mehrere Dateien würden denselben Zielpfad verwenden.')
        targets.add(key)
        if not isinstance(item.get('sha256'), str) or not re.fullmatch('[0-9a-f]{64}', item['sha256']):
            raise RepairError('Eine bestätigte SHA-256-Prüfung fehlt im Reparaturplan.')
        expected_stage = f'.linkcheck-{journal["id"]}-{index}.new'
        expected_backup = f'.linkcheck-{journal["id"]}-{index}.bak'
        if item.get('stage') != expected_stage or item.get('backup') != expected_backup:
            raise RepairError('Ungültige temporäre Pfade im Reparaturjournal.')
        entry = dict(item, source_path=source, target_path=target)
        entry['source_dir'] = stack.enter_context(_Directory(source.parent))
        entry['target_dir'] = stack.enter_context(_Directory(target.parent))
        entries.append(entry)
    if sum(entry['kind'] == 'video' for entry in entries) != 1:
        raise RepairError('Eine Reparatur muss genau eine Videodatei enthalten.')
    return entries


def _removal_entries(config, journal, entries, stack):
    """Only explicitly planned old NFO names beside this exact video."""
    files = journal.get('remove_files', [])
    if not isinstance(files, list) or len(files) > 200:
        raise RepairError('Ungültige Liste alter NFO-Dateien.')
    _, target_root = _roots(config, journal.get('library', 'radarr'))
    video_parent = next(entry['target_path'].parent for entry in entries if entry['kind'] == 'video')
    key = lambda path: os.path.normcase(str(path))
    linked_paths = {key(entry['target_path']) for entry in entries}
    replacements = {key(entry['target_path']): entry for entry in entries if entry['kind'] == 'nfo'}
    removals, seen = [], set()
    for index, item in enumerate(files):
        if not isinstance(item, dict) or item.get('kind') != 'nfo':
            raise RepairError('Es dürfen ausschließlich ausdrücklich vorgesehene alte NFO-Dateien entfernt werden.')
        target = _path(item.get('target'), target_root)
        replacement = _path(item.get('replacement_target'), target_root)
        if (target.parent != video_parent or replacement.parent != video_parent
                or target.suffix.casefold() != '.nfo' or replacement.suffix.casefold() != '.nfo'
                or key(target) in linked_paths or key(target) in seen or key(replacement) not in replacements):
            raise RepairError('Alte und neue NFO müssen zum selben geplanten Filmordner gehören und unterschiedliche Namen haben.')
        if not isinstance(item.get('sha256'), str) or not re.fullmatch('[0-9a-f]{64}', item['sha256']):
            raise RepairError('Der eigene SHA-Nachweis der alten NFO fehlt.')
        expected_backup = f'.linkcheck-{journal["id"]}-remove-{index}.bak'
        if item.get('backup') != expected_backup:
            raise RepairError('Ungültiger NFO-Sicherungspfad im Reparaturjournal.')
        entry = dict(item, target_path=target, replacement=replacements[key(replacement)])
        entry['target_dir'] = stack.enter_context(_Directory(target.parent))
        removals.append(entry)
        seen.add(key(target))
    return removals


def _guard(directory, name, expected):
    current = directory.stat(name)
    if expected is None:
        if current is not None:
            raise RepairError('Am Ziel wurde zwischenzeitlich eine neue Datei angelegt.')
    elif current is None or _content_stamp(current) != _content_stamp(expected):
        raise RepairError('Eine Datei wurde seit der letzten Prüfung verändert oder ausgetauscht.')
    return current


def _validate_recovery(entries, committed):
    """Validate the entire rollback/cleanup before touching any journalled path."""
    for entry in entries:
        directory, target = entry['target_dir'], entry['target_path'].name
        old, new, digest = entry.get('target_identity'), entry.get('source_identity'), entry['sha256']
        if (not isinstance(new, list) or len(new) != 2 or
                (old is not None and (not isinstance(old, list) or len(old) != 2))):
            raise RepairError('Unvollständige Dateikennungen im Reparaturjournal.')
        current = directory.stat(target)
        if entry.get('already_linked'):
            if current is None or _identity(current) != new:
                raise RepairError('Eine bereits verknüpfte Datei wurde verändert; Wiederherstellung gesperrt.')
            source = entry['source_dir'].stat(entry['source_path'].name)
            if source is None or _identity(source) != new:
                raise RepairError('Die Torrent-Quelldatei wurde zwischenzeitlich ausgetauscht.')
            _hash(directory, target, new, digest)
            continue
        backup = directory.stat(entry['backup'])
        stage = directory.stat(entry['stage'])
        if backup is not None:
            if old is None:
                raise RepairError('Unerwartete Sicherung im Reparaturjournal.')
            _hash(directory, entry['backup'], old, digest)
        if stage is not None:
            _hash(directory, entry['stage'], new, digest)
        if current is not None:
            identity = _identity(current)
            if identity not in [new, old] or (committed and identity != new):
                raise RepairError('Eine Zieldatei wurde außerhalb der Reparatur ersetzt; nichts wird überschrieben.')
            _hash(directory, target, identity, digest)
        if committed and current is None:
            raise RepairError('Ein repariertes Ziel fehlt; die Sicherung bleibt zur manuellen Prüfung erhalten.')
        if committed:
            source = entry['source_dir'].stat(entry['source_path'].name)
            if source is None or _identity(source) != new or current.st_nlink < 2:
                raise RepairError('Die Verbindung zur Torrent-Quelldatei ist nicht mehr sicher bestätigt.')
        if not committed and old is not None and (current is None or _identity(current) != old) and backup is None:
            raise RepairError('Eine benötigte Sicherung fehlt; die Wiederherstellung ist gesperrt.')


def _validate_removals(removals, committed):
    for entry in removals:
        parent, name = entry['target_dir'], entry['target_path'].name
        old, digest = entry.get('target_identity'), entry['sha256']
        if not isinstance(old, list) or len(old) != 2:
            raise RepairError('Die Dateikennung einer alten NFO fehlt im Reparaturjournal.')
        current, backup = parent.stat(name), parent.stat(entry['backup'])
        if current is not None:
            if committed:
                raise RepairError('Am entfernten NFO-Pfad liegt inzwischen wieder eine Datei; sie bleibt erhalten.')
            _hash(parent, name, old, digest)
        if backup is not None:
            _hash(parent, entry['backup'], old, digest)
        if not committed and current is None and backup is None:
            raise RepairError('Die Sicherung einer entfernten NFO fehlt; Wiederherstellung gesperrt.')


def _finish(directory, journal, entries, committed, removals=()):
    _validate_recovery(entries, committed)
    _validate_removals(removals, committed)
    for entry in reversed(removals):
        parent, name = entry['target_dir'], entry['target_path'].name
        old, digest = entry['target_identity'], entry['sha256']
        current = parent.stat(name)
        if not committed:
            if current is None:
                backup = _hash(parent, entry['backup'], old, digest)
                _guard(parent, entry['backup'], backup)
                _guard(parent, name, None)
                parent.replace(entry['backup'], name)
            else:
                _hash(parent, name, old, digest)
        elif current is not None:
            raise RepairError('Eine neu angelegte NFO bleibt erhalten; Sicherungsbereinigung gesperrt.')
        if parent.stat(entry['backup']) is not None:
            checked = _hash(parent, entry['backup'], old, digest)
            _guard(parent, entry['backup'], checked)
            parent.unlink(entry['backup'])
    for entry in reversed(entries):
        if entry.get('already_linked'):
            continue
        parent, name = entry['target_dir'], entry['target_path'].name
        old, new, digest = entry['target_identity'], entry['source_identity'], entry['sha256']
        if not committed:
            current = parent.stat(name)
            if current is not None:
                _hash(parent, name, _identity(current), digest)
                if _identity(current) not in [old, new]:
                    raise RepairError('Ein Ziel wurde während der Wiederherstellung ausgetauscht.')
            if old is not None and (current is None or _identity(current) != old):
                backup = _hash(parent, entry['backup'], old, digest)
                _guard(parent, entry['backup'], backup)
                _guard(parent, name, current)
                parent.replace(entry['backup'], name)
            elif old is None and current is not None:
                _guard(parent, name, current)
                parent.unlink(name)
        for temporary, identity in ((entry['stage'], new), (entry['backup'], old)):
            if parent.stat(temporary) is not None:
                if identity is None:
                    raise RepairError('Unerwartete temporäre Datei; nichts wird gelöscht.')
                checked = _hash(parent, temporary, identity, digest)
                _guard(parent, temporary, checked)
                parent.unlink(temporary)
    directory.unlink(journal['id'] + '.json')


def recover_repairs(config):
    """Recover only unchanged files owned by our journals; retain all conflicts."""
    result = dict(recovered=0, blocked=False, warnings=[])
    try:
        with _journal_directory(config) as directory:
            for name in _journals(directory):
                try:
                    journal = _read(directory, name)
                    with ExitStack() as stack:
                        entries = _entries(config, journal, stack)
                        removals = _removal_entries(config, journal, entries, stack)
                        _finish(directory, journal, entries, journal['state'] == 'committed', removals)
                    result['recovered'] += 1
                except (RepairError, OSError, ValueError, TypeError, KeyError):
                    result['blocked'] = True
                    result['warnings'].append('Eine unterbrochene Reparatur benötigt manuelle Prüfung. Dateien und Sicherungen bleiben erhalten.')
    except (RepairError, OSError):
        result['blocked'] = True
        result['warnings'].append('Das Reparaturjournal ist nicht sicher zugänglich. Schreibende Reparaturen sind gesperrt.')
    return result


def execute_repair(config, plan, progress, cancel):
    """Verify, stage every hardlink, then commit exact target paths as one job.

    Cancellation is honored through verification/staging. Once replacement
    starts, finish or roll back the transaction before returning to the caller.
    """
    if (not isinstance(plan, dict) or type(plan.get('movie_id')) is not int or plan['movie_id'] <= 0
            or not isinstance(plan.get('tracker_id'), str) or not plan['tracker_id']):
        raise RepairError('Ungültiger Reparaturplan.')
    library = plan.get('library', 'radarr')
    roots = _roots(config, library)
    journal = dict(version=2, id=uuid.uuid4().hex, state='prepared', movie_id=plan['movie_id'], files=[], remove_files=[])
    if library == 'sonarr':
        journal.update(version=3, library=library, roots=[str(root) for root in roots])
    files = plan.get('files')
    if not isinstance(files, list):
        raise RepairError('Die Dateiliste des Reparaturplans fehlt.')
    for index, item in enumerate(files):
        if not isinstance(item, dict):
            raise RepairError('Ungültige Datei im Reparaturplan.')
        journal['files'].append(dict(item, stage=f'.linkcheck-{journal["id"]}-{index}.new',
                                     backup=f'.linkcheck-{journal["id"]}-{index}.bak'))
    remove_files = plan.get('remove_files', [])
    if not isinstance(remove_files, list):
        raise RepairError('Ungültige Liste alter NFO-Dateien.')
    for index, item in enumerate(remove_files):
        if not isinstance(item, dict):
            raise RepairError('Ungültiger NFO-Aufräumeintrag.')
        journal['remove_files'].append(dict(item, backup=f'.linkcheck-{journal["id"]}-remove-{index}.bak'))
    result = dict(movie_id=plan['movie_id'], library=library, linked_count=0, already_linked_count=0,
                  removed_count=0, verified=False, cancelled=False)
    saved = committed = False
    try:
        with _journal_directory(config) as directory, ExitStack() as stack:
            if _journals(directory):
                raise RepairError('Eine frühere Reparatur ist ungeklärt. Vor weiteren Änderungen ist eine Wiederherstellung erforderlich.', blocked=True)
            entries = _entries(config, journal, stack)
            removals = _removal_entries(config, journal, entries, stack)
            try:
                _emit(progress, 'repair_prepare', total=len(entries), detail='Dateipfade und SHA-Nachweise werden geprüft.')
                for index, entry in enumerate(entries):
                    _cancel(cancel)
                    source, target = entry['source_path'].name, entry['target_path'].name
                    source_dir, target_dir = entry['source_dir'], entry['target_dir']
                    source_st, target_st = source_dir.stat(source), target_dir.stat(target)
                    if source_st is None or _signature(source_st) != entry.get('source_signature'):
                        raise RepairError('Die Torrent-Datei hat sich seit der Vorschau geändert. Erneut prüfen.')
                    if (target_st is None and entry.get('target_signature') is not None) or (
                            target_st is not None and _signature(target_st) != entry.get('target_signature')):
                        raise RepairError('Die Zieldatei hat sich seit der Vorschau geändert. Erneut prüfen.')
                    same = target_st is not None and _identity(source_st) == _identity(target_st)
                    if target_st is not None and target_st.st_nlink > 1 and not same:
                        raise RepairError('Eine Zieldatei besitzt bereits weitere Hardlinks. Diese Verknüpfungen werden nicht verändert.')
                    if entry['kind'] == 'video' and target_st is None:
                        raise RepairError('Die ursprüngliche Videodatei fehlt. Ihr Pfad wird nicht neu angelegt.')
                    if target_dir.stat(entry['stage']) is not None or target_dir.stat(entry['backup']) is not None:
                        raise RepairError('Ein temporärer Reparaturpfad ist bereits belegt.')
                    entry.update(source_identity=_identity(source_st), target_identity=_identity(target_st) if target_st else None,
                                 already_linked=same, target_original_nlink=target_st.st_nlink if target_st else 0)
                    journal['files'][index].update({key: entry[key] for key in (
                        'source_identity', 'target_identity', 'already_linked', 'target_original_nlink')})
                    report = lambda done, total, index=index: _emit(progress, 'repair_verify', index, len(entries),
                        'Dateiinhalte werden vor dem Verknüpfen erneut bestätigt.', bytes_done=done, bytes_total=total)
                    entry['source_stat'] = _hash(source_dir, source, entry['source_identity'], entry['sha256'], cancel, report)
                    if target_st is not None:
                        entry['target_stat'] = (_hash(target_dir, target, entry['target_identity'], entry['sha256'], cancel, report)
                                                if not same else entry['source_stat'])
                    else:
                        entry['target_stat'] = None
                    result['already_linked_count' if same else 'linked_count'] += 1
                for index, entry in enumerate(removals):
                    _cancel(cancel)
                    parent, name = entry['target_dir'], entry['target_path'].name
                    current = parent.stat(name)
                    if current is None or _signature(current) != entry.get('target_signature'):
                        raise RepairError('Eine alte NFO fehlt oder hat sich seit der Vorschau geändert.')
                    if current.st_nlink > 1:
                        raise RepairError('Eine alte NFO besitzt weitere Hardlinks und wird nicht entfernt.')
                    if parent.stat(entry['backup']) is not None:
                        raise RepairError('Ein NFO-Sicherungspfad ist bereits belegt.')
                    entry['target_identity'] = _identity(current)
                    entry['target_stat'] = _hash(parent, name, entry['target_identity'], entry['sha256'], cancel)
                    journal['remove_files'][index]['target_identity'] = entry['target_identity']
                _cancel(cancel)
                _save(directory, journal)
                saved = True
                # All linkability checks and backups precede the first replace.
                for entry in entries:
                    _cancel(cancel)
                    if entry['already_linked']:
                        continue
                    parent, name = entry['target_dir'], entry['target_path'].name
                    _guard(entry['source_dir'], entry['source_path'].name, entry['source_stat'])
                    _guard(parent, name, entry['target_stat'])
                    parent.link(entry['source_dir'], entry['source_path'].name, entry['stage'])
                    if entry['target_stat'] is not None:
                        parent.link(parent, name, entry['backup'])
                    parent.sync()
                for entry in removals:
                    _cancel(cancel)
                    parent, name = entry['target_dir'], entry['target_path'].name
                    _guard(parent, name, entry['target_stat'])
                    parent.link(parent, name, entry['backup'])
                    parent.sync()
                # Refresh after our own link-created ctime/nlink changes. A full
                # SHA check here catches source or target changes during staging.
                for entry in entries:
                    _cancel(cancel)
                    if entry['already_linked']:
                        continue
                    parent = entry['target_dir']
                    entry['staged_stat'] = _hash(parent, entry['stage'], entry['source_identity'], entry['sha256'], cancel)
                    entry['source_stat'] = entry['source_dir'].stat(entry['source_path'].name)
                    if (entry['source_stat'] is None
                            or _content_stamp(entry['source_stat']) != _content_stamp(entry['staged_stat'])):
                        raise RepairError('Die Torrent-Quelldatei wurde während der Vorbereitung ausgetauscht.')
                    if entry['target_identity'] is not None:
                        entry['target_stat'] = _hash(parent, entry['backup'], entry['target_identity'], entry['sha256'], cancel)
                        if entry['target_stat'].st_nlink != entry['target_original_nlink'] + 1:
                            raise RepairError('Während der Vorbereitung kamen weitere Ziel-Hardlinks hinzu; Reparatur abgebrochen.')
                for entry in removals:
                    _cancel(cancel)
                    entry['target_stat'] = _hash(entry['target_dir'], entry['backup'], entry['target_identity'], entry['sha256'], cancel)
                    if entry['target_stat'].st_nlink != 2:
                        raise RepairError('Eine alte NFO wurde während der Vorbereitung zusätzlich verknüpft.')
                _cancel(cancel)
                journal['state'] = 'committing'
                _save(directory, journal)
                _emit(progress, 'repair_commit', total=len(entries), detail='Verknüpfungen werden sicher übernommen.', cancellable=False)
                # The manager disables new cancellation atomically in the
                # progress callback. Honor any cancellation accepted before it.
                _cancel(cancel)
                for index, entry in enumerate(entries, 1):
                    if entry['already_linked']:
                        continue
                    parent, name = entry['target_dir'], entry['target_path'].name
                    _guard(entry['source_dir'], entry['source_path'].name, entry['source_stat'])
                    _guard(parent, entry['stage'], entry['staged_stat'])
                    _guard(parent, name, entry['target_stat'])
                    parent.replace(entry['stage'], name)
                    current = parent.stat(name)
                    if current is None or _identity(current) != entry['source_identity'] or current.st_nlink < 2:
                        raise RepairError('Die neue Hardlink-Verknüpfung konnte nicht bestätigt werden.')
                if removals:
                    # Old NFO contents may intentionally differ from their
                    # replacement. Verify all new links first, then use each
                    # old file's own digest and durable backup for removal.
                    _validate_recovery(entries, True)
                    for entry in removals:
                        parent, name = entry['target_dir'], entry['target_path'].name
                        replacement = entry['replacement']
                        _hash(replacement['target_dir'], replacement['target_path'].name,
                              replacement['source_identity'], replacement['sha256'])
                        backup = _hash(parent, entry['backup'], entry['target_identity'], entry['sha256'])
                        checked = _hash(parent, name, entry['target_identity'], entry['sha256'])
                        if checked.st_nlink != 2 or backup.st_nlink != 2:
                            raise RepairError('Eine alte NFO ist nicht mehr ausschließlich über ihren Namen und die Sicherung verknüpft.')
                        _guard(parent, entry['backup'], backup)
                        _guard(parent, name, checked)
                        parent.unlink(name)
                        result['removed_count'] += 1
                # Persist success before removing any backup, so recovery knows
                # whether to roll back replacements or finish safe cleanup.
                journal['state'] = 'committed'
                _save(directory, journal)
                committed = True
                _emit(progress, 'repair_cleanup', total=len(entries), detail='Verknüpfungen werden abschließend geprüft.', cancellable=False)
                _finish(directory, journal, entries, True, removals)
                result['verified'] = True
                return result
            except Exception as error:
                if saved and not committed:
                    try:
                        _emit(progress, 'repair_rollback', detail='Vorherige Dateien werden wiederhergestellt.', cancellable=False)
                        _finish(directory, journal, entries, False, removals)
                    except (RepairError, OSError):
                        raise RepairError('Reparatur unterbrochen; die automatische Wiederherstellung ist nicht sicher möglich. Sicherungen bleiben erhalten, weitere Reparaturen sind gesperrt.', blocked=True) from error
                elif committed:
                    raise RepairError('Die Verknüpfungen wurden übernommen, aber die abschließende Prüfung oder Sicherungsbereinigung benötigt eine Wiederherstellung. Weitere Reparaturen sind gesperrt.', blocked=True) from error
                if isinstance(error, _Cancelled):
                    result.update(cancelled=True, linked_count=0, removed_count=0, verified=False)
                    return result
                raise
    except RepairError:
        raise
    except OSError:
        raise RepairError('Hardlink-Reparatur fehlgeschlagen: Schreibrechte, Dateisystemgrenze oder schreibgeschützte Einbindung prüfen. Vorhandene Dateien bleiben erhalten oder im Reparaturjournal gesichert.') from None
