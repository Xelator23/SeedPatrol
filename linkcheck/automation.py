"""Persist optional scan schedules and run them in SeedPatrol's shared worker slot."""

from datetime import datetime, timedelta, timezone
import logging
import re
import threading
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import jsonify, request

from . import instances, seedvault_tags, torrent_tags
from .clients import MAX_TORRENT_TAG_CHARS
from .cross_repair_jobs import CrossRepairJobs, register_cross_repair

logger = logging.getLogger(__name__)
_KEY = 'scan_automation'
_DEFAULT = dict(enabled=False, deep=False, mode='daily', time='03:00', hours=6,
                auto_repair=False, auto_search=False)
_IMPORT_FIELDS = {'auto_import', 'import_category', 'import_tags'}
_EMPTY = dict(next_run=None, last_run=None, last_status=None, last_report='')
_CLOCK = re.compile(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]')


def _zone(name):
    if isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_+/-]{1,100}', name):
        try:
            return ZoneInfo(name)
        except (ValueError, ZoneInfoNotFoundError):
            pass
    raise ValueError('Bitte eine gültige Zeitzone wählen.')


def _next(row, now, zone):
    """UTC instants. Intervals use elapsed hours, daily jobs use local wall time."""
    if row['mode'] == 'interval':
        return now + timedelta(hours=row['hours'])
    hour, minute = map(int, row['time'].split(':'))
    # The first occurrence wins when clocks go back. A nonexistent local
    # time moves forward by the DST gap when converted to UTC.
    local = now.astimezone(zone).replace(hour=hour, minute=minute, second=0, microsecond=0, fold=0)
    if local.astimezone(timezone.utc) <= now:
        local += timedelta(days=1)
    return local.astimezone(timezone.utc)


def _validate(data, targets):
    if (not isinstance(data, dict) or set(data) != {'timezone', 'schedules'}
            or not isinstance(data['schedules'], list)):
        raise ValueError('Ungültige Einstellungen für die Automatik.')
    zone = _zone(data['timezone'])
    seen = set()
    for row in data['schedules']:
        if (not isinstance(row, dict) or set(row) - _IMPORT_FIELDS != _DEFAULT.keys() | {'id'}
                or not isinstance(row['id'], str) or row['id'] not in targets or row['id'] in seen
                or any(type(row[k]) is not bool for k in ('enabled', 'deep', 'auto_repair', 'auto_search'))
                or (row['id'] == 'seedvault' and (row['deep'] or row['auto_repair'] or row['auto_search']))
                or row['mode'] not in ('daily', 'interval')):
            raise ValueError('Ungültiger Zeitplan. Bitte die Automatik neu laden.')
        if (not isinstance(row['time'], str) or not _CLOCK.fullmatch(row['time'])
                or type(row['hours']) is not int or not 1 <= row['hours'] <= 168):
            raise ValueError('Bitte eine Uhrzeit oder ein Intervall von 1 bis 168 ganzen Stunden angeben.')
        auto = row.get('auto_import', False)
        category, tags = row.get('import_category', ''), row.get('import_tags', [])
        if type(auto) is not bool or (row['id'] == 'seedvault' and (auto or category or tags)):
            raise ValueError('Ungültiger Auto-Import für diesen Zeitplan.')
        if auto and not (row['enabled'] and row['auto_search']):
            raise ValueError('Der Auto-Import erfordert einen aktiven Zeitplan mit Cross-Seed-Suche.')
        if (not isinstance(category, str) or len(category) > 200 or not category.isprintable()
                or category != category.strip() or (auto and not category)):
            raise ValueError('Bitte eine gültige qBittorrent-Kategorie für den Auto-Import auswählen.')
        if not torrent_tags.valid_names(tags) or len(', '.join(tags)) > MAX_TORRENT_TAG_CHARS:
            raise ValueError('Bitte gültige, eindeutige qBittorrent-Tags für den Auto-Import auswählen.')
        seen.add(row['id'])
    if seen != set(targets):
        raise ValueError('Die Instanzliste hat sich geändert. Bitte die Automatik neu laden.')
    return zone


def _timing(row, zone):
    if row['mode'] == 'daily':
        return row['enabled'], 'daily', row['time'], zone
    return row['enabled'], 'interval', row['hours']


