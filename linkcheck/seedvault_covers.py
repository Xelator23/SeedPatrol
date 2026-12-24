"""Read-only, snapshot-scoped title lookup for the SeedVault browser."""

from contextlib import ExitStack, closing
from hashlib import sha256
from itertools import chain
import sqlite3
import threading
import time

from . import seedvault_arr as arr, seedvault_metadata
from .clients import ClientError
from .seedvault_scan_names import movie_title_variants


_LOOKUP_VERSION = 6


def _cover_items(snapshot):
    """Only keep inputs that affect artwork. File paths and swarm counts can change on each scan."""
    items, hints = {}, {}
    # Discs use a separate cover_key and never receive a transfer key.
    for row in chain(snapshot['items'], snapshot.get('discs', [])):
        key = row.get('key') or row.get('cover_key')
        if not key or row.get('status') == 'linked':
            continue
        if not (row.get('cover_key') or arr.identifier(row.get('arr_id')) or row.get('status') == 'unlisted'):
            continue
        if key not in items:
            items[key] = {field: row.get(field) for field in (
                'library', 'arr_id', 'title', 'year', 'external_id', 'cover_key', 'poster_revision')}
            items[key]['cover_seasons'] = set()
        if row['library'] == 'sonarr' and arr.identifier(row.get('season')):
            items[key]['cover_seasons'].add(row['season'])
        elif row['library'] == 'radarr' and row.get('cover_hint'):
            # Versions sharing one tile must not provide conflicting IDs.
            if hints.setdefault(key, row['cover_hint']) != row['cover_hint']:
                hints[key] = None
    for key, item in items.items():
        item['cover_seasons'] = sorted(item['cover_seasons'])
        item['cover_hint'] = hints.get(key)
    return items


def _reusable(entry, item):
    if not entry:
        return False
    if entry.get('chosen'):
        return True
    # A cached show may no longer fit when a new season arrives.
    if (item['cover_seasons'] != entry.get('cover_seasons', []) or item['cover_hint'] != entry.get('cover_hint')
            or item['year'] != entry.get('lookup_year', item['year'])):
        return False
    return entry['expires'] > time.time() and (
        entry.get('lookup_version') == _LOOKUP_VERSION or
        (entry.get('lookup_version') == 5 and not movie_title_variants(item)) or entry['status'] == 'ambiguous' or
        entry['status'] == 'matched' and any(row.get('url') for row in entry['candidates']))


