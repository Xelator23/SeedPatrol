"""Create verified hardlinks, recheck stopped, then start the imported torrent.

There is deliberately no automatic retry or destructive recovery. Once the
add request may have reached qBit, every link and the status journal remain
available for manual inspection if confirmation fails.
"""

from contextlib import contextmanager, ExitStack
import errno
import math
import os
from pathlib import Path, PurePosixPath
import re
import threading
import time

from . import linked_inventory
from .clients import ClientError, create_torrent_client as QbitClient
from .repair_fs import (_Directory, _Cancelled, _cancel, _content_stamp, _emit,
                        _guard, _hash, _identity, _path, _save, _signature, hash_stable_file)
from .repair_plan import _SUBTITLE, _VIDEO
from .torrent_import_plan import require_writable_destination, verify_import_plan
from .scanner import _domain
from .import_journal import (JournalError, infrastructure_error, new_import_journal,
                             plan_conflicts, read_pending_imports, safe_reason)


_LOCK = threading.Lock()
_POLL_SECONDS = 0.5
_RECHECK_TIMEOUT = 120
_CHECKING_TIMEOUT = 30 * 60
_START_TIMEOUT = 30
_STOPPED = {'stoppedUP', 'stoppedDL'}
_CHECKING = {'checkingUP', 'checkingDL', 'checkingResumeData', 'queuedForChecking'}
_STARTED = {'uploading', 'stalledUP', 'queuedUP'}
_DOWNLOADING = {'downloading', 'stalledDL', 'queuedDL'}
_UNCERTAIN = ('Der qBittorrent-Import ist nicht vollständig bestätigt. Angelegte Hardlinks bleiben erhalten. '
              'Den Torrent in qBittorrent gestoppt lassen und Speicherpfad, Dateien und Prüfung kontrollieren; '
              'erst nach Klärung manuell weiterstarten.')


class ImportError(ClientError):
    def __init__(self, message, uncertain=False, *, blocked=None, movie_blocked=False, safe_to_continue=False):
        super().__init__(message)
        self.uncertain = bool(uncertain)
        self.blocked = self.uncertain if blocked is None else bool(blocked)
        self.movie_blocked = bool(movie_blocked)
        self.safe_to_continue = bool(safe_to_continue)


def _filesystem_error(error):
    # Never reflect the exception text: it can contain private paths or upstream data.
    code = errno.errorcode.get(error.errno, 'OSERROR')
    if error.errno == errno.EROFS:
        message = ('Die Einbindung ist schreibgeschützt. Die Daten-Einbindung (normalerweise /data) '
                   'im Container auf Read/Write stellen und die Containerkonfiguration übernehmen.')
    elif error.errno == errno.EXDEV:
        message = 'Quelle und Ziel liegen über einer Dateisystemgrenze. Ein Hardlink kann dort nicht angelegt werden.'
    elif error.errno in (errno.EACCES, errno.EPERM):
        message = 'Zugriff verweigert. Container-Benutzer und Rechte der Quell- und Zielordner sowie der Quelldateien prüfen.'
    elif error.errno == errno.ENOSPC:
        message = 'Kein freier Speicherplatz oder keine freien Inodes auf dem betroffenen Dateisystem.'
    else:
        message = 'Eine Dateioperation ist fehlgeschlagen. Daten- und Konfigurationsverzeichnis prüfen.'
    return f'Torrent-Import fehlgeschlagen ({code}): {message}'