class ScanAutomation:
    """All decisions share the scan manager lock with manual jobs and instance changes."""

    def __init__(self, manager, vault, registry, busy, actions):
        self.manager, self.vault, self.store = manager, vault, manager.store
        self.registry, self.busy = registry, busy
        self.actions = actions
        self.thread = None
        self.wake = threading.Event()
        self.stopping = threading.Event()
        self.current = None
        self._active_import = None
        self.cross_repair = CrossRepairJobs(self)
        with self.store.lock:
            self.data = self.store._get(_KEY, dict(timezone='', schedules={}))
        for row in self.data['schedules'].values():
            if row['last_status'] == 'running':
                row['last_status'] = 'interrupted'

    def _targets(self, *, include_tags=False):
        targets = {}
        for library, rows in self.registry()['instances'].items():
            for row in rows:
                label = library.capitalize()
                if len(rows) > 1:
                    label += ' · ' + row['name']
                target = dict(library=library, label=label)
                if include_tags:
                    target['tag_rules'] = instances.tag_rules(row)
                targets[library + ':' + row['id']] = target
        targets['seedvault'] = dict(library='seedvault', label='SeedVault')
        return targets

    def _config(self, key):
        if key == 'seedvault':
            settings = self.vault.settings()
            return self.vault.config if settings['enabled'] and seedvault_tags.ready(settings) else None
        library, instance = key.split(':', 1)
        registry = self.registry()
        targets = {**registry['active_instances'], library: instance}
        config = instances.resolve(self.manager.config, registry, targets)
        configured = 'sonarr_configured' if library == 'sonarr' else 'configured'
        return config if config.public()[configured] else None

    def _import_target(self, key, row):
        """A saved category only authorizes imports on the original torrent connection."""
        if (key != 'seedvault' and row.get('enabled') and row.get('auto_search') and row.get('auto_import')
                and row.get('import_category')
                and row.get('import_connection') == self.actions.imports._preference_connection(self.manager.config)):
            return key, row['import_category'], tuple(row['import_tags']), row['import_connection']
        return None

    def public(self):
        with self.manager.lock:
            rows = []
            hints = self.actions.hints()
            for key, target in self._targets(include_tags=True).items():
                row = self.data['schedules'].get(key, {}).copy()
                row['auto_import'] = self._import_target(key, row) is not None
                row.pop('import_connection', None)
                row.setdefault('import_category', '')
                row['import_tags'] = list(row.get('import_tags', []))
                options = hints if key != 'seedvault' else dict(repair_hint='', search_hint='', import_hint='')
                rows.append({**_DEFAULT, **_EMPTY, **row, **target, **options, 'id': key,
                             'available': self._config(key) is not None})
            return dict(timezone=self.data['timezone'], schedules=rows)

    def _save(self, data):
        with self.store.lock, self.store.db:
            self.store._put(_KEY, data)
        self.data = data

    def configure(self, data, now):
        with self.manager.lock:
            zone = _validate(data, self._targets())
            schedules = {}
            hints = self.actions.hints()
            for draft in data['schedules']:
                key = draft['id']
                old = self.data['schedules'].get(key, {})
                for flag, hint in [('auto_repair', 'repair_hint'), ('auto_search', 'search_hint')]:
                    if draft[flag] and not old.get(flag) and hints[hint]:
                        raise ValueError(hints[hint])
                # Legacy clients cannot authorize a write by omitting the new fields.
                row = {**_EMPTY, 'import_category': '', **old, 'auto_import': False, **draft}
                row['import_tags'] = list(row.get('import_tags', []))
                if row['auto_import']:
                    row['import_connection'] = self.actions.imports._preference_connection(self.manager.config)
                    if hints['import_hint'] and self._import_target(key, row) != self._import_target(key, old):
                        raise ValueError(hints['import_hint'])
                else:
                    row.pop('import_connection', None)
                if not old or _timing(old, self.data['timezone']) != _timing(row, data['timezone']):
                    row['next_run'] = _next(row, now, zone).isoformat() if row['enabled'] else None
                schedules[key] = row
            self._save(dict(timezone=data['timezone'], schedules=schedules))
            if self.current:
                key, job = self.current
                # Once revoked, even reverting the settings only applies to the next scan.
                if self._active_import != self._import_target(key, schedules.get(key, {})):
                    self._active_import = None
                if (job is self.manager.state and job['running'] and job['phase'] == 'automation_search'
                        and not self._enabled(key, 'auto_search')):
                    self.manager.stop()
            self.wake.set()

    def _update(self, key, **changes):
        rows = self.data['schedules'].copy()
        rows[key] = dict(rows[key], **changes)
        self._save(dict(self.data, schedules=rows))

    def _enabled(self, key, flag):
        with self.manager.lock:
            row = self.data['schedules'].get(key, {})
            if flag == 'auto_import':
                return (not self.stopping.is_set() and self._active_import is not None
                        and self._active_import == self._import_target(key, row))
            return not self.stopping.is_set() and row.get('enabled') and row.get(flag)

    def _finish(self, now):
        key, job = self.current
        status = {'complete': 'success', 'cancelled': 'cancelled'}.get(job['phase'], 'error')
        if status == 'success' and job.get('action_partial'):
            status = 'partial'
        if key.startswith('cross:'):
            self.cross_repair.finish(key.removeprefix('cross:'), status, job.get('last_report', ''), now)
        elif row := self.data['schedules'].get(key):
            # Skip slots covered by this same long-running scan.
            due = row['next_run']
            if due and datetime.fromisoformat(due) <= now:
                due = _next(row, now, _zone(self.data['timezone'])).isoformat()
            self._update(key, last_status=status, last_report=job.get('last_report', ''), next_run=due)
        self.current = None
        self._active_import = None

    def tick(self, now):
        """Start at most one due job. Return seconds until the next check."""
        with self.manager.lock:
            if self.current:
                if self.current[1]['running']:
                    return 2
                self._finish(now)
            targets = self._targets()
            queue = [(datetime.fromisoformat(row['next_run']), key)
                     for key, row in self.data['schedules'].items() if key in targets and row['enabled']]
            queue.extend((due, 'cross:' + key) for due, key in self.cross_repair.due(targets))
            for due, key in sorted(queue):
                if due > now:
                    return min((due - now).total_seconds(), 60)
                if self.manager.state['running'] or self.busy():
                    return 5
                if key.startswith('cross:'):
                    if self.cross_repair.has_preview():
                        continue
                    job = self.cross_repair.scheduled(key.removeprefix('cross:'), now)
                    if job:
                        self.current = key, job
                    return 2
                # Defer only SeedVault while a takeover preview is open.
                if key != 'seedvault' or not self.vault.plan or self.vault.plan['expires'] <= time.monotonic():
                    break
            else:
                return 5 if queue else None
            row = self.data['schedules'][key]
            config = self._config(key)
            # Claim and advance the slot on disk before launching a worker. After
            # downtime, multiple missed runs coalesce into this one scan.
            self._update(key, last_run=now.isoformat(), last_report='', last_status='running' if config else 'unavailable',
                         next_run=_next(row, now, _zone(self.data['timezone'])).isoformat())
            if not config:
                return 0
            try:
                if key == 'seedvault':
                    self.vault.start('scan', {}, scheduled=True)
                    job = self.vault.job
                else:
                    library, instance = key.split(':', 1)
                    self._active_import = self._import_target(key, row)
                    row = dict(row, auto_import=self._active_import is not None)
                    followup = self.actions.prepare(config, library, instance, row,
                                                    lambda flag: self._enabled(key, flag))
                    if not self.manager.start(library=library, deep=row['deep'], scheduled_instance=instance,
                                              scheduled_config=config, followup=followup):
                        raise RuntimeError('Scan slot unavailable')
                    job = self.manager.state
                self.current = key, job
            except Exception as error:
                self._active_import = None
                logger.error('Scheduled scan could not start (%s)', type(error).__name__)
                self._update(key, last_status='error')
            return 2

    def _run(self):
        while True:
            self.wake.clear()
            if self.stopping.is_set():
                return
            try:
                delay = self.tick(datetime.now(timezone.utc))
            except Exception as error:
                logger.error('Scan automation failed (%s)', type(error).__name__)
                delay = 30
            self.wake.wait(delay)

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, name='seedpatrol-automation', daemon=True)
            self.thread.start()

    def stop(self):
        self.stopping.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=5)


def register_automation(app, manager, vault, registry, busy, actions):
    scheduler = ScanAutomation(manager, vault, registry, busy, actions)
    app.extensions['linkcheck_automation'] = scheduler
    register_cross_repair(app, scheduler.cross_repair)

    @app.get('/api/automation')
    def automation_status():
        return jsonify(scheduler.public())

    @app.put('/api/automation')
    def save_automation():
        try:
            scheduler.configure(request.get_json(silent=True), datetime.now(timezone.utc))
        except ValueError as error:
            return jsonify(error=str(error)), 400
        return jsonify(scheduler.public())
