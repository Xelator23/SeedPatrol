"""SeedVault endpoints and background jobs sharing the checker's write exclusion."""

from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

from flask import Response, jsonify, request

from . import instances, seedvault_arr as arr, seedvault_scan as inventory, seedvault_transfer as transfer
from . import seedvault_tags as tags
from .clients import ClientError, create_torrent_client, valid_tag_name
from .history import record_history
from .scanner import _Cancelled, _check_cancel
from .seedvault_artwork import load_poster
from .seedvault_covers import VaultCovers
from .seedvault_naming import MissingMovieLink


def _text(value, maximum=255, *, empty=False):
    return (isinstance(value, str) and (empty or bool(value.strip())) and len(value) <= maximum
            and not re.search(r'[\x00-\x1f\x7f\ud800-\udfff]', value))


def _settings(data):
    keys = {'enabled', 'categories', 'radarr_category', 'sonarr_category', 'presets'}
    if not isinstance(data, dict) or set(data) - {'targets'} - tags.OPTIONS != keys or type(data['enabled']) is not bool:
        raise ClientError('Ungültige SeedVault-Einstellungen.')
    categories, presets = data['categories'], data['presets']
    if (not isinstance(categories, list) or not all(_text(c) for c in categories)
            or len(set(categories)) != len(categories) or not isinstance(presets, list) or len(presets) > 100):
        raise ClientError('Kategorien oder Vorlagen prüfen.')
    for library in ('radarr', 'sonarr'):
        target = data[library + '_category']
        if not _text(target, empty=True) or target in categories:
            raise ClientError('Zielkategorien müssen außerhalb der SeedVault-Auswahl liegen.')
    tags.validate(data)
    names = set()
    for p in presets:
        if (not isinstance(p, dict) or set(p) != {'library', 'name', 'profile_id', 'root', 'series_type'}
                or p['library'] not in ('radarr', 'sonarr') or not _text(p['name'], 100)
                or not arr.identifier(p['profile_id']) or not _text(p['root'], 4096)
                or p['series_type'] not in arr.SERIES_TYPES):
            raise ClientError('Vorlagen benötigen einen Namen, ein Profil und einen Bibliotheksordner.')
        names.add((p['library'], p['name'].strip().casefold()))
    if len(names) != len(presets):
        raise ClientError('Pro Bibliothek eindeutige Vorlagennamen verwenden.')
    return data


def _binding(config, library):
    """Keep retry evidence private and bound to the exact reviewed Arr connection."""
    scope = [config.data_root, config.torrent_root, *(getattr(config, k) for k in instances.FIELDS[library])]
    return sha256(json.dumps(scope).encode()).hexdigest()


def _validate_sources(original, fresh, items):
    """A transfer override may change Arr IDs, never the selected torrent files."""
    keys = ('hash', 'torrent', 'category', 'library', 'source', 'size', 'source_signature', 'season', 'episodes')
    before = {item['id']: item for item in original['items']}
    after = {item['id']: item for item in fresh['items']}
    for selected in items:
        old, new = before.get(selected['id']), after.get(selected['id'])
        if (not old or not new or not old.get('source_signature')
                or any(old.get(key) != new.get(key) for key in keys)):
            raise ClientError('Eine ausgewählte Torrent-Datei hat sich geändert. Erneut abgleichen.')
        if old.get('inferred_movie') and (old['external_id'], old['year']) != (new['external_id'], new['year']):
            raise ClientError('Die Zielinstanz bestätigt die automatische Filmzuordnung nicht. Erneut abgleichen.')


def _options(config):
    result = dict(categories=[], tags=[], warnings=[])
    try:
        with closing(create_torrent_client(config)) as qbit:
            qbit.login()
            result['categories'] = qbit.categories()
            result['tags'] = [name for name in qbit.tags() if valid_tag_name(name)]
    except ClientError as error:
        result['warnings'].append(str(error))
    for library in ('radarr', 'sonarr'):
        result[library] = dict(profiles=[], roots=[])
        if not getattr(config, library + '_api_key'):
            continue
        try:
            with closing(arr.client_for(config, library)) as client:
                result[library] = arr.options(client, config, library)
        except ClientError as error:
            result['warnings'].append(str(error))
    return result


