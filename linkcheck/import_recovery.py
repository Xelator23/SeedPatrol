"""Explicit completion of one already-added, fully complete torrent import.

No torrent is added, rechecked or relinked here. An unresolved receipt remains
authoritative until its exact files and existing torrent have been confirmed.
"""

from pathlib import Path
import re
import threading
import time

from .clients import create_torrent_client as QbitClient
from .import_journal import (JournalError, infrastructure_error, journal_identity,
                             read_pending_imports, safe_reason)
from .repair_fs import (_Cancelled, _Directory, _cancel, _emit, _identity,
                        _path, _save, _signature)
from .scanner import _domain
from . import torrent_import_fs as fs


RECOVERABLE_PHASES = frozenset({'import_recheck', 'import_verify_final', 'import_start', 'import_cleanup'})


def _receipt(config, journal_id, directory=None):
    pending = read_pending_imports(config, directory=directory)
    found = next((row for row in pending if row['id'] == journal_id), None)
    if found is None:
        raise fs.ImportError('Das offene Importjournal ist nicht mehr vorhanden.')
    if found['state'] != 'uncertain' or found['phase'] not in RECOVERABLE_PHASES:
        raise fs.ImportError('Die gestoppte Torrent-Anlage wurde bei diesem Import noch nicht bestätigt; eine manuelle Prüfung ist erforderlich.',
                             uncertain=True, blocked=False, movie_blocked=True, safe_to_continue=True)
    if found['connection_id'] != journal_identity(config, found.get('library', 'radarr'))['connection_id']:
        raise fs.ImportError('Das Importjournal gehört zu einer anderen Torrent-Verbindung. Es wird nichts gestartet.',
                             uncertain=True, blocked=False, movie_blocked=True, safe_to_continue=True)
    return found


def _manifest(journal):
    save = _path(journal['save_path'])
    files = [dict(row, relative_path=_path(row['target'], save).relative_to(save).as_posix())
             for row in journal['files']]
    return files, [dict(row) for row in journal['missing_files']]


def _plan(journal, torrent):
    category, tags = torrent.get('category'), torrent.get('tags')
    if (not isinstance(category, str) or len(category) > 1024 or any(c in category for c in '\x00\r\n')
            or not isinstance(tags, str) or len(tags) > 8192 or any(c in tags for c in '\x00\r\n')):
        raise fs.ImportError('Die aktuellen Kategorie- und Tagangaben des Torrents sind nicht eindeutig.')
    # Old receipts intentionally contain no credentials or mutable client
    # preferences. Read the current values once and never change them.
    return dict(infohash=journal['infohash'], save_path=journal['save_path'],
                category=category, tags=sorted({tag.strip() for tag in tags.split(',') if tag.strip()}))


def _complete(client, plan, files, missing, *, states=None):
    torrent = client.torrent_by_hash(plan['infohash'])
    if not isinstance(torrent, dict) or torrent.get('hash') != plan['infohash']:
        raise fs.ImportError('Der vorhandene Torrent ist nicht eindeutig in der gebundenen Verbindung vorhanden.')
    fs._check_settings(torrent, plan, states or (fs._STOPPED | fs._STARTED))
    checked = fs._checked_state(torrent, client.files(plan['infohash']), files, missing)
    if checked is None or checked['complete'] is not True:
        raise fs.ImportError('Die Wiederaufnahme erfordert 100 Prozent aller Torrentdateien einschließlich sämtlicher NFO und Untertitel.')
    return torrent


