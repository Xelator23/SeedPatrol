"""Stage a candidate beside a single Radarr film until the caller verifies every piece."""

from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import uuid

from .candidate_files import kind_of
from .clients import ClientError
from .repair_fs import _Directory, _identity, _signature
from .repair_plan import _Planner
from .scanner import _FileError, _descriptor_matches, _inspect
from .srrdb import valid_filename


def _guard(folder, file, *, single=False):
    current = folder.stat(file.path.name)
    if current is None or getattr(current, 'st_file_attributes', 0) & 0x400:
        raise ClientError('Eine Datei im Filmordner fehlt oder ist keine sichere lokale Datei.')
    if single and current.st_nlink != 1:
        raise ClientError('Die NFO hat weitere Hardlinks oder keine eindeutige Linkanzahl. Austausch abgebrochen.')
    if _signature(current) != file.signature:
        raise ClientError('Eine Datei im Filmordner wurde seit der Prüfung verändert. Bitte erneut prüfen.')


def _check_payload(folder, file, payload, *, single=False):
    _guard(folder, file, single=single)
    flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0)
    with os.fdopen(folder.open(file.path.name, flags), 'rb') as stream:
        if (not _descriptor_matches(file.st, os.fstat(stream.fileno()))
                or stream.read(len(payload) + 1) != payload
                or not _descriptor_matches(file.st, os.fstat(stream.fileno()))):
            raise ClientError('Die NFO stimmt nicht mehr mit dem geprüften Download überein.')
    _guard(folder, file, single=single)


def _target(folder, video):
    _Planner.directory(folder.path)
    folder.verify()
    _guard(folder, video)
    names = []
    with os.scandir(folder.fd if folder.fd is not None else folder.path) as entries:
        for entry in entries:
            path = Path(entry.name)
            if entry.is_symlink() or getattr(entry.stat(follow_symlinks=False), 'st_file_attributes', 0) & 0x400:
                raise ClientError('Der Filmordner enthält eine symbolische Verknüpfung oder einen unsicheren Verweis.')
            if path.suffix.casefold() == '.nfo':
                names.append(entry.name)
            elif kind_of(path) == 'video' and folder.path / path != video.path:
                raise ClientError('Mehrere Hauptfilme im Ordner verhindern eine eindeutige NFO-Zuordnung.')
    if len(names) != 1:
        raise ClientError('Für den Austausch muss genau eine NFO direkt neben dem Film liegen.')
    old = _inspect(folder.path / names[0], video.data_root, video.allowed_roots)
    _guard(folder, old, single=True)
    return old