def _validate_job(action, data):
    if not isinstance(data, dict):
        return False
    if action in ('scan', 'cancel'):
        return not data
    if action == 'apply':
        reviewed = data.get('reviewed_movies', [])
        return (set(data) <= {'token', 'reviewed_movies'} and _text(data.get('token'), 32)
                and isinstance(reviewed, list) and len(reviewed) <= 5000
                and all(_text(key, 64) for key in reviewed) and len(set(reviewed)) == len(reviewed))
    if action == 'retry':
        return (set(data) <= {'retry_id', 'allow_move', 'restore_link'} and _text(data.get('retry_id'), 32)
                and type(data.get('allow_move', False)) is bool and type(data.get('restore_link', False)) is bool)
    if action != 'preview' or set(data) - {'targets'} != {'items'}:
        return False
    items = data['items']
    return (isinstance(items, list) and 0 < len(items) <= 5000 and
            all(isinstance(row, dict) and not set(row) - {'id', 'root', 'series_type', 'profile_id'}
                and _text(row.get('id'), 64) for row in items)
            and len({row['id'] for row in items}) == len(items))


class SeedVault:
    def __init__(self, scans, imports):
        self.scans, self.imports, self.store = scans, imports, scans.store
        self.covers = None
        self.reset()

    def _retire_covers(self):
        if self.covers:
            self.covers.retire()
            self.covers = None

    def reset(self):
        self._retire_covers()
        self.registry = self.store.instance_registry() or instances.initial(self.scans.config)
        self.multi = any(len(rows) > 1 for rows in self.registry['instances'].values())
        connection = self.imports._preference_connection(self.scans.config)
        self.settings_key = 'seedvault:settings:' + connection
        with self.store.lock:
            settings = self.store._get(self.settings_key, {})
            saved = settings.get('targets', {})
        self.targets = {}
        for library, rows in self.registry['instances'].items():
            available = [r['id'] for r in rows]
            identity = saved.get(library, 'default')
            self.targets[library] = identity if identity in available else (
                'default' if 'default' in available else available[0])
        config = self.config = self._resolve(self.targets)
        scope = [connection, config.radarr_url, config.sonarr_url, config.data_root,
                 config.torrent_root, config.movie_root, config.series_root]
        # Preserve default installations' existing scan and metadata keys.
        for library, instance in self.targets.items():
            if instance != 'default':
                scope.append([library, instance])
        self.prefix = 'seedvault:' + sha256(json.dumps(scope).encode()).hexdigest() + ':'
        # Dashboard polling must not read the entire inventory on every request.
        self.open_count = inventory.open_entry_count(self._stored_snapshot(settings))
        self.revision = uuid4().hex
        self.plan = None
        self.job = dict(action='', running=False, phase='idle', current=0, total=0, detail='', error=None, results=[])
        self.transfer = None
        # A retry follows its original transfer target even after defaults change.
        self.pending_key = self.settings_key + ':pending'
        with self.store.lock, self.store.db:
            self.pending = self.store._get(self.pending_key, {})
            legacy = self._get('pending', {})
            if legacy:
                for key, proof in legacy.items():
                    proof.update(targets=self.targets, binding=_binding(config, proof['title']['library']))
                    self.pending[key] = proof
                self.store._put(self.pending_key, self.pending)
                self.store._put(self.prefix + 'pending', {})

    def _resolve(self, targets):
        try:
            return instances.resolve(self.scans.config, self.registry, targets)
        except ValueError as error:
            raise ClientError(str(error)) from None

    def _get(self, key, default=None):
        with self.store.lock:
            return self.store._get(self.prefix + key, default)

    def _save(self, key, value):
        with self.store.lock, self.store.db:
            self.store._put(self.prefix + key, value)
        if key == 'snapshot':
            self.open_count = inventory.open_entry_count(value)

    def _preset_key(self, library, identity):
        return f'{self.settings_key}:presets:{library}:{identity}'

    def _settings_for(self, targets):
        data = self.store._get(self.settings_key, dict(enabled=False, categories=[], presets=[],
                                                      radarr_category='', sonarr_category=''))
        for library, identity in targets.items():
            if identity != 'default':
                data['presets'] = [p for p in data['presets'] if p['library'] != library]
                data['presets'].extend(self.store._get(self._preset_key(library, identity), []))
        data.pop('targets', None)
        if self.multi:
            data['targets'] = targets
        return data

    def settings(self):
        with self.scans.lock, self.store.lock:
            return self._settings_for(self.targets)

    def options(self, selected):
        with self.scans.lock, self.store.lock:
            targets = {**self.targets, **selected}
            config = self._resolve(targets)
            presets = self._settings_for(targets)['presets']
        return dict(_options(config), presets=presets)

    def configure(self, data):
        data = _settings(data)
        with self.scans.lock:
            if self.scans.state['running']:
                raise ClientError('Bitte zuerst den laufenden Vorgang abschließen.')
            targets = data.get('targets', self.targets)
            self._resolve(targets)
            with self.store.lock, self.store.db:
                previous = self.settings()
                if (set(data['categories']) != set(previous['categories'])
                        or tags.scope(data) != tags.scope(previous)):
                    self.store._put(self.prefix + 'snapshot', None)
                shared = dict(data, targets=targets)
                defaults = self.store._get(self.settings_key, {}).get('presets', [])
                for library, identity in targets.items():
                    if identity != 'default':
                        presets = [p for p in data['presets'] if p['library'] == library]
                        self.store._put(self._preset_key(library, identity), presets)
                        shared['presets'] = [p for p in shared['presets'] if p['library'] != library]
                        shared['presets'].extend(p for p in defaults if p['library'] == library)
                self.store._put(self.settings_key, shared)
            self.reset()
            return self.settings()

    def _stored_snapshot(self, settings):
        snapshot = self._get('snapshot') if settings.get('enabled') else None
        if (not snapshot or sorted(settings['categories']) != snapshot.get('categories')
                or tags.scope(settings) != snapshot.get('tag_scope')):
            return None
        return snapshot

    def _snapshot(self, settings):
        snapshot = self._stored_snapshot(settings)
        if not snapshot:
            return dict(scanned_at=None, items=[], discs=[], warnings=[])
        inventory.restore_disc_names(snapshot)
        return snapshot

    def results(self, category, *, tag=None, with_covers=False):
        covers = None
        with self.scans.lock:
            settings = self.settings()
            snapshot = self._snapshot(settings)
            torrents = snapshot.get('torrents') or []
            categories = set(settings['categories']) | {t['category'] for t in torrents}
            # Scans predating tag support cannot distinguish untagged from unknown.
            available_tags = ({name for t in torrents for name in (t.get('tags') or [''])}
                              if 'tag_scope' in snapshot else set())
            if category is not None and category not in categories:
                raise ClientError('Diese Kategorie wurde nicht ausgewählt.')
            if tag is not None and tag not in available_tags:
                raise ClientError('Dieser Tag ist im aktuellen Bestand nicht verfügbar.')
            if with_covers and snapshot['scanned_at']:
                # Bind only already-known covers to this inventory. A GET never queries a catalog.
                if self.covers is None or self.covers.expired():
                    self.covers = VaultCovers(self, snapshot)
                covers = self.covers.status()
        result = inventory.summarize(snapshot, category, tag)
        result.update(available_categories=sorted(categories), available_tags=sorted(available_tags))
        result['scanned_at'] = snapshot['scanned_at']
        if covers:
            keys = {item['key'] or item.get('cover_key') for item in result['items'] if item['status'] != 'linked'}
            keys.update(disc.get('cover_key') for disc in result['discs'])
            result['cover_titles'] = {k: v for k, v in covers['titles'].items() if k in keys}
            result['covers_complete'] = covers['current'] == covers['total']
        for item in result['items']:
            for key in ('sha256', 'source_signature', 'target_signature', 'cover_hint', 'poster_revision'):
                item.pop(key, None)
        return result

    def metadata(self, data=None, *, choose=False):
        with self.scans.lock:
            if data is not None:
                keys = {'scanned_at', 'key', 'external_id'} if choose else {'scanned_at'}
                if not isinstance(data, dict) or set(data) != keys or not _text(data['scanned_at'], 64):
                    raise ClientError('Ungültige Metadatenanfrage.')
                if not choose and (self.covers is None or self.covers.expired()):
                    snapshot = self._snapshot(self.settings())
                    if snapshot['scanned_at'] == data['scanned_at']:
                        self.covers = VaultCovers(self, snapshot)
            if not self.covers or data and self.covers.scanned_at != data['scanned_at']:
                raise ClientError('Der Bestand hat sich geändert. SeedVault neu laden.')
            if data is not None and not choose:
                self.covers.start()
            if choose:
                if self.job['running'] or not _text(data['key'], 100):
                    raise ClientError('Die Zuordnung kann gerade nicht geändert werden.')
                self.covers.choose(data['key'], data['external_id'])
                self.plan = None
            return self.covers.status()

    def status(self):
        with self.scans.lock:
            enabled = self.settings()['enabled']
            if self.plan and time.monotonic() >= self.plan['expires']:
                self.plan = None
                self.job['error'] = 'Die Vorschau ist abgelaufen. Bitte erneut prüfen.'
            pending = []
            if enabled:
                for key, proof in self.pending.items():
                    message = proof['message']
                    if 'Automatische Torrentverwaltung aktiv oder unbekannt.' in message:
                        message = 'Hardlinks erstellt. Kategoriewechsel offen.'
                    entry = dict(retry_id=key, title=proof['title']['title'], message=message,
                                 restore_link=bool(proof.get('restore_link')),
                                 keep_category=bool(proof.get('keep_category')),
                                 tags_pending=bool(proof.get('tags_pending')),
                                 naming_pending=bool(proof.get('naming')), destination=proof['destination'],
                                 confirm_move=bool(not proof.get('keep_category') and not proof.get('tags_pending')
                                                   and proof.get('complete', True) and not proof.get('category_path')
                                                   and proof.get('auto_tmm') is not False))
                    if self.multi:
                        entry.update(targets=proof['targets'], library=proof['title']['library'])
                    pending.append(entry)
            return dict(self.job, enabled=enabled, revision=self.revision, pending=pending,
                        plan=self.plan['public'] if self.plan and not self.job['running'] else None,
                        results=list(self.job['results']))

    def start(self, action, data, *, scheduled=False):
        if not _validate_job(action, data):
            raise ClientError('Ungültige SeedVault-Anfrage.')
        with self.scans.lock:
            if action == 'cancel':
                if self.job['running'] and self.job['action'] in ('scan', 'preview'):
                    self.scans.stop()
                return self.status()
            if self.scans.state['running']:
                raise ClientError('Es läuft bereits ein Vorgang.')
            settings = self.settings()
            if not settings['enabled'] or not tags.ready(settings):
                raise ClientError('SeedVault in Settings aktivieren und passende Quellen auswählen.')
            if action != 'scan':
                if not self.scans.config.repair_enabled:
                    raise ClientError('Für Übernahmen REPAIR_ENABLED und Schreibzugriff auf die Daten aktivieren.')
                self.imports._check_enabled()
            targets = self.targets
            if action == 'preview':
                targets = data.get('targets', self.targets)
            elif action == 'apply':
                if (not self.plan or self.plan['expires'] <= time.monotonic()
                        or data['token'] != self.plan['public']['token'] or not self.plan['prepared']):
                    raise ClientError('Die Vorschau ist ungültig oder abgelaufen. Bitte erneut prüfen.')
                required = {entry['id'] for entry in self.plan['public']['entries']
                            if entry.get('review_movie') and not entry.get('error')}
                if required != set(data.get('reviewed_movies', [])):
                    raise ClientError('Bitte bestätige jeden vorgeschlagenen Filmtitel in der Vorschau.')
                targets = self.plan['targets']
                data = self.plan['prepared']
            elif action == 'retry':
                proof = self.pending.get(data['retry_id'])
                if not proof:
                    raise ClientError('Diese Übernahme ist nicht mehr offen.')
                if data.get('restore_link') and not proof.get('restore_link'):
                    raise ClientError('Bitte zuerst die Wiederherstellung des Film-Hardlinks prüfen.')
                library = proof['title']['library']
                targets = {**self.targets, library: proof['targets'][library]}
            config = self._resolve(targets)
            if action == 'retry' and proof['binding'] != _binding(config, library):
                raise ClientError('Die Verbindung zur ursprünglichen Zielinstanz hat sich geändert. Übernahme prüfen.')
            # The worker owns this immutable configuration until it releases the scan slot.
            # Keep all journal and write guards bound to the original manager.
            self.transfer = SimpleNamespace(config=config, targets=targets, scans=self.scans,
                                            _check_enabled=self.imports._check_enabled)
            self.plan = None
            self.scans.cancel.clear()
            self.job = dict(running=True, action=action, phase=action, current=0, total=0,
                            detail='', results=[], error=None)
            if scheduled:
                self.job['scheduled'] = True
            self.scans.state = dict(running=True, kind='seedvault', phase='seedvault', current=0, total=0,
                                    detail='SeedVault', movie_id=None, movie_title=None, error=None,
                                    cancellable=action in ('scan', 'preview'), cancel_requested=False)
            self.scans.thread = threading.Thread(target=self._run, args=(action, settings, data),
                                                name='seedvault-' + action, daemon=True)
            try:
                self.scans.thread.start()
            except Exception:
                self.job.update(running=False, phase='error')
                self.scans.state.update(running=False, phase='error')
                raise
            return self.status()

    def _progress(self, data):
        with self.scans.lock:
            self.job.update(data)
            self.scans.progress({k: v for k, v in data.items() if k != 'phase'})

    def _scan(self, settings):
        selection = {'sources': settings} if tags.scope(settings) else {}
        snapshot = inventory.scan(self.config, self.store, settings['categories'], self._progress, self.scans.cancel,
                                  **selection)
        self._reconcile_movies(settings, snapshot)
        snapshot.update(scanned_at=datetime.now(timezone.utc).isoformat(), categories=sorted(settings['categories']),
                        tag_scope=tags.scope(settings))
        with self.scans.lock:
            self._save('snapshot', snapshot)
            if self.covers and not self.covers.reuse(snapshot):
                self._retire_covers()
        return snapshot

    def _reconcile_movies(self, settings, snapshot):
        # A missing hash in the source categories is a reason to check, never proof of success.
        present = {t['hash'] for t in snapshot.get('torrents', [])}
        current = {row.get('retry_id') for row in self.job['results']}
        candidates = [(key, proof) for key, proof in self.pending.items()
                      if key not in current and transfer.pending_movie(proof) and proof['infohash'] not in present]
        if not candidates:
            return
        try:
            with closing(create_torrent_client(self.config)) as qbit:
                qbit.login()
                for key, proof in candidates:
                    _check_cancel(self.scans.cancel)
                    instance = proof['targets']['radarr']
                    try:
                        config = self._resolve({**self.targets, 'radarr': instance})
                        if proof['binding'] != _binding(config, 'radarr'):
                            continue
                        name = transfer.completed_movie(config, settings, qbit, proof)
                    except (ClientError, OSError, ValueError):
                        continue
                    if name:
                        self._remember(key)
                        record_history(self.store, dict(kind='seedvault', title='SeedVault · Übernahme bestätigt',
                            library='radarr', instance_id=instance, movie_title=proof['title']['title'],
                            summary='Filmdatei, Hardlinks und Zielkategorie beim Abgleich bestätigt.',
                            status='success', details=dict(stage='recovery')), config)
        except ClientError as error:
            snapshot['warnings'].append('Offene Übernahmen konnten nicht geprüft werden. ' + str(error))

    def _history(self, summary, *, error=False, cancelled=False, title='', library='radarr', retry_id=None):
        action = self.job['action']
        prefix = 'Automatik · SeedVault · ' if self.job.get('scheduled') else 'SeedVault · '
        record_history(self.store, dict(kind='seedvault', title=prefix + {
            'scan': 'Abgleich', 'preview': 'Vorschau', 'apply': 'Übernahme', 'retry': 'Übernahme fortsetzen'
        }[action], library=library, instance_id=self.transfer.targets[library], movie_title=title, summary=summary,
            status='cancelled' if cancelled else 'error' if error else 'success',
            details=dict(stage='recovery' if action == 'retry' else action,
                         error=summary if error else '', retry_id=retry_id)), self.transfer.config)

    def _preview(self, settings, qbit, items):
        snapshot = self._snapshot(settings)
        if self.transfer.targets != self.targets:
            selected = {row['id'] for row in items}
            hashes = {row['hash'] for row in snapshot['items'] if row['id'] in selected}
            selection = {'sources': settings} if tags.scope(settings) else {}
            fresh = inventory.scan(self.transfer.config, self.store, settings['categories'],
                                   self._progress, self.scans.cancel, torrent_hashes=hashes, **selection)
            _validate_sources(snapshot, fresh, items)
            snapshot = fresh
        matches = self._get('metadata', {})
        for item in snapshot['items']:
            if self.targets.get(item['library']) != self.transfer.targets.get(item['library']):
                continue
            chosen = matches.get(item['key'], {}).get('chosen')
            if item['status'] == 'unlisted' and arr.identifier(chosen):
                item['chosen_id'] = chosen
        groups = list(transfer.group(snapshot, items))
        entries, prepared = [], []
        for n, (rows, issue) in enumerate(groups, 1):
            _check_cancel(self.scans.cancel)
            self._progress(dict(current=n, total=len(groups), detail=rows[0][0]['title']))
            entry, private = transfer.preview(self.transfer, settings, qbit, rows, issue, self.scans.cancel)
            entries.append(entry)
            if private:
                prepared.append(private)
        _check_cancel(self.scans.cancel)
        with self.scans.lock:
            public = dict(token=uuid4().hex, entries=entries)
            if self.multi:
                public['targets'] = self.transfer.targets
            self.plan = dict(public=public, prepared=prepared, targets=self.transfer.targets,
                             expires=time.monotonic() + 900)

    def _result(self, title, status, message, retry_id=None, names=None):
        with self.scans.lock:
            self.job['results'].append(dict(title=title['title'], status=status, message=message,
                                            retry_id=retry_id, names=names or []))
        self._history(message, title=title['title'], library=title['library'],
                      error=status != 'completed', retry_id=retry_id)

    def _remember(self, key, proof=None):
        with self.scans.lock:
            updated = dict(self.pending)
            if proof is not None:
                updated[key] = deepcopy(proof)
            else:
                updated.pop(key, None)
            with self.store.lock, self.store.db:
                self.store._put(self.pending_key, updated)
            self.pending = updated

    def _finish(self, settings, qbit, key, proof, wait, allow_move=False, restore_link=False):
        proof = deepcopy(proof)
        proof.pop('restore_link', None)
        try:
            transfer.finish(self.transfer, settings, qbit, proof, wait=wait, allow_move=allow_move,
                            restore_link=restore_link,
                            checkpoint=lambda current: self._remember(key, current))
        except Exception as exc:
            if isinstance(exc, MissingMovieLink):
                proof['restore_link'] = True
            phase = 'Dateibenennung offen.' if proof.get('naming') else 'Hardlinks erstellt. Kategoriewechsel offen.'
            if proof.get('tags_pending'):
                phase = 'Hardlinks bestätigt. Tag-Änderung offen.'
            elif proof.get('keep_category') and not proof.get('naming'):
                phase = 'Bestätigung der Übernahme offen.'
            detail = phase + ' ' + transfer.message(exc)
            self._remember(key, dict(proof, message=detail))
            self._result(proof['title'], 'pending', detail, key, proof.get('names'))
            return
        self._remember(key)
        if not proof.get('complete', True):
            detail = 'Auswahl verlinkt. Der Torrent bleibt in der Quellkategorie.'
        else:
            detail = ('Hardlinks bestätigt. Kategorie beibehalten.' if proof.get('keep_category') else
                      'Hardlinks bestätigt. Neue Kategorie „' + proof['destination'] + '“.')
            if tags.changes(proof):
                detail += ' Tag-Änderungen bestätigt.'
        self._result(proof['title'], 'completed', detail, names=proof.get('names'))

    def _apply(self, settings, qbit, entries):
        created = {}
        for n, prepared in enumerate(entries, 1):
            title = prepared[1]['title']
            self._progress(dict(current=n, total=len(entries), detail=title['title']))
            try:
                proof = transfer.apply(self.transfer, settings, qbit, prepared, created, self.scans.cancel)
                if proof:
                    key = uuid4().hex
                    proof.update(targets=self.transfer.targets, binding=_binding(self.transfer.config, title['library']))
                    proof['message'] = 'Die Bestätigung der Bibliothek oder der Zielkategorie steht noch aus.'
                    self._remember(key, proof)
                    self._finish(settings, qbit, key, proof, True)
                else:
                    self._result(title, 'completed', 'Auswahl verlinkt. Der Torrent bleibt in der Quellkategorie.')
            except Exception as exc:
                self._result(title, 'failed', transfer.message(exc))
                if getattr(exc, 'blocked', False):
                    with self.scans.lock:
                        self.imports.repairs._recover()
                    raise ClientError('Die Sicherung einer Reparatur muss geprüft werden.') from None

    def _run(self, action, settings, data):
        phase, error = 'complete', None
        try:
            if action == 'scan':
                report = self._scan(settings)
                warnings = report['warnings']
                self._history(f'Abgleich mit {len(warnings)} Hinweisen. {warnings[0]}' if warnings
                              else 'Abgleich der ausgewählten Quellen abgeschlossen.')
            else:
                with closing(create_torrent_client(self.transfer.config)) as qbit:
                    qbit.login()
                    if action == 'preview':
                        self._preview(settings, qbit, data['items'])
                    elif action == 'apply':
                        self._apply(settings, qbit, data)
                    else:
                        key = data['retry_id']
                        self._finish(settings, qbit, key, self.pending[key], False,
                                     allow_move=data.get('allow_move', False), restore_link=data.get('restore_link', False))
                if action in ('apply', 'retry'):
                    with self.scans.lock:
                        self._retire_covers()
                        self._save('snapshot', None)
                    self._progress(dict(phase='scan', detail='Bestand wird aktualisiert.', current=0, total=0))
                    self._scan(settings)
        except _Cancelled:
            phase = 'cancelled'
            self._history('Vorgang abgebrochen.', cancelled=True)
        except Exception as exc:
            error, phase = transfer.message(exc), 'error'
            self._history(error, error=True)
        finally:
            with self.scans.lock:
                if action != 'preview':
                    self.revision = uuid4().hex
                self.job.update(phase=phase, error=error, running=False, detail='')
                self.scans.state.update(kind='scan', phase='idle', running=False, current=0, total=0,
                                        detail='', error=None, cancellable=True, cancel_requested=False)


