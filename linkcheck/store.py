import json
import os
import sqlite3
import stat
import threading
from datetime import datetime, timezone
from pathlib import Path

from .history import sanitize_event
from .tracker_groups import count_open_series, selected_host_groups, sonarr_link_patterns
from .tracker_sources import QuiTrackerStore


class Store(QuiTrackerStore):
    """Persistent registry, preferences, last scan and content hash cache."""

    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = None if str(path) == ':memory:' else Path(path)
        self.lock = threading.RLock()
        self._poster_ids = {}
        self._sonarr_count = None
        self._secure_database_files(create=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA busy_timeout=10000')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS trackers (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, ignored INTEGER NOT NULL DEFAULT 0,
                group_id TEXT);
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS hashes (
                signature TEXT PRIMARY KEY, digest TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL, event TEXT NOT NULL,
                arr_instance TEXT NOT NULL DEFAULT 'default');
        ''')
        if 'group_id' not in {row['name'] for row in self.db.execute('PRAGMA table_info(trackers)')}:
            self.db.execute('ALTER TABLE trackers ADD COLUMN group_id TEXT')
        if 'arr_instance' not in {row['name'] for row in self.db.execute('PRAGMA table_info(history)')}:
            self.db.execute("ALTER TABLE history ADD COLUMN arr_instance TEXT NOT NULL DEFAULT 'default'")
        self.db.execute('CREATE INDEX IF NOT EXISTS trackers_group_id ON trackers(group_id)')
        self.db.commit()
        self._secure_database_files()

    def _secure_database_files(self, create=False):
        """Protect only our own regular DB/WAL/SHM files; never follow links."""
        if os.name != 'posix' or self.path is None:
            return
        for suffix in ('', '-wal', '-shm'):
            path = Path(str(self.path) + suffix)
            flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
            if create and not suffix:
                flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
            try:
                descriptor = os.open(path, flags, 0o600)
            except FileNotFoundError:
                if create and not suffix:
                    raise
                continue
            try:
                current = os.fstat(descriptor)
                named = os.lstat(path)
                if (not stat.S_ISREG(current.st_mode) or not stat.S_ISREG(named.st_mode)
                        or current.st_nlink != 1 or (current.st_dev, current.st_ino) != (named.st_dev, named.st_ino)):
                    raise OSError('Configuration database must be a regular file without additional links')
                os.fchmod(descriptor, 0o600)
            finally:
                os.close(descriptor)

    def close(self):
        with self.lock:
            self.db.close()

    def register_trackers(self, domains):
        with self.lock, self.db:
            if getattr(self, '_qui_scope', None):
                self._register_qui_trackers(domains)
                return
            for domain in sorted(set(domains)):
                self.db.execute('INSERT OR IGNORE INTO trackers(id,name) VALUES (?,?)',
                                (domain, domain))
            prefs = self._get('preferences', {'selected_trackers': None, 'missing_mode': 'any'})
            active = [row['id'] for row in self.list_trackers() if not row['ignored']]
            if prefs['selected_trackers'] is None and active:
                prefs['selected_trackers'] = [next((item for item in active if 'rocket' in item), active[0])]
                self._put('preferences', prefs)

    def list_trackers(self):
        with self.lock:
            if getattr(self, '_qui_scope', None):
                return self._qui_groups()
            rows = list(self.db.execute('SELECT * FROM trackers ORDER BY name COLLATE NOCASE, id'))
            hosts = {}
            for row in rows:
                hosts.setdefault(row['group_id'] or row['id'], []).append(row['id'])
            return [dict(id=row['id'], name=row['name'], ignored=bool(row['ignored']),
                         hosts=sorted(hosts[row['id']]))
                    for row in rows if row['group_id'] is None]

    def list_tracker_hosts(self):
        """Return raw domains for scanning, with the logical group's ignore state."""
        with self.lock:
            if getattr(self, '_qui_scope', None):
                return [dict(id=host, name=host, ignored=group['ignored'])
                        for group in self._qui_groups() for host in group['hosts']]
            return [dict(id=row['id'], name=row['name'], ignored=bool(row['ignored']))
                    for row in self.db.execute('''
                        SELECT host.id, host.name, COALESCE(root.ignored, host.ignored) AS ignored
                        FROM trackers AS host LEFT JOIN trackers AS root ON host.group_id=root.id
                        ORDER BY host.name COLLATE NOCASE, host.id
                    ''')]

    def _tracker_root(self, tracker_id):
        row = self.db.execute('SELECT * FROM trackers WHERE id=? AND group_id IS NULL',
                              (tracker_id,)).fetchone()
        if row is None:
            raise KeyError(tracker_id)
        return row

    def merge_trackers(self, target_id, source_ids):
        """Merge entire active groups while keeping every original domain and name."""
        if getattr(self, '_qui_scope', None):
            raise ValueError('Namen und Gruppen werden in Qui verwaltet.')
        if isinstance(source_ids, (str, bytes)):
            raise ValueError('source_ids must contain distinct tracker IDs')
        source_ids = list(source_ids)
        if not source_ids or len(set(source_ids)) != len(source_ids) or target_id in source_ids:
            raise ValueError('Choose distinct source trackers different from the target')
        with self.lock, self.db:
            roots = [self._tracker_root(item) for item in [target_id, *source_ids]]
            if any(row['ignored'] for row in roots):
                raise ValueError('Ignored trackers cannot be merged')
            prefs = self._get('preferences', {'selected_trackers': None, 'missing_mode': 'any'})
            for source_id in source_ids:
                self.db.execute('UPDATE trackers SET group_id=? WHERE id=? OR group_id=?',
                                (target_id, source_id, source_id))
            if prefs['selected_trackers'] is not None:
                sources = set(source_ids)
                prefs['selected_trackers'] = list(dict.fromkeys(
                    target_id if item in sources else item for item in prefs['selected_trackers']))
                self._put('preferences', prefs)

    def split_tracker(self, tracker_id):
        """Dissolve a logical group; only the original root keeps its selection."""
        if getattr(self, '_qui_scope', None):
            raise ValueError('Namen und Gruppen werden in Qui verwaltet.')
        with self.lock, self.db:
            root = self._tracker_root(tracker_id)
            aliases = {row['id'] for row in self.db.execute(
                'SELECT id FROM trackers WHERE group_id=?', (tracker_id,))}
            if not aliases:
                raise ValueError('Tracker has no grouped hosts to split')
            self.db.execute('UPDATE trackers SET group_id=NULL, ignored=? WHERE group_id=?',
                            (root['ignored'], tracker_id))
            prefs = self._get('preferences', {'selected_trackers': None, 'missing_mode': 'any'})
            if prefs['selected_trackers'] is not None:
                prefs['selected_trackers'] = [item for item in prefs['selected_trackers']
                                             if item not in aliases]
                self._put('preferences', prefs)

    def update_tracker(self, tracker_id, ignored=None, name=None):
        with self.lock, self.db:
            if getattr(self, '_qui_scope', None):
                self._update_qui_tracker(tracker_id, ignored, name)
                return
            self._tracker_root(tracker_id)
            if name is not None:
                self.db.execute('UPDATE trackers SET name=? WHERE id=?', (name, tracker_id))
            if ignored is not None:
                self.db.execute('UPDATE trackers SET ignored=? WHERE id=?', (int(ignored), tracker_id))
                if ignored:
                    preferences = self.preferences()
                    if preferences['selected_trackers'] is not None:
                        preferences['selected_trackers'] = [item for item in preferences['selected_trackers']
                                                            if item != tracker_id]
                        self._put('preferences', preferences)

    def _get(self, key, default=None):
        row = self.db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        return json.loads(row['value']) if row else default

    def _put(self, key, value):
        self.db.execute('INSERT INTO settings(key,value) VALUES (?,?) '
                        'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                        (key, json.dumps(value, ensure_ascii=False)))

    def preferences(self):
        with self.lock:
            prefs = self._get(self._prefs_key(), {'selected_trackers': None, 'missing_mode': 'any'})
            active = {item['id'] for item in self.list_trackers() if not item['ignored']}
            if prefs['selected_trackers'] is not None:
                prefs['selected_trackers'] = [item for item in prefs['selected_trackers'] if item in active]
            return prefs

    def set_preferences(self, selected_trackers, missing_mode):
        with self.lock, self.db:
            active = {item['id'] for item in self.list_trackers() if not item['ignored']}
            self._put(self._prefs_key(), {
                'selected_trackers': list(dict.fromkeys(item for item in selected_trackers if item in active)),
                'missing_mode': missing_mode,
            })

    @staticmethod
    def _import_preferences_key(connection_id):
        if (not isinstance(connection_id, str) or len(connection_id) != 64
                or any(char not in '0123456789abcdef' for char in connection_id)):
            raise ValueError('Invalid torrent connection identity')
        return 'torrent_import_preferences:' + connection_id

    def import_preferences(self, connection_id):
        """Only a category name is durable; paths and tags always come from the service."""
        key = self._import_preferences_key(connection_id)
        with self.lock:
            value = self._get(key, {})
            category = value.get('category', '') if isinstance(value, dict) else ''
            if (not isinstance(category, str) or len(category) > 255
                    or any(ord(char) < 32 or ord(char) == 127 for char in category)):
                category = ''
            return dict(category=category, connection_id=connection_id)

    def set_import_preferences(self, connection_id, category):
        key = self._import_preferences_key(connection_id)
        if (not isinstance(category, str) or len(category) > 255
                or any(ord(char) < 32 or ord(char) == 127 for char in category)):
            raise ValueError('Invalid torrent category')
        with self.lock, self.db:
            self._put(key, {'category': category})

    def instance_registry(self):
        """Internal only. Like connection_settings, this contains credentials."""
        with self.lock:
            return self._get('arr_instances')

    def active_instance(self, library):
        if library not in ('radarr', 'sonarr'):
            raise ValueError('Unbekannte Bibliothek.')
        registry = self.instance_registry()
        return registry['active_instances'][library] if registry is not None else 'default'

    @staticmethod
    def _instance_key(key, instance):
        # Keep the original keys for pre-existing installations and snapshots.
        return key if instance == 'default' else key + ':' + instance

    def _snapshot_key(self, library, instance=None):
        if library not in ('radarr', 'sonarr'):
            raise ValueError('Unbekannte Bibliothek.')
        key = 'sonarr_snapshot' if library == 'sonarr' else 'snapshot'
        return self._instance_key(key, self.active_instance(library) if instance is None else instance)

    def snapshot(self, library='radarr', *, instance_id=None):
        with self.lock:
            return self._get(self._snapshot_key(library, instance_id))

    def _write_instance(self, library, instance_id, *, allow_inactive=True):
        active = self.active_instance(library)
        if instance_id is None or instance_id == active:
            return active
        registry = self.instance_registry() or {}
        rows = registry.get('instances', {}).get(library, [])
        if not allow_inactive or not any(row['id'] == instance_id for row in rows):
            raise ValueError('Invalid target instance')
        return instance_id

    def set_snapshot(self, snapshot, library='radarr', *, instance_id=None):
        with self.lock, self.db:
            instance = self._write_instance(library, instance_id)
            self._poster_ids.pop(library, None)
            self._put(self._snapshot_key(library, instance), snapshot)
            if library == 'sonarr':
                counts = ('series_count', 'episode_count', 'excluded_no_file')
                self._put(self._instance_key('sonarr_summary', instance),
                          {k: snapshot.get(k, 0) for k in counts} if snapshot else None)
                self._put(self._instance_key('sonarr_links', instance),
                          sonarr_link_patterns(snapshot) if snapshot else None)
                self._sonarr_count = None

    def has_poster(self, library, identity):
        # A series library can have tens of thousands of episodes. Decode its
        # snapshot once for all poster requests, retaining only the allowed IDs.
        with self.lock:
            if library not in self._poster_ids:
                key = 'series_id' if library == 'sonarr' else 'id'
                records = (self.snapshot(library) or {}).get('movies', [])
                self._poster_ids[library] = {record.get(key) for record in records}
            return identity in self._poster_ids[library]

    def sonarr_summary(self):
        with self.lock:
            return self._get(self._instance_key('sonarr_summary', self.active_instance('sonarr')))

    def sonarr_open_count(self, trackers, preferences):
        with self.lock:
            groups = selected_host_groups(trackers, preferences)
            if not groups:
                return None
            instance = self.active_instance('sonarr')
            mode = preferences.get('missing_mode', 'any')
            signature = (instance, groups, mode)
            if self._sonarr_count and self._sonarr_count[0] == signature:
                return self._sonarr_count[1]
            key = self._instance_key('sonarr_links', instance)
            patterns = self._get(key)
            if patterns is None and self.sonarr_summary() is not None:
                # Upgrade an existing scan once, without contacting Sonarr.
                snapshot = self.snapshot('sonarr')
                if snapshot:
                    patterns = sonarr_link_patterns(snapshot)
                    with self.db:
                        self._put(key, patterns)
            count = count_open_series(patterns, groups, mode) if patterns is not None else None
            self._sonarr_count = (signature, count)
            return count

    def qui_job(self):
        """Return the durable Qui receipt, separate from history and scan results."""
        with self.lock:
            return self._get(self._instance_key('qui_job', self.active_instance('radarr')))

    def qui_batch(self):
        """Durable film queue; normalized metadata only, no raw service payloads."""
        with self.lock:
            return self._get(self._instance_key('qui_batch', self.active_instance('radarr')))

    def set_qui_batch(self, batch):
        if batch is not None:
            if not isinstance(batch, dict) or not all(isinstance(key, str) for key in batch):
                raise ValueError('Qui batch must be a dictionary or null')
            encoded = json.dumps(batch, ensure_ascii=False, allow_nan=False)
            if len(encoded.encode('utf-8')) > 4 * 1024 * 1024:
                raise ValueError('Qui batch is too large')
        with self.lock, self.db:
            key = self._instance_key('qui_batch', self.active_instance('radarr'))
            if batch is None:
                self.db.execute('DELETE FROM settings WHERE key=?', (key,))
            else:
                self._put(key, batch)

    def set_qui_job(self, job):
        """Persist caller-allowlisted job metadata; never accept raw API responses."""
        if job is not None:
            if not isinstance(job, dict) or not all(isinstance(key, str) for key in job):
                raise ValueError('Qui job must be a dictionary or null')
            encoded = json.dumps(job, ensure_ascii=False, allow_nan=False)
            if len(encoded.encode('utf-8')) > 128 * 1024:
                raise ValueError('Qui job is too large')
        with self.lock, self.db:
            key = self._instance_key('qui_job', self.active_instance('radarr'))
            if job is None:
                self.db.execute('DELETE FROM settings WHERE key=?', (key,))
            else:
                self._put(key, job)

    def settings(self):
        """Internal connection overrides; the API must never expose raw secrets."""
        with self.lock:
            return self._get('connection_settings', {})

    def set_settings(self, values, invalidate_snapshot=False, invalidate_sonarr=False,
                     *, instance_registry=None, discard_instances=()):
        if not isinstance(values, dict) or not all(isinstance(key, str) for key in values):
            raise ValueError('Connection settings must be a dictionary')
        encoded = json.dumps(values, ensure_ascii=False, allow_nan=False)
        if len(encoded.encode('utf-8')) > 128 * 1024:
            raise ValueError('Connection settings are too large')
        if instance_registry is not None:
            encoded = json.dumps(instance_registry, ensure_ascii=False, allow_nan=False)
            if not isinstance(instance_registry, dict) or len(encoded.encode('utf-8')) > 1024 * 1024:
                raise ValueError('Invalid instance registry')
        with self.lock:
            # SQLite creates new WAL/SHM files with the database's permission
            # bits. Tighten any existing companions before writing credentials.
            self._secure_database_files()
            with self.db:
                self._put('connection_settings', values)
                if instance_registry is not None:
                    self._put('arr_instances', instance_registry)
                    self._poster_ids.clear()
                discard = set(discard_instances)
                if invalidate_snapshot:
                    discard.add(('radarr', self.active_instance('radarr')))
                if invalidate_sonarr:
                    discard.add(('sonarr', self.active_instance('sonarr')))
                for library, instance in discard:
                    self._poster_ids.pop(library, None)
                    self.db.execute('DELETE FROM settings WHERE key=?', (self._snapshot_key(library, instance),))
                    if library == 'sonarr':
                        self._sonarr_count = None
                        self.db.execute('DELETE FROM settings WHERE key IN (?,?)',
                                        (self._instance_key('sonarr_summary', instance),
                                         self._instance_key('sonarr_links', instance)))
                self._secure_database_files()

    def instance_secrets(self):
        registry = self.instance_registry() or {}
        return [row.get(library + '_api_key', '') for library, rows in registry.get('instances', {}).items()
                for row in rows]

    def append_history(self, event, *, instance_id=None, scheduled=False):
        with self.lock, self.db:
            settings = self.settings()
            secrets = [settings.get(key, '') for key in
                       ('radarr_api_key', 'sonarr_api_key', 'qui_api_key', 'qbit_password', 'qbit_username', 'app_password')]
            secrets.extend(self.instance_secrets())
            clean = sanitize_event(event, secrets)
            scoped = (clean['kind'] in ('seedvault', 'scan', 'sha')
                      or scheduled and clean['kind'] in ('repair', 'qui', 'import'))
            instance = self._write_instance(clean['library'], instance_id, allow_inactive=scoped)
            created_at = datetime.now(timezone.utc).isoformat()
            cursor = self.db.execute('INSERT INTO history(created_at,event,arr_instance) VALUES (?,?,?)',
                                     (created_at, json.dumps(clean, ensure_ascii=False, allow_nan=False), instance))
            self.db.execute('DELETE FROM history WHERE id NOT IN (SELECT id FROM history ORDER BY id DESC LIMIT 1000)')
            return cursor.lastrowid

    def _history_scope(self):
        # Instance binding lives outside the JSON so updating a Qui report
        # never changes its owner. Older records without a library are Radarr.
        registry = self.instance_registry()
        if registry is None:
            return 'arr_instance=?', ('default',)
        active = registry['active_instances']
        clause = "arr_instance=CASE json_extract(event, '$.library') WHEN 'sonarr' THEN ? ELSE ? END"
        return clause, (active['sonarr'], active['radarr'])

    def list_history(self, limit=50, offset=0, kind=None, library=None):
        if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or offset < 0:
            raise ValueError('History limit must be 1..200 and offset nonnegative')
        if kind is not None and kind not in ('scan', 'sha', 'repair', 'import', 'qui', 'seedvault', 'release', 'tags'):
            raise ValueError('Unsupported history kind')
        if library not in (None, 'radarr', 'sonarr'):
            raise ValueError('Unsupported history library')
        with self.lock:
            scope, args = self._history_scope()
            clause = ' WHERE ' + scope
            if kind is not None:
                clause += " AND json_extract(event, '$.kind')=?"
                args += (kind,)
            if library is not None:
                clause += " AND COALESCE(json_extract(event, '$.library'),'radarr')=?"
                args += (library,)
            rows = self.db.execute('SELECT id,created_at,event FROM history' + clause + ' ORDER BY id DESC LIMIT ? OFFSET ?',
                                   (*args, limit, offset)).fetchall()
            total = self.db.execute('SELECT COUNT(*) FROM history' + clause, args).fetchone()[0]
            items = []
            for row in rows:
                item = dict(json.loads(row['event']), id=row['id'], created_at=row['created_at'])
                if item.get('kind') == 'qui':
                    details = item.setdefault('details', {})
                    if isinstance(details.pop('qui_result', None), dict):
                        details['has_qui_result'] = True
                items.append(item)
            return dict(items=items,
                        total=total, limit=limit, offset=offset)

    def get_history(self, history_id, *, scheduled_owner=None):
        if type(history_id) is not int or not 1 <= history_id <= (1 << 63) - 1:
            raise ValueError('History ID must be a positive integer')
        with self.lock:
            if scheduled_owner is None:
                scope, args = self._history_scope()
            else:
                library, instance = scheduled_owner
                scope = "arr_instance=? AND json_extract(event, '$.library')=?"
                args = (self._write_instance(library, instance), library)
            row = self.db.execute('SELECT id,created_at,event FROM history WHERE id=? AND ' + scope,
                                  (history_id, *args)).fetchone()
            return dict(json.loads(row['event']), id=row['id'], created_at=row['created_at']) if row else None

    def delete_history(self, history_id):
        if type(history_id) is not int or history_id <= 0:
            raise ValueError('History ID must be a positive integer')
        with self.lock, self.db:
            scope, args = self._history_scope()
            return self.db.execute('DELETE FROM history WHERE id=? AND ' + scope, (history_id, *args)).rowcount == 1

    def clear_history(self):
        with self.lock, self.db:
            scope, args = self._history_scope()
            return self.db.execute('DELETE FROM history WHERE ' + scope, args).rowcount

    def hash_get(self, signature):
        with self.lock:
            row = self.db.execute('SELECT digest FROM hashes WHERE signature=?', (signature,)).fetchone()
            return row['digest'] if row else None

    def hash_put(self, signature, digest):
        with self.lock, self.db:
            self.db.execute('INSERT INTO hashes(signature,digest) VALUES (?,?) '
                            'ON CONFLICT(signature) DO UPDATE SET digest=excluded.digest, '
                            'updated_at=CURRENT_TIMESTAMP', (signature, digest))
