"""SeedVault endpoints and background jobs sharing the checker's write exclusion."""

from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
import threading
import time
from uuid import uuid4

from flask import Response, jsonify, request

from . import seedvault_arr as arr, seedvault_scan as inventory, seedvault_transfer as transfer
from .clients import ClientError, create_torrent_client
from .history import record_history
from .scanner import _Cancelled, _check_cancel
from .seedvault_artwork import load_poster
from .seedvault_covers import VaultCovers


def _text(value, maximum=255, *, empty=False):
    return (isinstance(value, str) and (empty or bool(value.strip())) and len(value) <= maximum
            and not re.search(r'[\x00-\x1f\x7f\ud800-\udfff]', value))


def _settings(data):
    keys = {'enabled', 'categories', 'radarr_category', 'sonarr_category', 'presets'}
    if not isinstance(data, dict) or set(data) != keys or type(data['enabled']) is not bool:
        raise ClientError('Ungültige SeedVault-Einstellungen.')
    categories, presets = data['categories'], data['presets']
    if (not isinstance(categories, list) or not all(_text(c) for c in categories)
            or len(set(categories)) != len(categories) or not isinstance(presets, list) or len(presets) > 100):
        raise ClientError('Kategorien oder Vorlagen prüfen.')
    for library in ('radarr', 'sonarr'):
        target = data[library + '_category']
        if not _text(target, empty=True) or target in categories:
            raise ClientError('Zielkategorien müssen außerhalb der SeedVault-Auswahl liegen.')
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


