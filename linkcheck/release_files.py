"""Temporary hardlinks for an Arr release replacement and verified cleanup."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re

from .clients import ClientError
from .repair_fs import _Directory, _content_stamp, _signature
from .repair_plan import _SUBTITLE, _VIDEO, _Planner


@dataclass(frozen=True)
class _Backup:
    """Only the live job knows which directory entries it actually created."""
    folder: Path
    plan_identity: tuple
    folder_identity: tuple
    entries: tuple


def paths(scans, library):
    config = scans.config
    planner = _Planner(config, scans.store, scans.progress, scans.cancel, library)
    backup = planner.data / '.linkcheck-backups'
    roots = [Path(p).absolute() for p in (config.movie_root, config.series_root, config.torrent_root) if p]
    if (planner.movies.is_relative_to(planner.torrents) or planner.torrents.is_relative_to(planner.movies)
            or any(backup.is_relative_to(root) or root.is_relative_to(backup) for root in roots)):
        raise ClientError('Bibliothek, Torrent- und Sicherungsordner müssen getrennt sein.')
    return planner


def inspect_video(planner, path, *, source=False):
    if not isinstance(path, str) or not path or Path(path).suffix.casefold() not in _VIDEO:
        raise ClientError('Kein gültiger Videopfad.')
    video = planner.inspect(path, source=source)
    if not video.st.st_size:
        raise ClientError('Eine Videodatei ist leer.')
    return video


def _mkdir(parent, name, *, shared):
    with _Directory(parent) as directory:
        directory.verify()
        try:
            if directory.fd is None:
                os.mkdir(parent / name, 0o700)
            else:
                os.mkdir(name, 0o700, dir_fd=directory.fd)
        except FileExistsError:
            if not shared:
                raise ClientError('Sicherungsziel ist bereits belegt.') from None
        directory.sync()
        directory.verify()
    return parent / name


def retain(planner, plan_id, row_id, target, source):
    """Preserve the old release independently of Arr's own recycling-bin settings."""
    if (not isinstance(plan_id, str) or not re.fullmatch('[a-f0-9]{32}', plan_id)
            or type(row_id) is not int or row_id < 1):
        raise ClientError('Ungültige Kennung für die Sicherung.')
    root = _mkdir(planner.data, '.linkcheck-backups', shared=True)
    job = _mkdir(root, plan_id, shared=True)
    folder = _mkdir(job, str(row_id), shared=False)
    names = [target.path.name]
    prefix = target.path.stem.casefold() + '.'
    for sibling in target.path.parent.iterdir():
        if sibling.name.casefold().startswith(prefix) and sibling.suffix.lower() in _SUBTITLE | {'.nfo'}:
            names.append(sibling.name)
    entries = []
    with _Directory(job) as plan, _Directory(target.path.parent) as old, _Directory(folder) as saved:
        if old.identity[0] != saved.identity[0]:
            raise ClientError('Die Sicherung muss auf demselben Dateisystem wie die Bibliothek liegen.')
        for name in names:
            before = old.stat(name)
            if before is None or (name == target.path.name and _signature(before) != target.signature):
                raise ClientError('Die bisherige Datei hat sich vor der Sicherung geändert.')
            saved.link(old, name, name)
            linked = saved.stat(name)
            if linked is None or linked.st_nlink < 2 or _content_stamp(linked) != _content_stamp(before):
                raise ClientError('Der Sicherungslink konnte nicht bestätigt werden.')
            entries.append((name, _content_stamp(linked)))
        # Persist only the original local paths. Never write import payloads or access data.
        with os.fdopen(saved.open('backup.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL), 'w', encoding='utf-8') as fp:
            json.dump(dict(original=str(target.path), source=str(source.path), files=names), fp, ensure_ascii=False)
            fp.flush()
            os.fsync(fp.fileno())
            created = os.fstat(fp.fileno())
        manifest = saved.stat('backup.json')
        if (manifest is None or manifest.st_nlink != 1
                or _content_stamp(manifest)[:3] != _content_stamp(created)[:3]):
            raise ClientError('Das Sicherungsprotokoll konnte nicht bestätigt werden.')
        # If cleanup fails on a sidecar, keep the old video and manifest available.
        entries.reverse()
        entries.append(('backup.json', _signature(manifest)))
        saved.sync()
        saved.verify()
        plan.verify()
        return folder, _Backup(folder, tuple(plan.identity), tuple(saved.identity), tuple(entries))


def verify_backup(target, folder):
    with _Directory(folder) as directory:
        backup = directory.stat(target.path.name)
        if backup is None or _content_stamp(backup) != _content_stamp(target.st):
            raise ClientError('Die Sicherung der alten Datei konnte nicht bestätigt werden.')


def _check_entry(saved, name, stamp):
    # Arr may remove the original, changing ctime and nlink of our hardlink.
    # The manifest belongs solely to this operation and cannot change at all.
    current = saved.stat(name)
    signature = _signature if name == 'backup.json' else _content_stamp
    if current is None or signature(current) != stamp:
        raise ClientError('Eine Sicherungsdatei wurde verändert. Sicherung bitte prüfen.')


def _remove_empty(parent, child):
    parent.verify()
    child.verify()
    if parent.fd is None:
        os.rmdir(child.path)
    else:
        os.rmdir(child.path.name, dir_fd=parent.fd)
    parent.sync()


def discard_backup(token):
    """After verification, unlink only this job's own entries. Never trust a disk manifest."""
    folder = token.folder
    with _Directory(folder.parent.parent) as root, _Directory(folder.parent) as plan:
        with _Directory(folder) as saved:
            if (tuple(plan.identity) != token.plan_identity or tuple(saved.identity) != token.folder_identity
                    or set(os.listdir(saved.fd if saved.fd is not None else folder)) != {n for n, _ in token.entries}):
                raise ClientError('Der Sicherungsordner wurde verändert. Sicherung bitte prüfen.')
            # Validate the entire set before the first unlink, then again at each unlink.
            for name, stamp in token.entries:
                _check_entry(saved, name, stamp)
            for name, stamp in token.entries:
                _check_entry(saved, name, stamp)
                saved.unlink(name)
            _remove_empty(plan, saved)
        # A failed sibling or a previous backup may still need the plan directory.
        if not os.listdir(plan.fd if plan.fd is not None else plan.path):
            _remove_empty(root, plan)
