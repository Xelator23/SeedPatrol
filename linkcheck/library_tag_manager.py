"""Preview and apply existing-torrent tag changes on the active library only."""

from contextlib import closing
import hashlib
import json
import logging
import threading
import time
from uuid import uuid4

from flask import jsonify, request

from . import instances, library_tag_links, library_tags
from .clients import ClientError, create_torrent_client, valid_tag_name
from .history import record_history


logger = logging.getLogger(__name__)
_EXPIRED = 'Die Tag-Vorschau ist nicht mehr aktuell. Bitte erneut abgleichen.'


def _snapshot_id(snapshot):
    # A partial scan or repair may replace rows without changing the last full scan time.
    return hashlib.sha256(json.dumps(snapshot, ensure_ascii=False).encode()).digest()


class LibraryTagManager:
    def __init__(self, scans, imports, vault):
        self.scans, self.imports, self.vault = scans, imports, vault
        scans.tag_blocked = self.blocked
        self.reset()

    def blocked(self):
        return ({row['infohash'] for row in self.imports._pending_imports}
                | {row['infohash'] for row in self.vault.pending.values()})

    def reset(self):
        self.plan = self.job = self.result = None

    def start(self, action, data):
        scans = self.scans
        with scans.lock:
            if scans.state['running']:
                raise ClientError('Es läuft bereits ein Vorgang.')
            if not isinstance(data, dict):
                raise ClientError('Ungültige Tag-Anfrage.')
            if action == 'preview':
                if set(data) != {'library'} or data['library'] not in ('radarr', 'sonarr'):
                    raise ClientError('Radarr oder Sonarr auswählen.')
                library = data['library']
                plan = None
                if not any(library_tags.rules(scans, library).values()):
                    raise ClientError('Zuerst in Settings qBittorrent-Tags für diese Instanz auswählen.')
            else:
                plan = self.plan
                if (not plan or set(data) != {'token'} or plan['token'] != data['token']
                        or plan['expires'] <= time.monotonic() or not plan['entries']):
                    raise ClientError(_EXPIRED)
                if not scans.config.repair_enabled:
                    raise PermissionError('Bitte zuerst die Schreibfunktionen in Settings aktivieren.')
                self.imports._check_enabled()
                library = plan['library']
            self.reset()
            self.job = uuid4().hex
            scans.state = dict(running=True, library=library, kind='tags', phase='tags', current=0, total=0,
                               detail='Verlinkungen werden geprüft', movie_id=None, movie_title=None,
                               error=None, cancellable=False, cancel_requested=False)
            scans.thread = threading.Thread(target=self._run, args=(library, plan), daemon=True,
                                            name='library-tags-' + action)
            scans.thread.start()
            return self.job

    def status(self, job):
        with self.scans.lock:
            if not job or job != self.job:
                raise ClientError(_EXPIRED)
            if self.result is None:
                return dict(running=True, **{k: self.scans.state[k] for k in ('current', 'total', 'detail')})
            if 'error' in self.result:
                raise ClientError(self.result['error'])
            return dict(running=False, **self.result)

    def _process(self, library, plan):
        scans = self.scans
        instance = library_tags.active(scans, library)
        rule = instances.tag_rules(instance)
        snapshot = scans.store.snapshot(library)
        if not snapshot:
            raise ClientError('Bitte zuerst die gewählte Bibliothek scannen.')
        binding = (instance['id'], rule, _snapshot_id(snapshot))
        if plan and binding != plan['binding']:
            raise ClientError(_EXPIRED)
        blocked = self.blocked()
        with closing(create_torrent_client(scans.config)) as qbit:
            qbit.login()
            if plan:
                return library_tags.execute(scans, library, qbit, plan['entries'], blocked, scans.progress)
            rows, skipped = library_tag_links.collect(scans.config, qbit, library, snapshot, progress=scans.progress)
            entries, unchanged, pending = library_tags.prepare(qbit, rule, rows, blocked)
        token = uuid4().hex
        with scans.lock:
            self.plan = dict(library=library, token=token, binding=binding, entries=entries,
                             expires=time.monotonic() + 900)
        public = [dict(hash=row['hash'], name=row['name'], add_tags=row['tag_plan']['add'],
                       remove_tags=row['tag_plan']['remove']) for row in entries]
        return dict(token=token, library=library, instance=instance['name'], entries=public,
                    skipped=skipped + pending, unchanged=unchanged)

    def _run(self, library, plan):
        scans = self.scans
        try:
            result = self._process(library, plan)
        except ClientError as error:
            result = dict(error=str(error))
        except Exception as error:
            logger.warning('Tag operation failed (%s)', type(error).__name__)
            result = dict(error='Tag-Abgleich nicht bestätigt. Bitte erneut prüfen.')
        error = result.get('error')
        message = error or ('Tag-Vorschau erstellt.' if not plan else
                            f"qBittorrent-Tags · {result['applied']} geändert, {result['skipped']} nicht bestätigt.")
        if plan:
            record_history(scans.store, dict(kind='tags', library=library, summary=message,
                           status='error' if error or result.get('errors') else 'success',
                           details=dict(stage='apply', scope='library')), scans.config)
        with scans.lock:
            self.result = result
            scans.state.update(running=False, phase='error' if error else 'complete', detail=message, error=error)


def register_library_tags(app, scans, imports, vault):
    manager = LibraryTagManager(scans, imports, vault)
    app.extensions['linkcheck_library_tags'] = manager

    @app.get('/api/library-tags/options')
    def library_tag_options():
        try:
            config = scans.config
            with closing(create_torrent_client(config)) as qbit:
                qbit.login()
                names = [name for name in qbit.tags() if valid_tag_name(name)]
            if config is not scans.config:
                raise ClientError('Die Torrent-Verbindung hat sich geändert. Bitte neu laden.')
            return jsonify(tags=names)
        except ClientError as error:
            return jsonify(error=str(error)), 409

    @app.get('/api/library-tags/status')
    def library_tag_status():
        try:
            return jsonify(manager.status(request.args.get('job')))
        except ClientError as error:
            return jsonify(error=str(error)), 409

    @app.post('/api/library-tags/preview', defaults={'action': 'preview'})
    @app.post('/api/library-tags/apply', defaults={'action': 'apply'})
    def library_tag_start(action):
        try:
            return jsonify(job=manager.start(action, request.get_json(silent=True))), 202
        except PermissionError as error:
            return jsonify(error=str(error)), 403
        except ClientError as error:
            return jsonify(error=str(error)), 409

    return manager