@contextmanager
def _journal_directory(config, plan=None, recovery_id=None):
    if not _LOCK.acquire(blocking=False):
        raise ImportError('Es läuft bereits ein Torrent-Import.')
    fd = None
    try:
        config_root = _path(config.config_dir)
        with _Directory(config_root) as root:
            try:
                if root.fd is not None:
                    os.mkdir('imports', 0o700, dir_fd=root.fd)
                else:
                    os.mkdir(root.path / 'imports', 0o700)
                root.sync()
            except FileExistsError:
                pass
        with _Directory(config_root / 'imports') as directory:
            fd = directory.open('.lock', os.O_CREAT | os.O_RDWR)
            if directory.fd is not None:
                import fcntl
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise ImportError('Ein anderer Prozess führt bereits einen Torrent-Import aus.') from None
            pending = read_pending_imports(config, directory=directory)
            if recovery_id is not None:
                selected = next((item for item in pending if item['id'] == recovery_id), None)
                if selected is None:
                    raise ImportError('Das ausgewählte Importjournal ist nicht mehr vorhanden oder nicht gültig.')
                plan = selected
                pending = [item for item in pending if item['id'] != recovery_id]
            if pending and (plan is None or plan_conflicts(plan, pending)):
                raise ImportError('Für diesen Torrent oder seine Dateien ist ein früherer Import ungeklärt. Der Import wird nicht wiederholt.',
                                  uncertain=True, blocked=False, movie_blocked=True, safe_to_continue=True)
            yield directory
    finally:
        if fd is not None:
            os.close(fd)
        _LOCK.release()


def guard_verified_import_files(evidence):
    """Revalidate the whole verified set, including files hashed earlier."""
    for item in evidence:
        for key in ('source', 'target', 'torrent_anchor'):
            if key == 'torrent_anchor' and key not in item:
                continue
            path = _path(item[key])
            with _Directory(path.parent) as directory:
                current = directory.stat(path.name)
                expected = item['anchor_signature'] if key == 'torrent_anchor' else item['signature']
                if current is None or _signature(current) != expected:
                    raise ImportError('Eine bereits SHA-geprüfte Importdatei wurde anschließend verändert oder ausgetauscht.')


def verify_import_files(files, cancel=None, progress=None, *, cancellable=True):
    """Read-only full verification of validated journal rows for import/recovery.

    Callers validate configured roots and journal/plan provenance first. The
    returned evidence must be guarded again after intervening network calls.
    Progress uses the same event dictionaries as the other import phases.
    """
    evidence = []
    for index, item in enumerate(files):
        _cancel(cancel)
        target = _path(item['target'])
        detail = f'Datei {index + 1} von {len(files)} wird vollständig per SHA geprüft.'
        def hash_progress(done, total):
            _emit(progress, 'import_verify_final', index, len(files), detail,
                  cancellable=cancellable, bytes_done=done, bytes_total=total)
        hash_progress(0, item['length'])
        with _Directory(target.parent) as directory:
            current = directory.stat(target.name)
            if current is None or current.st_size != item['length']:
                raise ImportError('Eine Importdatei fehlt oder ihre Größe stimmt nicht mehr überein.')
            checked = hash_stable_file(directory, target.name, item['identity'], item['sha256'], cancel, hash_progress)
        evidence.append(dict(source=item['source'], target=item['target'], signature=_signature(checked)))
        if 'torrent_anchor' in item:
            anchor = _path(item['torrent_anchor'])
            with _Directory(anchor.parent) as directory:
                linked = directory.stat(anchor.name)
            if linked is None or linked.st_nlink < 2:
                raise ImportError('Der Hardlink zum Quelltorrent ist nicht mehr nachweisbar.')
            evidence[-1].update(torrent_anchor=str(anchor), anchor_signature=_signature(linked))
        guard_verified_import_files(evidence[-1:])
        _emit(progress, 'import_verify_final', index + 1, len(files), detail,
              cancellable=cancellable, bytes_done=item['length'], bytes_total=item['length'])
    videos = {row['signature'] for row in evidence
              if 'torrent_anchor' not in row and Path(row['source']).suffix.casefold() in _VIDEO}
    if any('torrent_anchor' in row and row['anchor_signature'] not in videos for row in evidence):
        raise ImportError('Der Hardlink zum Quelltorrent stimmt mit keinem geprüften Video überein.')
    guard_verified_import_files(evidence)
    return evidence