def _options(config):
    result = dict(categories=[], warnings=[])
    try:
        with closing(create_torrent_client(config)) as qbit:
            qbit.login()
            result['categories'] = qbit.categories()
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
        return set(data) == {'token'} and _text(data['token'], 32)
    if action == 'retry':
        return (set(data) <= {'retry_id', 'allow_move'} and _text(data.get('retry_id'), 32)
                and type(data.get('allow_move', False)) is bool)
    if action != 'preview' or set(data) != {'items'}:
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
        config = self.scans.config
        connection = self.imports._preference_connection(config)
        scope = [connection, config.radarr_url, config.sonarr_url, config.data_root,
                 config.torrent_root, config.movie_root, config.series_root]
        self.settings_key = 'seedvault:settings:' + connection
        self.prefix = 'seedvault:' + sha256(json.dumps(scope).encode()).hexdigest() + ':'
        self.revision = uuid4().hex
        self.plan = None
        self.job = dict(action='', running=False, phase='idle', current=0, total=0, detail='', error=None, results=[])
        self.pending = self._get('pending', {})

    def _get(self, key, default=None):
        with self.store.lock:
            return self.store._get(self.prefix + key, default)

    def _save(self, key, value):
        with self.store.lock, self.store.db:
            self.store._put(self.prefix + key, value)

    def settings(self):
        with self.store.lock:
            return self.store._get(self.settings_key, dict(enabled=False, categories=[], presets=[],
                                                          radarr_category='', sonarr_category=''))

    def configure(self, data):
        data = _settings(data)
        with self.scans.lock:
            if self.scans.state['running']:
                raise ClientError('Bitte zuerst den laufenden Vorgang abschließen.')
            with self.store.lock, self.store.db:
                if set(data['categories']) != set(self.settings()['categories']):
                    self.store._put(self.prefix + 'snapshot', None)
                self.store._put(self.settings_key, data)
            self.reset()
            return data

    def _snapshot(self, settings):
        snapshot = self._get('snapshot') if settings['enabled'] else None
        if not snapshot or sorted(settings['categories']) != snapshot.get('categories'):
            return dict(scanned_at=None, items=[], discs=[], warnings=[])
        inventory.restore_disc_names(snapshot)
        return snapshot

    def results(self, category, *, with_covers=False):
        covers = None
        with self.scans.lock:
            settings = self.settings()
            if category and category not in settings['categories']:
                raise ClientError('Diese Kategorie wurde nicht ausgewählt.')
            snapshot = self._snapshot(settings)
            if with_covers and snapshot['scanned_at']:
                # Bind only already-known covers to this inventory. A GET never queries a catalog.
                if self.covers is None or self.covers.expired():
                    self.covers = VaultCovers(self, snapshot)
                covers = self.covers.status()
        result = inventory.summarize(snapshot, category)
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
                    pending.append(dict(retry_id=key, title=proof['title']['title'], message=message,
                                        naming_pending=bool(proof.get('naming')), destination=proof['destination'],
                                        confirm_move=bool(proof.get('complete', True) and not proof.get('category_path')
                                                          and proof.get('auto_tmm') is not False)))
            return dict(self.job, enabled=enabled, revision=self.revision, pending=pending,
                        plan=self.plan['public'] if self.plan and not self.job['running'] else None,
                        results=list(self.job['results']))

    def start(self, action, data):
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
            if not settings['enabled'] or not settings['categories']:
                raise ClientError('SeedVault in Settings aktivieren und Quellkategorien auswählen.')
            if action != 'scan':
                if not self.scans.config.repair_enabled:
                    raise ClientError('Für Übernahmen REPAIR_ENABLED und Schreibzugriff auf die Daten aktivieren.')
                self.imports._check_enabled()
            if action == 'apply':
                if (not self.plan or self.plan['expires'] <= time.monotonic()
                        or data['token'] != self.plan['public']['token'] or not self.plan['prepared']):
                    raise ClientError('Die Vorschau ist ungültig oder abgelaufen. Bitte erneut prüfen.')
                data = self.plan['prepared']
            elif action == 'retry' and data['retry_id'] not in self.pending:
                raise ClientError('Diese Übernahme ist nicht mehr offen.')
            self.plan = None
            self.scans.cancel.clear()
            self.job = dict(running=True, action=action, phase=action, current=0, total=0,
                            detail='', results=[], error=None)
            self.scans.state = dict(running=True, kind='seedvault', phase='seedvault', current=0, total=0,
                                    detail='SeedVault', movie_id=None, movie_title=None, error=None,
                                    cancellable=action in ('scan', 'preview'), cancel_requested=False)
            self.scans.thread = threading.Thread(target=self._run, args=(action, settings, data),
                                                name='seedvault-' + action, daemon=True)
            self.scans.thread.start()
            return self.status()

    def _progress(self, data):
        with self.scans.lock:
            self.job.update(data)
            self.scans.progress({k: v for k, v in data.items() if k != 'phase'})

    def _scan(self, settings):
        snapshot = inventory.scan(self.scans.config, self.store, settings['categories'], self._progress, self.scans.cancel)
        snapshot.update(scanned_at=datetime.now(timezone.utc).isoformat(), categories=sorted(settings['categories']))
        with self.scans.lock:
            self._save('snapshot', snapshot)
            if self.covers and not self.covers.reuse(snapshot):
                self._retire_covers()
        return snapshot

    def _history(self, summary, *, error=False, cancelled=False, title='', library='radarr', retry_id=None):
        action = self.job['action']
        record_history(self.store, dict(kind='seedvault', title='SeedVault · ' + {
            'scan': 'Abgleich', 'preview': 'Vorschau', 'apply': 'Übernahme', 'retry': 'Übernahme fortsetzen'
        }[action], library=library, movie_title=title, summary=summary,
            status='cancelled' if cancelled else 'error' if error else 'success',
            details=dict(stage='recovery' if action == 'retry' else action,
                         error=summary if error else '', retry_id=retry_id)), self.scans.config)

    def _preview(self, settings, qbit, items):
        snapshot = self._snapshot(settings)
        matches = self._get('metadata', {})
        for item in snapshot['items']:
            chosen = matches.get(item['key'], {}).get('chosen')
            if item['status'] == 'unlisted' and arr.identifier(chosen):
                item['chosen_id'] = chosen
        groups = list(transfer.group(snapshot, items))
        entries, prepared = [], []
        for n, (rows, issue) in enumerate(groups, 1):
            _check_cancel(self.scans.cancel)
            self._progress(dict(current=n, total=len(groups), detail=rows[0][0]['title']))
            entry, private = transfer.preview(self.imports, settings, qbit, rows, issue, self.scans.cancel)
            entries.append(entry)
            if private:
                prepared.append(private)
        _check_cancel(self.scans.cancel)
        with self.scans.lock:
            self.plan = dict(public=dict(token=uuid4().hex, entries=entries), prepared=prepared,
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
            self._save('pending', updated)
            self.pending = updated

    def _finish(self, settings, qbit, key, proof, wait, allow_move=False):
        proof = deepcopy(proof)
        try:
            transfer.finish(self.imports, settings, qbit, proof, wait=wait, allow_move=allow_move,
                            checkpoint=lambda current: self._remember(key, current))
        except Exception as exc:
            phase = 'Dateibenennung offen.' if proof.get('naming') else 'Kategoriewechsel offen.'
            detail = 'Hardlinks erstellt. ' + phase + ' ' + transfer.message(exc)
            self._remember(key, dict(proof, message=detail))
            self._result(proof['title'], 'pending', detail, key, proof.get('names'))
            return
        self._remember(key)
        detail = ('Hardlinks bestätigt. Neue Kategorie „' + proof['destination'] + '“.'
                  if proof.get('complete', True) else 'Auswahl verlinkt. Der Torrent bleibt in der Quellkategorie.')
        self._result(proof['title'], 'completed', detail, names=proof.get('names'))

    def _apply(self, settings, qbit, entries):
        created = {}
        for n, prepared in enumerate(entries, 1):
            title = prepared[1]['title']
            self._progress(dict(current=n, total=len(entries), detail=title['title']))
            try:
                proof = transfer.apply(self.imports, settings, qbit, prepared, created, self.scans.cancel)
                if proof:
                    key = uuid4().hex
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
                              else 'Abgleich der ausgewählten Kategorien abgeschlossen.')
            else:
                with closing(create_torrent_client(self.scans.config)) as qbit:
                    qbit.login()
                    if action == 'preview':
                        self._preview(settings, qbit, data['items'])
                    elif action == 'apply':
                        self._apply(settings, qbit, data)
                    else:
                        key = data['retry_id']
                        self._finish(settings, qbit, key, self.pending[key], False, data.get('allow_move', False))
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
                return jsonify(_options(scans.config))
            if action == 'results':
                return jsonify(vault.results(request.args.get('category'), with_covers=request.args.get('covers') == '1'))
            if action == 'status':
                return jsonify(vault.status())
            return jsonify(error='Unbekannte SeedVault-Funktion.'), 404
        except ClientError as error:
            return jsonify(error=str(error)), 400

    return vault