class _StagedNfo:
    def __init__(self, folder, video, old, source, payload):
        self._folder, self._video, self._payload = folder, video, payload
        self.old, self.source = old, source

    def commit(self, filename):
        """Return a cleanup warning only if the installed NFO itself is verified."""
        folder = self._folder
        if folder is None:
            raise ClientError('Die NFO-Prüfung ist nicht mehr aktiv.')
        if not valid_filename(filename):
            raise ClientError('Ungültiger Originaldateiname für die NFO.')
        current = _target(folder, self._video)
        if current.path != self.old.path or current.signature != self.old.signature:
            raise ClientError('Die bisherige NFO hat sich während der Prüfung geändert. Bitte erneut prüfen.')
        name = self.source.path.name
        _check_payload(folder, self.source, self._payload, single=True)
        _guard(folder, self._video)
        _guard(folder, self.source, single=True)
        _guard(folder, self.old, single=True)
        if filename != self.old.path.name:
            target = folder.stat(filename)
            if target is None:
                return self._publish_original(folder, filename)
            # A case-insensitive filesystem can expose the same entry under both spellings.
            if filename.casefold() != self.old.path.name.casefold() or _signature(target) != self.old.signature:
                raise ClientError('Der Originaldateiname der NFO ist bereits belegt.')
        # A rename may release the temporary name even when the subsequent
        # directory sync fails. Only resume cancellation cleanup on a proven no-op.
        self._folder = None
        try:
            folder.replace(name, filename)
        except OSError:
            # Directory fsync can fail after os.replace has already succeeded.
            target = folder.stat(filename)
            if target is not None and _signature(target) == self.old.signature:
                _guard(folder, self.source, single=True)
                self._folder = folder
            elif target is not None and _identity(target) == _identity(self.source.st):
                raise ClientError('Die NFO wurde ausgetauscht, aber der Ordner konnte nicht synchronisiert werden. '
                                  'Bitte die Datei prüfen.') from None
            raise
        installed = _inspect(folder.path / filename, self._video.data_root, self._video.allowed_roots)
        if installed.signature == self.old.signature:
            _guard(folder, self.source, single=True)
            self._folder = folder
            raise ClientError('Die bisherige NFO ist unverändert. Der Austausch wurde nicht ausgeführt.')
        _check_payload(folder, installed, self._payload)
        warning = self._check_temp(folder, installed)
        _guard(folder, installed)
        return warning

    def _publish_original(self, folder, filename):
        # link() creates the new entry exclusively, even if another writer
        # claims the name between the directory scan and publication.
        name = self.source.path.name
        try:
            folder.link(folder, name, filename)
        except FileExistsError:
            raise ClientError('Der Originaldateiname der NFO ist bereits belegt.') from None
        try:
            linked = folder.stat(filename)
            temp = folder.stat(name)
            if (linked is None or temp is None or _identity(linked) != _identity(self.source.st)
                    or linked.st_nlink != 2 or _signature(linked) != _signature(temp)):
                raise ClientError('Der neue NFO-Name konnte nicht sicher angelegt werden.')
            # Removing the staging name also syncs the directory. Only then
            # retire the original file, after rechecking both entries.
            folder.unlink(name)
            remaining = folder.stat(name)
            if remaining is not None and _signature(remaining) == _signature(temp):
                raise ClientError(f'Austausch abgebrochen. Bitte die temporäre Datei {name} im Filmordner prüfen.')
            self._folder = None
            installed = _inspect(folder.path / filename, self._video.data_root, self._video.allowed_roots)
            if installed.identity != self.source.identity:
                raise ClientError('Die neue NFO wurde während des Austauschs verändert.')
            _check_payload(folder, installed, self._payload, single=True)
            _guard(folder, self._video)
            _guard(folder, installed, single=True)
            _guard(folder, self.old, single=True)
            try:
                folder.unlink(self.old.path.name)
            except OSError:
                if folder.stat(self.old.path.name) is None:
                    raise ClientError('Die NFO wurde ausgetauscht, aber der Ordner konnte nicht synchronisiert werden. '
                                      'Bitte die Datei prüfen.') from None
                raise
            previous = folder.stat(self.old.path.name)
            if previous is not None and _signature(previous) == self.old.signature:
                raise ClientError('Die bisherige NFO konnte nicht entfernt werden. Bitte Schreibrechte prüfen.')
        except (ClientError, _FileError, OSError):
            # unlink() can report an fsync failure after removing the old
            # name. Never roll back the last remaining NFO in that case.
            old = folder.stat(self.old.path.name)
            new = folder.stat(filename)
            if (old is not None and _identity(old) == _identity(self.old.st)
                    and new is not None and _identity(new) == _identity(self.source.st)):
                folder.unlink(filename)
            raise
        _guard(folder, installed)
        if previous is not None:
            return 'Der bisherige NFO-Dateiname ist noch vorhanden. Bitte den Filmordner prüfen.'
        return self._check_temp(folder, installed)

    def _check_temp(self, folder, installed):
        name = self.source.path.name
        try:
            if folder.stat(name) is None:
                return
            # Only a separate, unchanged, single-link copy from this operation
            # is ours to remove. A new link to the installed NFO is not.
            if installed.identity != self.source.identity:
                _check_payload(folder, self.source, self._payload, single=True)
                _guard(folder, installed)
                _guard(folder, self.source, single=True)
                folder.unlink(name)
                if folder.stat(name) is None:
                    return
        except (ClientError, OSError):
            pass
        return f'Bitte die temporäre Datei {name} im Filmordner prüfen. Die Bereinigung konnte nicht bestätigt werden.'


@contextmanager
def stage_nfo(video, payload):
    """Only an explicit commit replaces the old directory entry, never its contents in place."""
    if not isinstance(payload, bytes) or not payload:
        raise ClientError('Die heruntergeladene NFO ist leer oder ungültig.')
    try:
        if (kind_of(Path(video.path.name)) != 'video'
                or _inspect(video.path, video.data_root, video.allowed_roots).signature != video.signature):
            raise ClientError('Der Hauptfilm fehlt oder wurde seit der Prüfung geändert.')
        with _Directory(video.path.parent) as folder, ExitStack() as stack:
            old = _target(folder, video)
            name = f'.seedpatrol-{uuid.uuid4().hex}.tmp'
            created = staged = None
            try:
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                with os.fdopen(folder.open(name, flags, old.st.st_mode & 0o666), 'wb') as stream:
                    created = _identity(os.fstat(stream.fileno()))
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                    # Pin the inode without keeping a writer open during the
                    # torrent check or rename. Windows needs all handles closed.
                    if os.name == 'posix':
                        pin = folder.open(name, getattr(os, 'O_PATH', os.O_RDONLY) | os.O_NONBLOCK)
                        stack.callback(os.close, pin)
                        if _identity(os.fstat(pin)) != created:
                            raise ClientError('Die temporäre NFO wurde beim Anlegen ausgetauscht.')
                source = _inspect(folder.path / name, video.data_root, video.allowed_roots)
                if _identity(source.st) != created or source.st.st_size != len(payload):
                    raise ClientError('Die temporäre NFO konnte nicht sicher angelegt werden.')
                _guard(folder, source, single=True)
                staged = _StagedNfo(folder, video, old, source, payload)
                yield staged
            finally:
                pending = staged is None or staged._folder is not None
                if staged is not None:
                    staged._folder = None
                if pending and created is not None:
                    current = folder.stat(name)
                    if (current is not None and not getattr(current, 'st_file_attributes', 0) & 0x400
                            and _identity(current) == created):
                        folder.unlink(name)
    except (_FileError, OSError):
        raise ClientError('Die NFO konnte im Filmordner nicht sicher gelesen oder ausgetauscht werden. '
                          'Bitte Dateien und Schreibrechte prüfen.') from None
