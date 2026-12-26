"""Explicit, snapshot-bound release replacements using the Arr interactive import API."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading
import time
from uuid import uuid4

from flask import jsonify, request

from . import library_tags, release_arr, release_plan, release_refresh, release_sources
from .clients import ClientError, create_torrent_client
from .history import record_history
from .release_files import discard_backup, inspect_video, paths, retain, verify_backup
from .repair_fs import _content_stamp
from .scanner import _Cancelled, _FileError, _check_cancel
from .seedvault_arr import client_for, identifier
from .series_scope import validate_series_scope


_LIFETIME = 15 * 60


def _error(exc):
    if isinstance(exc, (ClientError, _FileError)):
        return str(exc)
    if isinstance(exc, OSError):
        return 'Dateizugriff fehlgeschlagen. Schreibrechte für Datenordner und Sicherung prüfen.'
    return 'Release-Wechsel konnte nicht sicher abgeschlossen werden.'


def _selected(job, data):
    ids = data.get('choices')
    if data.get('delete_backup') is not True:
        raise ClientError('Bitte die Seite neu laden und das Löschen der alten Fassung nach dem Wechsel bestätigen.')
    if (set(data) != {'plan_id', 'choices', 'confirmed', 'delete_backup'} or data.get('confirmed') is not True
            or not isinstance(ids, list) or not ids or len(ids) > 5000
            or not all(isinstance(key, str) and key in job['choices'] for key in ids)):
        raise ClientError('Bitte geprüfte Dateien auswählen und das Ersetzen ausdrücklich bestätigen.')
    choices = [job['choices'][key] for key in ids]
    if (len({c['row']['id'] for c in choices}) != len(ids)
            or len({Path(c['source']['path']) for c in choices}) != len(ids)):
        raise ClientError('Pro Bibliotheksdatei und Quelle ist nur eine Auswahl erlaubt.')
    return choices


def _selection(data):
    library = data.get('library')
    if library == 'sonarr' and set(data) == {'library', 'series_scope'}:
        return library, dict(series_scope=validate_series_scope(data['series_scope']))
    if (library in ('sonarr', 'radarr') and set(data) == {'library', 'movie_id'}
            and identifier(data['movie_id'])):
        return library, dict(movie_id=data['movie_id'])
    raise ClientError('Einen Film, eine Serie, eine Staffel oder eine Episodendatei auswählen.')


class ReleaseManager:
    def __init__(self, scans, imports):
        self.scans, self.imports, self.store = scans, imports, scans.store
        self.reset()
        # Older versions recorded a single command. Never repeat an import or
        # delete anything from a recovery record after restarting.
        with self.store.lock:
            pending = self.store._get('release_pending')
        if pending:
            for entry in pending if isinstance(pending, list) else [pending]:
                self._history(entry['library'], entry['title'], 'apply', 'error',
                              'Wechsel wurde unterbrochen. Bibliothek und Sicherung prüfen.', entry['backup_id'])
            self._checkpoint(None)

    def reset(self):
        self.job = None
        self.state = dict(running=False, action='', library='', title='', error=None, plan=None,
                          results=[], revision=uuid4().hex)

    def _checkpoint(self, value):
        with self.store.lock, self.store.db:
            self.store._put('release_pending', value)

    def _history(self, library, title, action, status, message, backup_id=''):
        record_history(self.store, dict(kind='release', status=status, library=library, movie_title=title,
            title='Release ersetzen' + (' · Vorschau' if action == 'preview' else ''),
            summary=message, details=dict(stage=action, backup_id=backup_id,
                verified=status == 'success' and action == 'apply', error=message if status == 'error' else '')),
            self.scans.config)

    def public(self):
        with self.scans.lock:
            if self.job and time.monotonic() >= self.job['expires']:
                self.job = None
                self.state.update(plan=None, error='Die Vorschau ist abgelaufen. Bitte erneut prüfen.')
            return dict(self.state, results=list(self.state['results']))

    def start(self, action, data):
        if not isinstance(data, dict):
            raise ClientError('Ungültige Anfrage für den Release-Wechsel.')
        scans = self.scans
        with scans.lock:
            if scans.state['running']:
                raise ClientError('Es läuft bereits ein Vorgang.')
            if action == 'preview':
                library, selector = _selection(data)
                job = release_plan.selection(self.store, library, selector)
                job.update(trackers=release_plan.trackers(self.store), plan_id=uuid4().hex)
                choices = None
            else:
                job = self.job
                if not job or job['plan_id'] != data.get('plan_id') or time.monotonic() >= job['expires']:
                    raise ClientError('Die Vorschau ist ungültig oder abgelaufen. Bitte erneut prüfen.')
                choices = _selected(job, data)
                if job['trackers'] != release_plan.trackers(self.store):
                    raise ClientError('Die Tracker-Auswahl hat sich geändert. Bitte erneut prüfen.')
                if job['tag_binding'] != library_tags.binding(scans, job['library']):
                    raise ClientError('Die Tag-Regeln haben sich geändert. Bitte erneut prüfen.')
                if not scans.config.repair_enabled:
                    raise PermissionError('Schreibfunktionen in Settings aktivieren.')
                self.imports._check_enabled()
            self.reset()  # A confirmed plan is single-use, even on failure.
            self.state.update(action=action, title=job['title'], library=job['library'], running=True)
            kind = 'release_' + action
            scans.cancel.clear()
            scans.state = dict(running=True, kind=kind, phase=kind, library=job['library'],
                               detail='Release-Wechsel wird vorbereitet', current=0, total=0, error=None,
                               movie_id=None, movie_title=None, cancellable=action == 'preview', cancel_requested=False)
            scans.thread = threading.Thread(target=self._run, args=(job, choices), name='linkcheck-release', daemon=True)
            scans.thread.start()

    def _preview(self, planner, job, client, qbit):
        rows = release_plan.prepare(planner, client, qbit, job, job['trackers'])
        with self.scans.lock:
            _check_cancel(self.scans.cancel)
            job['expires'] = time.monotonic() + _LIFETIME
            job['tag_binding'] = library_tags.binding(self.scans, job['library'])
            self.job = job
            self.state['plan'] = dict(plan_id=job['plan_id'], title=job['title'], library=job['library'], rows=rows,
                                      tag_notice=library_tags.notice(self.scans, job['library']),
                                      expires_at=(datetime.now(timezone.utc) + timedelta(seconds=_LIFETIME)).isoformat())
        count = sum(bool(row['options']) for row in rows)
        self._history(job['library'], job['title'], 'preview', 'success',
                      f'Für {count} von {len(rows)} Dateien wurde ein anderer Release gefunden.')

    def _replace(self, planner, job, choice, client, qbit, reports, protected, pending):
        row, source = choice['row'], choice['source']
        library = job['library']
        result = dict(title=row['title'], status='failed', backup='', target='', message='')
        submitted = False
        finished = False
        backup_id = ''
        try:
            if Path(row['path']) in protected:
                raise ClientError('qBittorrent verwendet die Datei direkt aus der Bibliothek.')
            if release_plan.trackers(self.store) != job['trackers']:
                raise ClientError('Tracker-Auswahl geändert. Bitte neu prüfen.')
            self.imports._check_enabled(plan=dict(library=library, movie_id=row['id'], infohash=source['hash'],
                files=[dict(source=source['path'], target=row['path'])]))
            new = inspect_video(planner, source['path'], source=True)
            if new.signature != choice['source_signature']:
                raise ClientError('Torrent-Datei seit der Vorschau geändert.')
            if choice['folder'] not in reports:
                reports[choice['folder']] = release_plan.reports(client, job, choice['folder'])
            if reports[choice['folder']].get(new.path) != choice['report']:
                raise ClientError('Die Bibliothek hat die Release-Daten oder die Zuordnung geändert.')
            release_sources.revalidate(qbit, job['trackers'], [source])
            old = release_plan.refresh_target(client, planner, job, choice)
            backup, token = retain(planner, job['plan_id'], row['id'], old, new)
            backup_id = backup.relative_to(planner.data).as_posix()
            result['backup'] = str(backup)
            verify_backup(old, backup)
            if (_content_stamp(inspect_video(planner, row['path']).st) != _content_stamp(old.st)
                    or inspect_video(planner, source['path'], source=True).signature != new.signature):
                raise ClientError('Dateien während der Sicherung geändert. Bitte neu prüfen.')
            entry = dict(library=library, title=row['title'], backup_id=backup_id)
            self._checkpoint([item['entry'] for item in pending.values()] + [entry])
            submitted = True
            command = release_arr.submit(client, library, choice['report']['payload'])
            release_arr.wait_for_command(client, command)
            finished = True
            updated = release_plan.refresh_target(client, planner, job, choice, replaced=True)
            result['target'] = str(updated.path)
            live = inspect_video(planner, source['path'], source=True)
            verify_backup(old, backup)
            if (updated.path == live.path or live.st.st_nlink < 2 or updated.identity != live.identity
                    or _content_stamp(live.st) != _content_stamp(new.st)):
                raise ClientError('Die Bibliothek bestätigt keinen Hardlink zur ausgewählten Torrent-Datei.')
            result.update(status='verifying', message='Hardlink bestätigt. Nachscan steht noch aus.')
            pending[row['id']] = dict(entry=entry, result=result, token=token, source=source,
                                      stamp=_content_stamp(new.st))
        except Exception as exc:
            result['message'] = _error(exc)
            if submitted:
                result['status'] = 'uncertain'
                result['message'] += ' Sicherung bleibt erhalten. Vor erneutem Import die Bibliothek prüfen.'
        if result['status'] != 'verifying':
            self._history(library, row['title'], 'apply', 'error', result['message'], backup_id)
            if submitted:
                self._checkpoint([item['entry'] for item in pending.values()] or None)
        with self.scans.lock:
            self.state['results'].append(result)
        return submitted, finished

    @staticmethod
    def _confirmed(planner, item, evidence):
        if not evidence:
            return False
        row, links = evidence
        source = item['source']
        if (row.get('path') != item['result']['target'] or row.get('size') != source['size']
                or (source['hash'], source['path']) not in links):
            return False
        target = inspect_video(planner, row['path'])
        live = inspect_video(planner, source['path'], source=True)
        return (target.path != live.path and target.st.st_nlink > 1 and live.st.st_nlink > 1
                and _content_stamp(target.st) == _content_stamp(live.st) == item['stamp'])

    def _finalize(self, planner, pending, refreshed):
        # A failure for one episode never authorizes or prevents cleanup for another.
        completed = {}
        for file_id, item in list(pending.items()):
            entry, result = item['entry'], item['result']
            status = 'uncertain'
            message = 'Der Nachscan konnte den neuen Hardlink nicht bestätigen. Sicherung bleibt erhalten.'
            try:
                if self._confirmed(planner, item, refreshed.get(file_id)):
                    status = 'completed'
                    message = 'Release ersetzt. Bereinigung unvollständig. Sicherungsordner prüfen.'
                    discard_backup(item['token'])
                    message = 'Release ersetzt. Neuer Hardlink bestätigt und alte Sicherung gelöscht.'
                    entry['backup_id'] = ''
                    completed[file_id] = dict(hash=item['source']['hash'], source=item['source']['path'],
                                              target=result['target'])
            except (ClientError, _FileError, OSError):
                pass
            with self.scans.lock:
                result.update(status=status, message=message, backup=result['backup'] if entry['backup_id'] else '')
            self._history(entry['library'], entry['title'], 'apply', 'success' if status == 'completed' else 'error',
                          message, entry['backup_id'])
            del pending[file_id]
            self._checkpoint([item['entry'] for item in pending.values()] or None)
        return completed

    def _refresh(self, planner, job, client, submitted, inventory, pending, choices):
        refreshed = {}
        try:
            refreshed = release_refresh.refresh(self.scans, planner, job, client, submitted, inventory)
        except Exception:
            # Each individual history entry already carries its own backup location.
            return 'Nachscan fehlgeschlagen. Sicherungen bleiben erhalten. Bitte die Bibliothek prüfen.'
        finally:
            completed = self._finalize(planner, pending, refreshed)
        if job['tag_binding']:
            # One failed or uncertain episode precludes changing the tags of its entire torrent.
            skipped = {c['source']['hash'] for c in choices if c['row']['id'] not in completed}
            pairs = [pair for pair in completed.values() if pair['hash'] not in skipped]
            if pairs:
                message = library_tags.apply_linked(self.scans, job['library'], pairs)
                with self.scans.lock:
                    self.state['tag_result'] = message

    def _run(self, job, choices):
        scans = self.scans
        library, action = job['library'], self.state['action']
        error = None
        submitted, pending = [], {}
        try:
            planner = paths(scans, library)
            with closing(client_for(scans.config, library)) as client, closing(create_torrent_client(scans.config)) as qbit:
                qbit.login()
                if action == 'preview':
                    self._preview(planner, job, client, qbit)
                else:
                    if release_arr.validate_settings(client, library) != job['settings']:
                        raise ClientError('Die Einstellungen zur Dateibenennung haben sich geändert. Bitte neu prüfen.')
                    inventory = qbit.torrents()
                    protected = release_sources.library_sources(qbit, job['root'], inventory=inventory)
                    reports = {}
                    for index, choice in enumerate(choices, 1):
                        scans.progress(dict(current=index, total=len(choices), detail=choice['row']['title']))
                        sent, finished = self._replace(planner, job, choice, client, qbit, reports, protected, pending)
                        if sent:
                            submitted.append(choice)
                            if not finished and index < len(choices):
                                error = (f'Importauftrag noch nicht bestätigt. {len(choices) - index} weitere '
                                         'Dateien wurden zur Sicherheit ausgelassen. Bitte die Bibliothek prüfen.')
                                self._history(library, job['title'], action, 'error', error)
                                break
                    if submitted:
                        warning = self._refresh(planner, job, client, submitted, inventory, pending, choices)
                        if warning:
                            error = ' '.join(filter(None, (error, warning)))
        except _Cancelled:
            error = 'Vorschau abgebrochen.'
            self._history(library, job['title'], action, 'cancelled', error)
        except Exception as exc:
            error = _error(exc)
            self._history(library, job['title'], action, 'error', error)
        finally:
            with scans.lock:
                self.state.update(error=error, running=False, revision=uuid4().hex)
                scans.state.update(running=False, kind='scan', phase='idle', detail='', error=None,
                                   current=0, total=0, cancel_requested=False, cancellable=True)


def register_releases(app, scans, imports):
    manager = ReleaseManager(scans, imports)
    app.extensions['linkcheck_releases'] = manager

    @app.post('/api/releases/preview')
    @app.post('/api/releases/apply')
    def releases():
        try:
            manager.start(request.path.rsplit('/', 1)[-1], request.get_json(silent=True))
            return jsonify(started=True), 202
        except PermissionError as error:
            return jsonify(error=str(error)), 403
        except ClientError as error:
            return jsonify(error=str(error)), 409

    return manager