def _plan_paths(config, plan):
    if not getattr(config, 'repair_enabled', False):
        raise ImportError('Schreibende Hardlink-Funktionen sind deaktiviert.')
    if not isinstance(plan, dict) or plan.get('library', 'radarr') not in ('radarr', 'sonarr'):
        raise ImportError('Ungültiger Torrent-Importplan.')
    movie_root = _path(config.series_root if plan.get('library') == 'sonarr' else config.movie_root)
    torrent_root = _path(config.torrent_root)
    data_root = _path(config.data_root)
    _path(str(movie_root), data_root)
    _path(str(torrent_root), data_root)
    if movie_root == torrent_root or movie_root in torrent_root.parents or torrent_root in movie_root.parents:
        raise ImportError('Medien- und Torrentordner müssen getrennt sein.')
    if (not isinstance(plan, dict) or type(plan.get('movie_id')) is not int or plan['movie_id'] <= 0
            or not isinstance(plan.get('infohash'), str) or not re.fullmatch('[0-9a-f]{40}', plan['infohash'])
            or not isinstance(plan.get('torrent_bytes'), bytes) or not plan['torrent_bytes']
            or not isinstance(plan.get('category'), str) or not isinstance(plan.get('tags'), list)
            or not all(isinstance(tag, str) and tag and ',' not in tag and '\n' not in tag and '\r' not in tag for tag in plan['tags'])):
        raise ImportError('Ungültiger Torrent-Importplan.')
    save_path = _path(plan.get('save_path'))
    if save_path != torrent_root:
        _path(str(save_path), torrent_root)
    files = plan.get('files')
    if not isinstance(files, list) or not 1 <= len(files) <= 10000:
        raise ImportError('Der Importplan enthält keine gültige Dateiliste.')
    entries, seen = [], set()
    for item in files:
        if not isinstance(item, dict):
            raise ImportError('Ungültige Torrentdatei im Importplan.')
        source = _path(item.get('source'), torrent_root if 'torrent_anchor' in item else movie_root)
        target = _path(item.get('target'), torrent_root)
        relative = item.get('relative_path')
        if (not isinstance(relative, str) or not relative or '\\' in relative or ':' in relative
                or PurePosixPath(relative).is_absolute() or any(part in {'', '.', '..'} for part in relative.split('/'))
                or target != save_path.joinpath(*relative.split('/'))
                or os.path.normcase(str(target)) in seen
                or type(item.get('length')) is not int or item['length'] < 0
                or not isinstance(item.get('sha256'), str) or not re.fullmatch('[0-9a-f]{64}', item['sha256'])):
            raise ImportError('Unsichere oder widersprüchliche Originalpfade im Torrent-Importplan.')
        seen.add(os.path.normcase(str(target)))
        entries.append(dict(item, source_path=source, target_path=target, created=False))
    linked_inventory.validate_rows(config, entries, movie_root, save_path)
    missing = plan.get('missing_files', [])
    if not isinstance(missing, list) or len(missing) > 256:
        raise ImportError('Ungültige Liste fehlender Begleitdateien.')
    for item in missing:
        relative = item.get('relative_path') if isinstance(item, dict) else None
        if (not isinstance(relative, str) or not relative or '\\' in relative or ':' in relative
                or PurePosixPath(relative).is_absolute() or any(part in {'', '.', '..'} for part in relative.split('/'))
                or not (item.get('kind') == 'nfo' and PurePosixPath(relative).suffix.casefold() == '.nfo'
                        or item.get('kind') == 'subtitle' and PurePosixPath(relative).suffix.casefold() in _SUBTITLE)
                or type(item.get('length')) is not int or item['length'] <= 0):
            raise ImportError('Ausschließlich fehlende NFO- und Untertiteldateien dürfen später geladen werden.')
        target = save_path.joinpath(*relative.split('/'))
        if os.path.normcase(str(target)) in seen:
            raise ImportError('Vorhandene und fehlende Torrentdateien überschneiden sich.')
        seen.add(os.path.normcase(str(target)))
    total = sum(row['length'] for row in entries) + sum(row['length'] for row in missing)
    if sum(row['length'] for row in missing) * 100 > total:
        raise ImportError('Fehlende Begleitdateien dürfen zusammen höchstens ein Prozent der Torrentgröße ausmachen.')
    return movie_root, torrent_root, save_path, entries


def _existing_target(path):
    try:
        with _Directory(path.parent) as directory:
            return directory.stat(path.name)
    except FileNotFoundError:
        return None


