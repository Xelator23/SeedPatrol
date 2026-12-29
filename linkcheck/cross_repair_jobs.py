"""Instance-bound cross-seed previews and optional, independent repair intervals."""

from datetime import datetime, timedelta, timezone
import hmac
import logging
import secrets
import threading
import time

from flask import jsonify, request

from . import cross_repair
from .clients import ClientError
from .history import record_history
from .scan_actions import _InstanceStore, _selection
from .scanner import _Cancelled, _check_cancel

logger = logging.getLogger(__name__)
_KEY = 'cross_repair_automation'
_DEFAULT = dict(enabled=False, hours=6, min_progress=99.7, nfo=True, subtitles=False)
_EMPTY = dict(next_run=None, last_run=None, last_status=None, last_report='')
_PLAN_SECONDS = 900


def _validate(data, targets):
    if not isinstance(data, dict) or set(data) != {'schedules'} or not isinstance(data['schedules'], list):
        raise ValueError('Ungültige Einstellungen für die Cross-Seed-Reparatur.')
    seen = set()
    for row in data['schedules']:
        if (not isinstance(row, dict) or set(row) != _DEFAULT.keys() | {'id'}
                or not isinstance(row['id'], str) or row['id'] not in targets or row['id'] in seen
                or any(type(row[k]) is not bool for k in ('enabled', 'nfo', 'subtitles'))):
            raise ValueError('Ungültiger Zeitplan. Bitte die Automatik neu laden.')
        if not (row['nfo'] or row['subtitles']):
            raise ValueError('Bitte NFOs oder Untertitel auswählen.')
        if type(row['hours']) is not int or not 1 <= row['hours'] <= 168:
            raise ValueError('Das Intervall muss 1 bis 168 ganze Stunden betragen.')
        limit = row['min_progress']
        if type(limit) not in (int, float) or not 90 <= limit <= 99.9 or round(limit, 1) != limit:
            raise ValueError('Bitte 90 bis 99,9 Prozent mit höchstens einer Nachkommastelle angeben.')
        seen.add(row['id'])
    if seen != set(targets):
        raise ValueError('Die Instanzliste hat sich geändert. Bitte die Automatik neu laden.')


def _next(row, now):
    return (now + timedelta(hours=row['hours'])).isoformat() if row['enabled'] else None