def register_seedvault(app, scans, imports):
    vault = SeedVault(scans, imports)
    app.extensions['linkcheck_seedvault'] = vault

    @app.get('/api/seedvault/posters/<token>')
    def seedvault_poster(token):
        with scans.lock:
            covers = vault.covers
            source = covers.posters.get(token) if covers else None
            if not source:
                return '', 404
            library, arr_id, url, revision = source
            # Local MediaCover IDs can overlap even behind the same reverse proxy.
            if arr_id and vault.targets[library] != 'default':
                revision = f'{vault.targets[library]}:{revision}'
        try:
            data, mime = load_poster(covers.config, library, arr_id, url, revision=revision)
        except (ClientError, OSError):
            return '', 404
        with scans.lock:
            if not vault.covers or vault.covers.posters.get(token) != source:
                return '', 404
        response = Response(data, mimetype=mime, headers={'Cache-Control': 'private, max-age=3600'})
        response.vary.add('Authorization')
        response.set_etag(sha256(data).hexdigest())
        return response.make_conditional(request)

    @app.route('/api/seedvault/<action>', methods=['GET', 'POST'])
    def seedvault_api(action):
        try:
            if request.method == 'POST':
                data = request.get_json(silent=True)
                if action == 'settings':
                    return jsonify(vault.configure(data))
                if action in ('metadata', 'match') and data is not None:
                    return jsonify(vault.metadata(data, choose=action == 'match'))
                return jsonify(vault.start(action, data)), 202
            if action == 'metadata':
                return jsonify(vault.metadata())
            if action == 'settings':
                return jsonify(vault.settings())
            if action == 'options':
                return jsonify(vault.options(request.args))
            if action == 'results':
                return jsonify(vault.results(request.args.get('category'), tag=request.args.get('tag'),
                                             with_covers=request.args.get('covers') == '1'))
            if action == 'status':
                return jsonify(vault.status())
            return jsonify(error='Unbekannte SeedVault-Funktion.'), 404
        except ClientError as error:
            return jsonify(error=str(error)), 400

    return vault