def _make_directories(root, path, created):
    current = root
    for part in path.relative_to(root).parts:
        with _Directory(current) as parent:
            child = current / part
            try:
                if parent.fd is not None:
                    os.mkdir(part, dir_fd=parent.fd)
                else:
                    os.mkdir(child)
                with _Directory(child) as checked:
                    created.append((child, checked.identity))
                parent.sync()
            except FileExistsError:
                with _Directory(child):
                    pass
            current = child


def _rollback(entries, directories):
    # Validate all created links before removing any, preserving foreign edits.
    for entry in entries:
        if entry['created']:
            _hash(entry['target_dir'], entry['target_path'].name, entry['identity'], entry['sha256'])
    for entry in reversed(entries):
        if entry['created']:
            directory, name = entry['target_dir'], entry['target_path'].name
            checked = _hash(directory, name, entry['identity'], entry['sha256'])
            _guard(directory, name, checked)
            directory.unlink(name)
    for path, identity in reversed(directories):
        with _Directory(path) as child:
            if child.identity != identity:
                raise ImportError('Ein neu erstellter Torrentordner wurde zwischenzeitlich ausgetauscht.')
        with _Directory(path.parent) as parent:
            if parent.fd is not None:
                os.rmdir(path.name, dir_fd=parent.fd)
            else:
                os.rmdir(path)
            parent.sync()


def _same_path(actual, expected):
    return isinstance(actual, str) and os.path.normcase(os.path.normpath(actual)) == os.path.normcase(str(expected))


def _check_settings(torrent, plan, allowed_states=None):
    if (not _same_path(torrent.get('save_path'), Path(plan['save_path'])) or torrent.get('auto_tmm') is not False
            or torrent.get('category') != plan['category']
            or not isinstance(torrent.get('tags'), str)
            or {tag.strip() for tag in torrent['tags'].split(',') if tag.strip()} != set(plan['tags'])
            or (torrent.get('download_path') and not _same_path(torrent['download_path'], Path(plan['save_path'])))):
        raise ImportError('qBittorrent hat Speicherpfad, Kategorie, Tags oder manuelle Pfadverwaltung nicht wie geplant übernommen.')
    if torrent.get('state') not in (allowed_states if allowed_states is not None else _STOPPED | _CHECKING):
        raise ImportError('Der importierte Torrent befindet sich nicht im erwarteten sicheren Zustand.')


def _complete_files(files, entries):
    expected = {entry['relative_path']: entry['length'] for entry in entries}
    if len(files) != len(expected):
        return False
    seen = set()
    for item in files:
        name = item.get('name')
        if (not isinstance(name, str) or name in seen or name not in expected
                or type(item.get('size')) is not int or item['size'] != expected[name]
                or item.get('progress') != 1 or type(item.get('priority')) is not int or item['priority'] <= 0):
            return False
        seen.add(name)
    return seen == set(expected)