def _wait_complete(client, plan, files, missing, progress, cancel):
    """Let an existing client check finish; never submit or restart a recheck.

    The receipt's SHA values already come from a full pre-add piece proof.
    Recovery independently re-reads those bytes after this wait. It therefore
    does not depend on observing a possibly missed transient checking state.
    """
    deadline = time.monotonic() + fs._CHECKING_TIMEOUT
    waiter = cancel if cancel is not None else threading.Event()
    while True:
        _cancel(cancel)
        torrent = client.torrent_by_hash(plan['infohash'])
        if not isinstance(torrent, dict) or torrent.get('hash') != plan['infohash']:
            raise fs.ImportError('Der vorhandene Torrent ist nicht eindeutig in der gebundenen Verbindung vorhanden.')
        fs._check_settings(torrent, plan, fs._STOPPED | fs._STARTED | fs._CHECKING)
        if torrent.get('state') not in fs._CHECKING:
            return _complete(client, plan, files, missing)
        if time.monotonic() >= deadline:
            raise fs.ImportError('qBittorrent prüft noch oder wartet auf die Prüfung. Die Wartezeit von 30 Minuten ist abgelaufen; nach Abschluss erneut prüfen. Der Torrent wurde nicht verändert.')
        _emit(progress, 'import_recovery_wait', detail='qBittorrent prüft noch oder wartet auf die Prüfung. Der Checker wartet auf den Abschluss; Abbrechen beendet nur dieses Warten.')
        waiter.wait(fs._POLL_SECONDS)


def _missing_evidence(plan, files, missing):
    """Previously missing sidecars must now be separate, complete regular files."""
    protected = {tuple(row['identity']) for row in files}
    evidence = []
    for row in missing:
        path = Path(plan['save_path']).joinpath(*row['relative_path'].split('/'))
        with _Directory(path.parent) as directory:
            value = directory.stat(path.name)
            if (value is None or value.st_size != row['length'] or value.st_nlink != 1
                    or tuple(_identity(value)) in protected
                    or getattr(value, 'st_file_attributes', 0) & 0x400):
                raise fs.ImportError('Eine zuvor fehlende Begleitdatei ist nicht vollständig und sicher unabhängig vorhanden.')
            evidence.append((path, _signature(value)))
    return evidence


def _guard_missing(evidence):
    for path, signature in evidence:
        with _Directory(path.parent) as directory:
            value = directory.stat(path.name)
            if value is None or _signature(value) != signature:
                raise fs.ImportError('Eine Begleitdatei wurde während der Wiederaufnahme verändert.')