class CrossRepairJobs:
    def __init__(self, scheduler):
        self.scheduler = scheduler
        self.manager, self.store = scheduler.manager, scheduler.store
        with self.store.lock:
            self.rows = self.store._get(_KEY, {})
        for row in self.rows.values():
            if row['last_status'] == 'running':
                row['last_status'] = 'interrupted'
        self.reset()

    def reset(self):
        self.plan = self.result = self.error = self.target_id = None

    def _targets(self):
        return {key: value for key, value in self.scheduler._targets().items() if key != 'seedvault'}

    def _scope(self, key):
        config = self.scheduler._config(key)
        if not config:
            raise ClientError('Zuerst die Bibliothek und die Torrent-Verbindung einrichten.')
        groups, _ = _selection(self.store)
        hosts = frozenset(host for group in groups.values() for host in group)
        if not hosts:
            raise ClientError('Zuerst mindestens einen Tracker auswählen.')
        row = self.rows.get(key, _DEFAULT)
        return dict(config=config, hosts=hosts, groups=groups,
                    options={k: row[k] for k in ('min_progress', 'nfo', 'subtitles')})

    def has_preview(self):
        if self.plan and time.monotonic() >= self.plan['expires']:
            self.plan = None
        return bool(self.plan and self.plan['plans'])

    def public(self):
        with self.manager.lock:
            schedules = []
            for key, target in self._targets().items():
                try:
                    self._scope(key)
                    available = True
                    hint = '' if self.manager.config.repair_enabled else 'Zuerst die Schreibfunktionen aktivieren.'
                except ClientError as error:
                    available, hint = False, str(error)
                schedules.append({**_DEFAULT, **_EMPTY, **self.rows.get(key, {}), **target,
                                  'id': key, 'available': available, 'repair_hint': hint})
            self.has_preview()
            state = self.manager.state
            running = state['running'] and state.get('kind', '').startswith('cross_repair_')
            return dict(schedules=schedules, target_id=self.target_id, running=running,
                        phase=state['phase'] if running else '', current=state['current'] if running else 0,
                        total=state['total'] if running else 0, error=self.error, result=self.result,
                        plan=self.plan['public'] if self.plan else None)

    def _save(self, rows):
        with self.store.lock, self.store.db:
            self.store._put(_KEY, rows)
        self.rows = rows

    def _update(self, key, **values):
        self._save({**self.rows, key: dict(self.rows[key], **values)})

    def configure(self, data, now):
        with self.manager.lock:
            _validate(data, self._targets())
            rows = {}
            for draft in data['schedules']:
                key = draft['id']
                old = self.rows.get(key, _DEFAULT)
                if draft['enabled'] and not old['enabled']:
                    if not self.manager.config.repair_enabled:
                        raise ValueError('Zuerst die Schreibfunktionen aktivieren.')
                    try:
                        self._scope(key)
                    except ClientError as error:
                        raise ValueError(str(error)) from error
                row = {**_EMPTY, **old, **draft}
                if old['hours'] != row['hours'] or old['enabled'] != row['enabled']:
                    row['next_run'] = _next(row, now)
                rows[key] = row
            self._save(rows)
            if not self.manager.state['running'] or not self.manager.state.get('kind', '').startswith('cross_repair_'):
                self.reset()
            self.scheduler.wake.set()

    def due(self, targets):
        for key, row in self.rows.items():
            if key in targets and row['enabled']:
                yield datetime.fromisoformat(row['next_run']), key

    def scheduled(self, key, now):
        self._update(key, last_status='running', last_run=now.isoformat(),
                     last_report='', next_run=_next(self.rows[key], now))
        try:
            scope = self._scope(key)
            self._check_write(key, scope, True)
            return self._launch(key, scope, scheduled=True)
        except (ClientError, PermissionError) as error:
            self._update(key, last_status='unavailable', last_report=str(error))
        except Exception as error:
            logger.error('Scheduled cross-seed repair failed to start (%s)', type(error).__name__)
            self._update(key, last_status='error', last_report='Reparatur konnte nicht starten.')

    def finish(self, key, status, message, now):
        row = self.rows.get(key)
        if row:
            due = row['next_run']
            if due and datetime.fromisoformat(due) <= now:
                due = _next(row, now)
            self._update(key, last_status=status, last_report=message, next_run=due)

    def _check_write(self, key, scope, scheduled, plan=None):
        with self.manager.lock:
            if not self.manager.config.repair_enabled:
                raise PermissionError('Zuerst die Schreibfunktionen aktivieren.')
            if self.scheduler.stopping.is_set() or scheduled and not self.rows.get(key, {}).get('enabled'):
                raise ClientError('Automatische Reparatur deaktiviert.')
            if self._scope(key) != scope:
                raise ClientError('Verbindung, Tracker oder Optionen wurden geändert. Bitte neu prüfen.')
            self.scheduler.actions.imports._check_enabled(plan=plan)
            if self.scheduler.actions.repair_busy():
                raise ClientError('Bitte zuerst die offene Reparatur oder Übernahme abschließen.')

    def start(self, data, applying):
        field = 'plan_id' if applying else 'id'
        if (not isinstance(data, dict) or set(data) != {field} or not isinstance(data[field], str)
                or not data[field] or not data[field].isascii()):
            raise ValueError('Ungültige Auswahl für die Cross-Seed-Reparatur.')
        with self.manager.lock:
            if self.manager.state['running']:
                raise ClientError('Es läuft bereits ein Vorgang.')
            if applying:
                if not self.has_preview() or not hmac.compare_digest(self.plan['public']['id'], data[field]):
                    raise ClientError('Vorschau ungültig oder abgelaufen. Bitte neu prüfen.')
                key, scope = self.target_id, self.plan['scope']
                self._check_write(key, scope, False)
                self._launch(key, scope, preview=self.plan)
            else:
                key = data[field]
                if key not in self._targets():
                    raise ValueError('Bitte eine gültige Radarr- oder Sonarr-Instanz wählen.')
                self._launch(key, self._scope(key))

    def _launch(self, key, scope, *, scheduled=False, preview=None):
        manager = self.manager
        library, instance = key.split(':', 1)
        kind = 'cross_repair_apply' if preview else 'cross_repair_plan'
        self.reset()
        self.target_id = key
        manager.cancel.clear()
        manager.state = dict(running=True, library=library, kind=kind, phase=kind, current=0, total=0,
                             movie_id=None, movie_title=None, cancellable=not preview, cancel_requested=False,
                             bytes_done=0, bytes_total=0, detail='Cross-Seeds werden geprüft.', error=None)
        if scheduled:
            manager.state['scheduled_instance'] = instance
        manager.thread = threading.Thread(target=self._run, args=(key, scope, scheduled, preview),
                                          name='seedpatrol-cross-repair', daemon=True)
        try:
            manager.thread.start()
        except Exception:
            manager.state.update(running=False, phase='error', error='Reparatur konnte nicht starten.')
            raise
        return manager.state

    def _run(self, key, scope, scheduled, preview):
        manager = self.manager
        started = time.monotonic()
        library, instance = key.split(':', 1)
        config, hosts, options = scope['config'], scope['hosts'], scope['options']
        label = self._targets()[key]['label']
        base = dict(target_id=key, label=label)
        details = dict(scope='library', stage='preview')
        status, message, partial = 'success', '', False

        def progress(update):
            manager.progress({k: v for k, v in update.items() if k not in ('phase', 'cancellable')})

        def check_write(plan):
            self._check_write(key, scope, scheduled, plan)

        try:
            if preview:
                plans, warnings = preview['plans'], preview['public']['warnings']
            else:
                plans, warnings = cross_repair.preview(config, library, hosts, options, progress, manager.cancel)
            details.update(file_count=sum(len(p['files']) for p in plans), warning_count=len(warnings))
            with manager.lock:
                _check_cancel(manager.cancel)
                if scope != self._scope(key):
                    raise ClientError('Die Einstellungen wurden geändert. Bitte neu prüfen.')
                if not scheduled and not preview:
                    files = [dict(source=f['source'], target=f['target'], title=f['title'], kind=f['kind'],
                                  active=p['active'], name=p.get('name', ''), progress=p.get('progress'))
                             for p in plans for f in p['files']]
                    expires = datetime.now(timezone.utc) + timedelta(seconds=_PLAN_SECONDS)
                    public = dict(**base, id=secrets.token_urlsafe(32), expires_at=expires.isoformat(),
                                  files=files, warnings=warnings, active=sum(p['active'] for p in plans))
                    self.plan = dict(scope=scope, plans=plans, public=public,
                                     expires=time.monotonic() + _PLAN_SECONDS)
                    message = f'{len(files)} passende Begleitdateien gefunden. {len(warnings)} Hinweise.'
                    return
                self._check_write(key, scope, scheduled)
                manager.state.update(kind='cross_repair_apply', phase='cross_repair_apply', cancellable=False,
                                     detail='Begleitdateien verlinken', current=0, total=len(plans))
            details['stage'] = 'apply'
            result = (cross_repair.apply(config, library, hosts, options, plans, progress, manager.cancel, check_write)
                      if plans else dict(linked=0, rechecked=0, resumed=0, skipped=0, warnings=[]))
            # Keep failures during linking/recheck ahead of unrelated preview
            # notices, especially when qBittorrent had to remain stopped.
            failed = bool(result['warnings'] or result['skipped'])
            result = dict(result, **base, warnings=result['warnings'] + warnings)
            with manager.lock:
                self.result = result
            details.update(linked_count=result['linked'], files_skipped=result['skipped'],
                           warning_count=len(result['warnings']))
            partial = bool(result['skipped'] or result['warnings'])
            message = (f"{result['linked']} Dateien verlinkt, {result['rechecked']} Torrents neu geprüft, "
                       f"{result['resumed']} wieder gestartet, {result['skipped']} übersprungen.")
            if result['warnings']:
                message += ' ' + result['warnings'][0]
            if failed and (len(plans) == 1 or not result['linked']):
                status = 'error'
        except _Cancelled:
            status, message = 'cancelled', 'Cross-Seed-Prüfung abgebrochen.'
        except (ClientError, PermissionError) as error:
            status, message = 'error', str(error)
        except Exception as error:
            logger.error('Cross-seed repair failed (%s)', type(error).__name__)
            status, message = 'error', 'Cross-Seed-Reparatur fehlgeschlagen. Verbindung und Dateizugriff prüfen.'
        finally:
            with manager.lock:
                if status == 'error':
                    self.error = details['error'] = message
                details['duration_seconds'] = time.monotonic() - started
                title = 'Cross-Seed-Reparatur' if details['stage'] == 'apply' else 'Cross-Seed-Prüfung'
                store = _InstanceStore(self.store, library, instance, None)
                record_history(store, dict(kind='repair', library=library, status=status, summary=message,
                               title=('Automatik · ' if scheduled else '') + title, details=details), config)
                manager.state.update(running=False, phase='complete' if status == 'success' else status,
                                     detail=message, last_report=message, action_partial=partial,
                                     error=self.error, cancellable=False)
                self.scheduler.wake.set()


def register_cross_repair(app, jobs):
    app.extensions['linkcheck_cross_repair'] = jobs

    @app.route('/api/cross-repair', methods=['GET', 'PUT'])
    def cross_repair_settings():
        if request.method == 'PUT':
            try:
                jobs.configure(request.get_json(silent=True), datetime.now(timezone.utc))
            except ValueError as error:
                return jsonify(error=str(error)), 400
        return jsonify(jobs.public())

    @app.post('/api/cross-repair/plan')
    @app.post('/api/cross-repair/apply')
    def cross_repair_start():
        try:
            jobs.start(request.get_json(silent=True), request.path.endswith('/apply'))
        except ValueError as error:
            return jsonify(error=str(error)), 400
        except PermissionError as error:
            return jsonify(error=str(error)), 403
        except ClientError as error:
            return jsonify(error=str(error)), 409
        return jsonify(jobs.public()), 202