def _fraction(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1


def _check_download_targets(plan, entries, missing):
    protected = {tuple(entry['identity']) for entry in entries}
    for item in missing:
        target = Path(plan['save_path']).joinpath(*item['relative_path'].split('/'))
        current = _existing_target(target)
        if current is not None and (current.st_nlink != 1 or tuple(_identity(current)) in protected
                or getattr(current, 'st_file_attributes', 0) & 0x400):
            raise ImportError('Eine zum Nachladen vorgemerkte Begleitdatei ist nicht sicher unabhängig von vorhandenen Dateien.')


def _checked_state(torrent, files, entries, missing):
    """Only explicitly absent, unlinked sidecars may download after confirmation."""
    expected = {row['relative_path']: row for row in entries + missing}
    absent = {row['relative_path'] for row in missing}
    if not isinstance(files, list) or len(files) != len(expected):
        return None
    seen, incomplete, missing_nfo, missing_subtitle = set(), 0, 0, 0
    for row in files:
        if not isinstance(row, dict):
            return None
        name, progress = row.get('name'), row.get('progress')
        if (not isinstance(name, str) or name in seen or name not in expected
                or type(row.get('size')) is not int or row['size'] != expected[name]['length']
                or type(row.get('priority')) is not int or row['priority'] <= 0 or not _fraction(progress)):
            return None
        seen.add(name)
        if progress != 1:
            if name not in absent:
                return None
            incomplete += 1
            missing_nfo += expected[name]['kind'] == 'nfo'
            missing_subtitle += expected[name]['kind'] == 'subtitle'
    total = sum(row['length'] for row in expected.values())
    progress, left = torrent.get('progress'), torrent.get('amount_left')
    if (not _fraction(progress) or progress < .99 or type(left) is not int or left < 0
            or left * 100 > total or left > sum(row['length'] for row in missing)
            or torrent.get('total_size') != total):
        return None
    if (incomplete == 0 and (progress != 1 or left != 0)) or (incomplete > 0 and (left == 0 or progress == 1)):
        return None
    return dict(complete=incomplete == 0, progress=float(progress), missing_nfo_count=missing_nfo,
                missing_subtitle_count=missing_subtitle)


class _CheckDeadline:
    """Allow observed checks time to finish, never an unbounded extension."""

    def __init__(self):
        now = time.monotonic()
        self.deadline = now + _RECHECK_TIMEOUT
        self.maximum = now + _CHECKING_TIMEOUT
        self.checking = False

    def active(self):
        return time.monotonic() < min(self.deadline, self.maximum)

    def observe(self, state):
        now = time.monotonic()
        checking = state in _CHECKING
        # After checking ends, give the ordinary short confirmation window
        # once. Repeated stopped/absent/incomplete replies cannot extend it.
        if checking or self.checking:
            self.deadline = min(now + _RECHECK_TIMEOUT, self.maximum)
        self.checking = checking
        return now < min(self.deadline, self.maximum)


def _wait_verified(client, plan, entries, progress, missing=None):
    missing = missing or []
    deadline = _CheckDeadline()
    ready = 0
    observed_check = False
    waiter = threading.Event()
    while deadline.active():
        _check_download_targets(plan, entries, missing)
        torrent = client.torrent_by_hash(plan['infohash'])
        if torrent is not None:
            _check_settings(torrent, plan)
            if not deadline.observe(torrent.get('state')):
                break
            if torrent.get('state') in _CHECKING:
                observed_check = True
            files = client.files(plan['infohash'])
            if not deadline.active():
                break
            complete = (observed_check and torrent.get('state') in _STOPPED
                        and _checked_state(torrent, files, entries, missing) is not None)
            ready = ready + 1 if complete else 0
            if ready >= 2:
                return
        else:
            deadline.observe(None)
            ready = 0
        _emit(progress, 'import_recheck', detail='qBittorrent prüft die Videos und Begleitdateien. Nur vorgemerkte NFOs und Untertitel dürfen fehlen.', cancellable=False)
        waiter.wait(_POLL_SECONDS)
    if not observed_check:
        raise ImportError('qBittorrent hat innerhalb von zwei Minuten keinen sichtbaren Prüfzustand gemeldet. '
                          'Ein bereits vollständiger Torrent kann über die Wiederaufnahme erneut sicher geprüft werden.')
    raise ImportError('qBittorrent konnte die Datenprüfung nicht rechtzeitig bestätigen. Laufende oder eingereihte Prüfungen '
                      'dürfen insgesamt bis zu 30 Minuten dauern. Danach müssen alle Videos und vorhandenen Begleitdateien vollständig bestätigt sein.')


def _wait_started(client, plan, entries, progress, missing=None):
    """An ACK is insufficient: require complete files and normal UP states."""
    deadline, ready = time.monotonic() + _START_TIMEOUT, 0
    missing = missing or []
    waiter = threading.Event()
    while time.monotonic() < deadline:
        _check_download_targets(plan, entries, missing)
        torrent = client.torrent_by_hash(plan['infohash'])
        if torrent is None:
            raise ImportError('Der gestartete Torrent ist nicht eindeutig vorhanden.')
        _check_settings(torrent, plan, _STARTED | _STOPPED | (_DOWNLOADING if missing else set()))
        checked = _checked_state(torrent, client.files(plan['infohash']), entries, missing)
        if checked is None:
            raise ImportError('Der Torrent meldet nach dem Start fehlende Daten außerhalb der freigegebenen Begleitdateien.')
        active = (torrent.get('state') in _STARTED and checked['complete'] or
                  torrent.get('state') in _DOWNLOADING and checked['missing_nfo_count'] + checked['missing_subtitle_count'] > 0)
        ready = ready + 1 if active else 0
        if ready >= 2:
            _check_download_targets(plan, entries, missing)
            return checked
        _emit(progress, 'import_start', detail='Videodateien geprüft. Warte auf die Startbestätigung von qBittorrent.', cancellable=False)
        waiter.wait(_POLL_SECONDS)
    raise ImportError('Der Torrentstart nach Prüfung der Videodateien konnte nicht bestätigt werden.')


def _wait_added(client, plan, progress):
    deadline = _CheckDeadline()
    waiter = threading.Event()
    while deadline.active():
        torrent = client.torrent_by_hash(plan['infohash'])
        if torrent is not None:
            _check_settings(torrent, plan)
            if not deadline.observe(torrent.get('state')):
                break
            # A stopped add may briefly report its initial file check. Wait for
            # an explicit stopped state before forcing another check: qBit 5
            # then sets FilesChecked itself, including through Qui's native API
            # which does not forward stopCondition on add.
            if torrent.get('state') in _STOPPED:
                return
        else:
            deadline.observe(None)
        _emit(progress, 'import_add', detail='Die gestoppte Torrent-Anlage wird in qBittorrent bestätigt.', cancellable=False)
        waiter.wait(_POLL_SECONDS)
    raise ImportError('qBittorrent hat die gestoppte Torrent-Anlage nicht rechtzeitig bestätigt. '
                      'Eine sichtbare initiale oder eingereihte Prüfung darf insgesamt bis zu 30 Minuten dauern.')


def execute_import(config, plan, progress, cancel):
    """Start only this new torrent after an observed, complete recheck."""
    movie_root, torrent_root, save_path, entries = _plan_paths(config, plan)
    require_writable_destination(save_path)
    missing = plan.get('missing_files', [])
    result = dict(verified=False, linked_count=0, already_linked_count=0,
                  infohash=plan['infohash'], category=plan['category'], tags=list(plan['tags']),
                  save_path=str(save_path), started=False, stopped=True, complete=False, progress=0.0,
                  missing_nfo_count=sum(row['kind'] == 'nfo' for row in missing),
                  missing_subtitle_count=sum(row['kind'] == 'subtitle' for row in missing), cancelled=False)
    client = QbitClient(config)
    add_attempted = qbit_observed = saved = False
    directories = []
    journal = new_import_journal(config, plan)
    journal_save_failed = False

    def persist(directory):
        nonlocal journal_save_failed
        try:
            _save(directory, journal)
        except Exception:
            journal_save_failed = True
            raise JournalError('Das Importjournal konnte nicht sicher gespeichert werden. Weitere Importe bleiben gesperrt.') from None

    def unresolved(directory, error, *, global_failure=False):
        reason = safe_reason(config, error)
        isolated = False
        journal.update(state='uncertain', reason=reason,
                       global_blocked=bool(global_failure or journal_save_failed or infrastructure_error(error)))
        try:
            persist(directory)
            if not journal['global_blocked']:
                pending = read_pending_imports(config, directory=directory)
                isolated = any(row['id'] == journal['id'] for row in pending)
        except Exception:
            pass
        return ImportError(reason + ' ' + _UNCERTAIN, uncertain=True, blocked=not isolated,
                           movie_blocked=isolated, safe_to_continue=isolated)

    try:
        with _journal_directory(config, plan) as directory, ExitStack() as stack:
            with _Directory(movie_root), _Directory(torrent_root):
                pass
            try:
                _cancel(cancel)
                client.login()
                client.import_preflight()
                if client.torrent_by_hash(plan['infohash']) is not None:
                    raise ImportError('Dieser Torrent ist bereits in qBittorrent vorhanden; es wird kein zweiter Import angelegt.')
                options = client.import_options()
                if plan['category'] and plan['category'] not in {item['name'] for item in options['categories']}:
                    raise ImportError('Die gewählte qBittorrent-Kategorie existiert nicht mehr.')
                if not set(plan['tags']).issubset(set(options['tags'])):
                    raise ImportError('Mindestens ein gewählter qBittorrent-Tag existiert nicht mehr.')
                _emit(progress, 'import_verify', total=len(entries), detail='Die lokalen Dateien werden erneut anhand der Torrent-Prüfsummen geprüft.')
                journal['phase'] = 'import_verify'
                verify_import_plan(config, plan, progress, cancel)
                for entry in entries:
                    _cancel(cancel)
                    source = entry['source_path']
                    entry['source_dir'] = stack.enter_context(_Directory(source.parent))
                    current = entry['source_dir'].stat(source.name)
                    if (current is None or current.st_size != entry['length']
                            or _signature(current) != entry.get('source_signature')):
                        raise ImportError('Eine lokale Datei hat sich seit der Vorschau geändert.')
                    entry['identity'] = _identity(current)
                    entry['source_stat'] = _hash(entry['source_dir'], source.name, entry['identity'], entry['sha256'], cancel)
                    target = _existing_target(entry['target_path'])
                    if target is not None and _identity(target) != entry['identity']:
                        raise ImportError('Ein Torrent-Ziel ist bereits durch eine andere Datei belegt; nichts wird überschrieben.')
                    entry['existed'] = target is not None
                    journal['files'].append(dict(source=str(source), target=str(entry['target_path']),
                                                identity=entry['identity'], sha256=entry['sha256'],
                                                length=entry['length'], existed=entry['existed']))
                    if 'torrent_anchor' in entry:
                        journal['files'][-1].update(torrent_anchor=entry['torrent_anchor'], kind=entry['kind'])
                linked_inventory.validate_rows(config, entries, movie_root, save_path, client=client, cancel=cancel)
                _cancel(cancel)
                journal['phase'] = 'import_link'
                persist(directory)
                saved = True
                for index, entry in enumerate(entries):
                    _cancel(cancel)
                    _make_directories(torrent_root, entry['target_path'].parent, directories)
                    entry['target_dir'] = stack.enter_context(_Directory(entry['target_path'].parent))
                    source, target = entry['source_path'].name, entry['target_path'].name
                    _guard(entry['source_dir'], source, entry['source_stat'])
                    if entry['existed']:
                        _hash(entry['target_dir'], target, entry['identity'], entry['sha256'], cancel)
                        result['already_linked_count'] += 1
                    else:
                        entry['target_dir'].link(entry['source_dir'], source, target)
                        entry['created'] = True
                        entry['target_dir'].sync()
                        result['linked_count'] += 1
                    _emit(progress, 'import_link', index + 1, len(entries), 'Originale Torrent-Dateinamen werden als Hardlinks angelegt.')
                for entry in entries:
                    checked = _hash(entry['target_dir'], entry['target_path'].name, entry['identity'], entry['sha256'], cancel)
                    _guard(entry['source_dir'], entry['source_path'].name, checked)
                _cancel(cancel)
                # Detect another qBit add during the potentially long SHA pass.
                if client.torrent_by_hash(plan['infohash']) is not None:
                    qbit_observed = True
                    raise ImportError('Der Torrent wurde zwischenzeitlich anderweitig in qBittorrent angelegt.')
                for item in missing:
                    if _existing_target(save_path.joinpath(*item['relative_path'].split('/'))) is not None:
                        raise ImportError('Eine zum Nachladen vorgemerkte Begleitdatei existiert inzwischen. Es wird nichts überschrieben.')
                journal['state'] = 'add_pending'
                journal['phase'] = 'import_add'
                persist(directory)
                _emit(progress, 'import_add', detail='Torrent wird gestoppt an qBittorrent übergeben.', cancellable=False)
                _cancel(cancel)  # honor a cancellation accepted before the locked callback
                # Creating links changes ctime. Recheck the journal's inode
                # evidence after linking and before the first client mutation.
                linked_inventory.validate_rows(config, journal['files'], movie_root, save_path)
                add_attempted = True
                client.add_torrent_stopped(plan['torrent_bytes'], str(save_path), plan['category'], plan['tags'])
                _wait_added(client, plan, progress)
                journal['phase'] = 'import_recheck'
                client.recheck(plan['infohash'])
                _wait_verified(client, plan, entries, progress, missing)
                journal['phase'] = 'import_verify_final'
                final_evidence = verify_import_files(journal['files'], progress=progress, cancellable=False)
                actual_domains = {_domain(item.get('url', '')) for item in client.trackers(plan['infohash'])}
                result['tracker_domains'] = sorted(set(plan.get('tracker_domains', [])) & actual_domains)
                # Durable intent precedes the one permitted normal start. A
                # crash/unknown response never results in a replay on restart.
                journal['state'] = 'start_pending'
                journal['phase'] = 'import_start'
                persist(directory)
                # Repeat settings after final filesystem confirmation.
                final = client.torrent_by_hash(plan['infohash'])
                if final is None:
                    raise ImportError('Der importierte Torrent ist nach der Prüfung nicht mehr vorhanden.')
                _check_settings(final, plan)
                if (final.get('state') not in _STOPPED or
                        _checked_state(final, client.files(plan['infohash']), entries, missing) is None):
                    raise ImportError('qBittorrent hat den Stopp oder die vollständige Prüfung aller Videos und vorhandenen Begleitdateien nicht bestätigt.')
                _emit(progress, 'import_start', detail='Alle vorhandenen Dateien sind geprüft. Der Torrent wird gestartet.', cancellable=False)
                _check_download_targets(plan, entries, missing)
                guard_verified_import_files(final_evidence)
                client.start_import(plan['infohash'])
                checked = _wait_started(client, plan, entries, progress, missing)
                journal['state'] = 'verified_started'
                journal['phase'] = 'import_cleanup'
                persist(directory)
                directory.unlink(journal['id'] + '.json')
                result.update(verified=True, started=True, stopped=False, **checked)
                result['message'] = ('Alle Torrentdateien sind vollständig geprüft. Der Torrent wurde normal gestartet.' if checked['complete'] else
                    'Videos und vorhandene Begleitdateien sind vollständig geprüft. Der Torrent wurde ab 99 Prozent gestartet. Nur vorgemerkte NFOs und Untertitel werden nachgeladen.')
                return result
            except Exception as error:
                if add_attempted or qbit_observed:
                    global_failure = False
                    if add_attempted:
                        try:
                            client.stop_import(plan['infohash'])
                        except Exception as stop_error:
                            global_failure = infrastructure_error(stop_error)
                    raise unresolved(directory, error, global_failure=global_failure) from None
                if saved:
                    _emit(progress, 'import_rollback', detail='Eigene neue Torrent-Hardlinks werden zurückgenommen.', cancellable=False)
                    try:
                        # Windows cannot remove a directory while directory handles
                        # are open; its fallback has none. POSIX fds remain anchored.
                        _rollback(entries, directories)
                        directory.unlink(journal['id'] + '.json')
                    except Exception as rollback_error:
                        journal['phase'] = 'import_rollback'
                        raise unresolved(directory, rollback_error,
                                         global_failure=infrastructure_error(error)) from None
                if isinstance(error, _Cancelled) or (cancel is not None and cancel.is_set()):
                    result.update(cancelled=True, linked_count=0, verified=False)
                    return result
                # Only our explicit film-local guards are safe to skip here:
                # no add was attempted, and all own writes have been undone.
                # Arbitrary client/network and filesystem errors remain unsafe.
                if (type(error) is ImportError and not error.uncertain and not error.blocked
                        and not infrastructure_error(error)):
                    error.safe_to_continue = True
                raise
    except JournalError as error:
        raise ImportError(str(error), uncertain=True, blocked=True) from None
    except ClientError:
        raise
    except OSError as error:
        raise ImportError(_filesystem_error(error), blocked=True) from None
    finally:
        client.close()