def recover_import(config, journal_id, progress, cancel):
    """Verify one scoped v2 receipt and start its existing torrent at most once."""
    if not getattr(config, 'repair_enabled', False):
        raise fs.ImportError('Schreibende Hardlink-Funktionen sind deaktiviert.')
    if not isinstance(journal_id, str) or re.fullmatch('[0-9a-f]{32}', journal_id) is None:
        raise fs.ImportError('Ungültige Kennung des offenen Imports.')
    client = None
    client_closed = False
    start_attempted = False
    journal_save_failed = False
    # A preliminary read supplies the conflict manifest; the locked read below
    # is authoritative. The lock helper independently selects its own receipt.
    try:
        original = _receipt(config, journal_id)
    except JournalError as error:
        raise fs.ImportError(str(error), uncertain=True, blocked=True) from None
    result = dict(movie_id=original['movie_id'], infohash=original['infohash'], journal_id=journal_id,
                  recovered=False, verified=False, started=False, stopped=False, cancelled=False,
                  linked_count=0, already_linked_count=len(original['files']),
                  missing_nfo_count=0, missing_subtitle_count=0, complete=False, progress=0.0)

    def persist(directory, journal):
        nonlocal journal_save_failed
        try:
            _save(directory, journal)
        except Exception:
            journal_save_failed = True
            raise JournalError('Das Importjournal konnte nicht sicher gespeichert werden. Weitere Importe bleiben gesperrt.') from None

    try:
        with fs._journal_directory(config, original, recovery_id=journal_id) as directory:
            journal = _receipt(config, journal_id, directory)
            if journal != original:
                raise fs.ImportError('Das ausgewählte Importjournal hat sich geändert. Bitte den aktuellen Vorgang erneut prüfen.',
                                     uncertain=True, blocked=False, movie_blocked=True, safe_to_continue=True)
            try:
                _cancel(cancel)
                files, missing = _manifest(journal)
                client = QbitClient(config)
                client.login()
                client.import_preflight()
                first = client.torrent_by_hash(journal['infohash'])
                if not isinstance(first, dict) or first.get('hash') != journal['infohash']:
                    raise fs.ImportError('Der vorhandene Torrent fehlt; die Wiederaufnahme legt keinen Torrent neu an.')
                plan = _plan(journal, first)
                first = _wait_complete(client, plan, files, missing, progress, cancel)
                already_started = first['state'] in fs._STARTED
                result.update(category=plan['category'], tags=plan['tags'], save_path=plan['save_path'],
                              already_started=already_started, stopped=not already_started)
                _emit(progress, 'import_recovery_verify', total=len(files),
                      detail='Vorhandene Hardlinks und alle Torrentdateien werden vor dem Abschluss erneut geprüft.')
                missing_proof = _missing_evidence(plan, files, missing)
                def hash_progress(event):
                    if progress:
                        progress(dict(event, phase='import_recovery_verify'))
                evidence = fs.verify_import_files(journal['files'], cancel, hash_progress)
                _cancel(cancel)
                domains = sorted({domain for row in client.trackers(plan['infohash'])
                                  if isinstance(row, dict) and (domain := _domain(row.get('url', '')))})
                expected_states = fs._STARTED if already_started else fs._STOPPED
                current = _complete(client, plan, files, missing, states=expected_states)
                fs.guard_verified_import_files(evidence)
                _guard_missing(missing_proof)
                _cancel(cancel)
                if not already_started:
                    # Durable intent precedes our sole start request. Once this
                    # boundary is crossed, cancellation must not replay/abandon it.
                    _emit(progress, 'import_start', detail='Alle vorhandenen Dateien sind vollständig bestätigt; der Torrent wird normal gestartet.', cancellable=False)
                    _cancel(cancel)
                    journal.update(state='start_pending', phase='import_start', global_blocked=True, reason='')
                    persist(directory, journal)
                    # The durable write may itself take time. Do not start on
                    # filesystem or client evidence captured before that write.
                    _complete(client, plan, files, missing, states=fs._STOPPED)
                    fs.guard_verified_import_files(evidence)
                    _guard_missing(missing_proof)
                    start_attempted = True
                    client.start_import(plan['infohash'])
                checked = fs._wait_started(client, plan, files, progress, missing)
                if checked['complete'] is not True:
                    raise fs.ImportError('Der vorhandene Torrent ist nach dem Start nicht mehr vollständig.')
                fs.guard_verified_import_files(evidence)
                _guard_missing(missing_proof)
                # Close while the receipt still exists: a cleanup failure must
                # never remove the last durable evidence of an uncertain result.
                client.close()
                client_closed = True
                journal.update(state='verified_started', phase='import_cleanup', global_blocked=True, reason='')
                persist(directory, journal)
                directory.unlink(journal_id + '.json')
                result.update(recovered=True, verified=True, started=True, stopped=False,
                              tracker_domains=domains, torrent_name=current.get('name', ''),
                              source_paths=[row['source'] for row in files], **checked,
                              message='Der vorhandene Import wurde vollständig geprüft und bestätigt. Der Torrent läuft normal.')
                return result
            except Exception as error:
                if isinstance(error, _Cancelled) and not start_attempted:
                    # All cancellable work precedes journal mutation and our start.
                    result.update(cancelled=True)
                    return result
                global_failure = bool(journal_save_failed or infrastructure_error(error))
                if start_attempted:
                    try:
                        client.stop_import(journal['infohash'])
                    except Exception as stop_error:
                        global_failure |= infrastructure_error(stop_error)
                reason = safe_reason(config, error)
                journal.update(state='uncertain', reason=reason, global_blocked=global_failure)
                isolated = False
                try:
                    persist(directory, journal)
                    if not journal['global_blocked']:
                        isolated = any(row['id'] == journal_id for row in read_pending_imports(config, directory=directory))
                except Exception:
                    pass
                raise fs.ImportError(reason + ' Das Importjournal bleibt zur weiteren Prüfung erhalten.',
                                     uncertain=True, blocked=not isolated, movie_blocked=isolated,
                                     safe_to_continue=isolated) from None
    except JournalError as error:
        raise fs.ImportError(str(error), uncertain=True, blocked=True) from None
    finally:
        if client is not None and not client_closed:
            try:
                client.close()
            except Exception:
                # Any first close failure above is already persisted. Do not
                # replace a scoped failure/cancellation with secret-bearing text.
                pass