class VaultCovers:
    """Keep the original inventory and the results of external lookups separate.

    All state changes run under scans.lock. Only the worker makes lookup requests,
    without holding that lock. A change to the requested covers or connection retires the worker.
    """

    def __init__(self, vault, snapshot):
        self.vault = vault
        self.config = vault.scans.config
        self.scanned_at = snapshot['scanned_at']
        self.titles = {}
        self.posters = {}
        self.cache = {}
        self.running = False
        self.thread = None
        cached = vault._get('metadata', {})
        self.waiting = {}
        self.items = _cover_items(snapshot)
        for key, item in self.items.items():
            if arr.identifier(item['arr_id']):
                token = self._poster(item['library'], item['arr_id'], '', item['poster_revision'] or '')
                self.titles[key] = dict(status='listed', title=item['title'], year=item['year'],
                                        poster=token)
            elif _reusable(cached.get(key), item):
                self._publish(key, item['library'], cached[key])
            else:
                self.waiting[key] = item
        self.total = len(self.items)

    def start(self):
        """Only an explicit metadata request may start external lookups."""
        if self.waiting:
            waiting, self.waiting = self.waiting, {}
            self.running = True
            self.thread = threading.Thread(target=self._run, args=(waiting,), name='seedvault-metadata', daemon=True)
            self.thread.start()

    def reuse(self, snapshot):
        """Do not interrupt ongoing lookups when all cover inputs are unchanged."""
        if self.expired() or self.items != _cover_items(snapshot):
            return False
        self.scanned_at = snapshot['scanned_at']
        return True

    def retire(self):
        # A scan can interrupt the worker between its periodic checkpoints.
        if self.running and self.cache:
            self._checkpoint()

    def expired(self):
        now = time.time()
        return not self.running and any(not e.get('chosen') and e['expires'] <= now for e in self.cache.values())

    def _poster(self, library, arr_id, url, revision=''):
        if not (arr_id or url):
            return ''
        token = sha256(f'{self.vault.prefix}{library}:{arr_id}:{url}{revision}'.encode()).hexdigest()
        self.posters[token] = (library, arr_id, url, revision)
        return token

    def _publish(self, key, library, entry):
        self.cache[key] = entry
        chosen = entry.get('chosen')
        data = dict(status='manual' if chosen else entry['status'])
        if entry['status'] == 'ambiguous':
            data['candidates'] = [{k: row[k] for k in ('title', 'year', 'external_id')}
                                  for row in entry['candidates']]
        for row in entry['candidates']:
            if entry['status'] == 'artwork':
                # Never publish an inferred ID as a confirmed match or transfer choice.
                data.update(title=row['title'], poster=self._poster(library, None, row['url']))
                break
            if entry['status'] == 'matched' or row['external_id'] == chosen:
                data.update(title=row['title'], year=row['year'], external_id=row['external_id'],
                            poster=self._poster(library, None, row['url']))
                break
        self.titles[key] = data

    def _checkpoint(self):
        try:
            self.vault._save('metadata', self.cache)
        except sqlite3.Error:
            # The artwork can still be displayed from memory. Explicit choices must persist.
            pass

    def _run(self, waiting):
        vault = self.vault
        clients = {}
        failures = {'radarr': 0, 'sonarr': 0}
        try:
            with ExitStack() as stack:
                for n, (key, item) in enumerate(waiting.items(), 1):
                    with vault.scans.lock:
                        if vault.covers is not self:
                            return
                    library = item['library']
                    try:
                        if failures[library] >= 3:
                            raise ClientError('Metadaten vorübergehend nicht verfügbar.')
                        if library not in clients:
                            clients[library] = stack.enter_context(closing(arr.client_for(self.config, library)))
                        entry = seedvault_metadata.lookup(clients[library], item)
                        failures[library] = 0
                    except (ClientError, ValueError, TypeError, OSError):
                        # A single failed service request cannot block the inventory or expose its URL.
                        failures[library] += 1
                        entry = dict(status='error', candidates=[])
                    lifetime = 86400
                    if entry['status'] == 'error':
                        lifetime = 300
                    elif entry['status'] in ('matched', 'artwork') and any(c['url'] for c in entry['candidates']):
                        lifetime = 7 * 86400
                    with vault.scans.lock:
                        if vault.covers is not self:
                            return
                        self._publish(key, library, dict(entry, lookup_version=_LOOKUP_VERSION, lookup_year=item['year'],
                                                        cover_hint=item['cover_hint'],
                                                        cover_seasons=item['cover_seasons'],
                                                        expires=time.time() + lifetime))
                        if n % 25 == 0:
                            self._checkpoint()
        finally:
            with vault.scans.lock:
                self.running = False
                if vault.covers is self:
                    self._checkpoint()

    def choose(self, key, external_id):
        entry = self.cache.get(key)
        if (not entry or entry['status'] != 'ambiguous' or external_id is not None and
                (not arr.identifier(external_id) or not any(
                    row['external_id'] == external_id for row in entry['candidates']))):
            raise ClientError('Bitte einen der vorgeschlagenen Titel wählen.')
        updated = dict(entry, chosen=external_id)
        previous = self.titles[key].get('poster')
        try:
            self.vault._save('metadata', {**self.cache, key: updated})
        except sqlite3.Error:
            raise ClientError('Zuordnung konnte nicht gespeichert werden.') from None
        self._publish(key, key.partition(':')[0], updated)
        if previous and not any(row.get('poster') == previous for row in self.titles.values()):
            self.posters.pop(previous, None)

    def status(self):
        return dict(scanned_at=self.scanned_at, running=self.running, total=self.total,
                    current=len(self.titles), titles=dict(self.titles))
