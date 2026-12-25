"""One reviewed Qui directory scan; durable receipt, read-only monitoring.

Only the initial worker sends a webhook. Restart, polling and retrying an HTTP
request must never repeat an external action whose outcome may be unknown.
"""

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
from pathlib import Path
import secrets
import threading
import time

from .clients import ClientError, RadarrClient
from .history import _text, record_history
from .qui import QuiClient
from .qui_batch import QuiBatchMixin
from .scanner import _has_movie_file, _path_key, _radarr_file


logger = logging.getLogger(__name__)
ACTIVE = {'submitting', 'accepted', 'queued', 'scanning', 'searching', 'injecting', 'unreachable', 'unknown'}
TERMINAL = {'completed', 'failed', 'canceled', 'skipped', 'detached'}
COUNTS = ('files_found', 'files_skipped', 'matches_found', 'torrents_added')


def now():
    return datetime.now(timezone.utc).isoformat()


def binding(config):
    values = [config.qui_url, config.qui_api_key, config.qui_instance_id]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


class QuiManager(QuiBatchMixin):
    PREVIEW_SECONDS = 300
    POLL_SECONDS = 5
    RESULT_BYTES = 48 * 1024

    def __init__(self, config, store, scans):
        self.config, self.store, self.scans = config, store, scans
        self._preview = None
        self._expires = 0
        self._job = store.qui_job()
        self._stop = threading.Event()
        self.thread = None
        self._init_batch()

    def _safe(self, value):
        return _text(value, 600, [getattr(self.config, k, '') for k in
                     ('qui_api_key', 'radarr_api_key', 'sonarr_api_key', 'qbit_password', 'app_password')])

    def _save(self):
        self._job['updated_at'] = now()
        self.store.set_qui_job(self._job)

    def _state(self):
        job = self._job
        self.scans.state = dict(running=job['status'] in ACTIVE or self._batch_reserves_slot(), kind='qui_scan',
            phase='qui_scan', current=0, total=0, cancellable=False, cancel_requested=False,
            detail=job.get('message', ''), error=job.get('error'),
            movie_id=job['movie_id'], movie_title=job['title'], bytes_done=0, bytes_total=0)

    def public(self):
        with self.scans.lock:
            job = None
            if self._job:
                job = {key: deepcopy(value) for key, value in self._job.items() if not key.startswith('_')}
                job['active'] = job['status'] in ACTIVE
            return dict(configured=self.config.public()['qui_configured'], job=job,
                        batch=self._public_batch(), blocked=bool(job and job['active']))

    def reconfigure(self, config):
        self.config = config
        self._preview = None
        self._batch_preview = None

    def load_instance(self):
        """Only called while idle, after the active Radarr store key has changed."""
        self._job = self.store.qui_job()
        self._init_batch()

    def resume(self):
        """Resume GET monitoring only. No webhook is replayed after a restart."""
        with self.scans.lock:
            self._resume_batch()
            if not self._job or self._job.get('status') not in ACTIVE:
                return
            if self._job.get('_binding') != binding(self.config) or not self._job.get('run_id'):
                self._job.update(status='unknown', message='Auftrag in Qui prüfen. Er wird nicht automatisch erneut gestartet.',
                                 error='Der vorherige Auftrag lässt sich nicht sicher weiterverfolgen.')
                self._save()
                self._batch_job_updated()
                self._state()
                return
            self._state()
            self._launch(self._monitor)

    def _launch(self, worker, *args):
        self._stop.clear()
        self.thread = threading.Thread(target=worker, args=args, daemon=True, name='linkcheck-qui')
        self.thread.start()

    def _movie(self, movie_id, context=None):
        old = (context['old'].get(movie_id, []) if context is not None else
               [row for row in (self.store.snapshot() or {}).get('movies', []) if row.get('id') == movie_id])
        if len(old) != 1 or not old[0].get('path'):
            raise ClientError('Film fehlt in der Auswertung. Zuerst normal scannen.')
        if context is None:
            radarr = RadarrClient(self.config)
            try:
                library = radarr.movies()
            finally:
                radarr.close()
            matches = [row for row in library if row.get('id') == movie_id]
        else:
            matches = context['live'].get(movie_id, [])
        if len(matches) != 1:
            raise ClientError('Der Film ist in Radarr nicht eindeutig vorhanden.')
        movie = matches[0]
        movie_file, path = _radarr_file(movie)
        if not path or not _has_movie_file(movie, movie_file) or _path_key(path) != _path_key(old[0]['path']):
            raise ClientError('Die Filmdatei hat sich geändert oder fehlt. Zuerst normal scannen.')
        if not isinstance(movie.get('path'), str) or not movie['path']:
            raise ClientError('Radarr meldet keinen eindeutigen Filmordner.')
        try:
            root = Path(self.config.movie_root).absolute()
            folder, video = Path(movie['path']).absolute(), Path(path).absolute()
            if (folder == root or not folder.is_relative_to(root) or not video.is_relative_to(folder)
                    or folder.resolve(strict=True) != folder or video.resolve(strict=True) != video
                    or not folder.is_dir() or not video.is_file() or video.stat().st_size <= 0):
                raise ValueError()
            if context is not None:
                if context['owners'].get(_path_key(str(folder)), set()) - {movie_id}:
                    raise ValueError()
            else:
                for other in library:
                    if other.get('id') == movie_id:
                        continue
                    _, other_file = _radarr_file(other)
                    if other_file and Path(other_file).absolute().is_relative_to(folder):
                        raise ValueError()
        except (OSError, ValueError, RuntimeError):
            raise ClientError('Der einzelne Filmordner ist nicht sicher erreichbar oder enthält weitere Radarr-Filme.') from None
        return dict(movie_id=movie_id, title=self._safe(movie.get('title') or old[0].get('title') or f'Film {movie_id}'),
                    path=str(folder))

    def _check(self, movie_id):
        movie = self._movie(movie_id)
        client = QuiClient(self.config)
        try:
            proof = client.preflight(movie['path'])
        finally:
            client.close()
        return dict(movie, **proof)

    def preview(self, movie_id):
        proof = self._check(movie_id)
        result = dict(movie_id=movie_id, title=proof['title'], path=proof['path'],
            directory=dict(id=proof['directory_id'], path=proof['directory_path']),
            instance=proof.get('instance', dict(id=proof['instance_id'], name=f"Instanz {proof['instance_id']}")),
            settings=proof['settings'], ready=True,
            warnings=['Qui übernimmt passende Treffer automatisch nach seinen Einstellungen.',
                      'Bereits seedende Dateien kann Qui überspringen. Ein Qui-Treffer ist kein SHA-Nachweis des Checkers.',
                      'Das Schließen des Checkers beendet den Auftrag in Qui nicht.'])
        with self.scans.lock:
            token = secrets.token_urlsafe(24)
            self._preview = dict(id=token, proof=deepcopy(proof), binding=binding(self.config))
            self._expires = time.monotonic() + self.PREVIEW_SECONDS
        return dict(result, preview_id=token)

    def start(self, movie_id, preview_id):
        with self.scans.lock:
            # Retried browser POST: return the receipt, never trigger twice.
            if self._job and self._job.get('_preview_id') == preview_id and self._job.get('movie_id') == movie_id:
                return self.public()
            if self.thread is not None and self.thread.is_alive():
                raise ClientError('Die vorherige Qui-Überwachung wird noch beendet. Bitte kurz warten.')
            if self.scans.state['running']:
                raise ClientError('Es läuft bereits ein Vorgang. Bitte dessen Abschluss abwarten.')
            self._ensure_batch_history()
            preview = self._preview
            if (not preview or time.monotonic() >= self._expires or preview['proof']['movie_id'] != movie_id
                    or not hmac.compare_digest(preview['id'].encode(), preview_id.encode())
                    or preview['binding'] != binding(self.config)):
                raise ClientError('Die Qui-Vorschau ist abgelaufen. Bitte erneut prüfen.')
            proof = deepcopy(preview['proof'])
            previous_job = self._job
            self._job = dict(id=secrets.token_urlsafe(24), movie_id=movie_id, title=proof['title'], path=proof['path'],
                status='submitting', phase='submitting', message='Film und Qui-Einstellungen werden erneut geprüft.',
                run_id=None, directory_id=proof['directory_id'], instance_id=proof['instance_id'],
                started_at=now(), updated_at=now(), finished_at=None, progress={}, result=None, error=None,
                _binding=binding(self.config), _preview_id=preview_id, _submitted=False, _history_recorded=False)
            try:
                self._save()  # A durable receipt is mandatory BEFORE the first write to Qui.
            except Exception:
                self._job = previous_job
                raise
            self._state()
            self._preview = None
            self._launch(self._submit, proof)
            return self.public()

    def _update(self, **values):
        with self.scans.lock:
            if self._stop.is_set():
                return False
            self._job.update(values)
            self._job['phase'] = self._job['status']
            self._save()
            self._batch_job_updated()
            self._state()
            return True

    def _finish(self, status, message, result=None, error=None):
        with self.scans.lock:
            if not self._update(status=status, message=message, result=result, error=error, finished_at=now()):
                return
            self._history(status, message)
            self._batch_job_finished()
            self._state()

    def _history(self, status, message):
        if self._job.get('_history_recorded'):
            return
        details = dict(stage='scan', scope='movie', **self._job.get('progress', {}))
        for key in ('run_id', 'directory_id', 'instance_id'):
            details[key] = self._job.get(key)
        # Keep each run's normalized results with its own history event. The
        # global receipt can then move on to another movie without losing them.
        details['qui_result'] = dict(self._job.get('result') or
            dict(injections=[], details_available=False, details_truncated=False), status=status)
        saved = record_history(self.store, dict(kind='qui', status='success' if status in ('completed', 'skipped') else
            'cancelled' if status == 'canceled' else 'error', movie_id=self._job['movie_id'],
            movie_title=self._job['title'], title='Qui Cross-Seed', summary=message, details=details), self.config)
        if saved is None:
            self._batch_history_failed()
            return False
        self._job['_history_recorded'] = True
        self._save()
        return True

    def _submit(self, proof):
        client = None
        try:
            if self._check(proof['movie_id']) != proof:
                raise ClientError('Film oder Qui-Einstellungen haben sich geändert. Bitte die Vorschau erneut öffnen.')
            client = QuiClient(self.config)
            with self.scans.lock:
                if not self._batch_before_submit():
                    return
                if not self._update(_submitted=True, message='Qui-Auftrag wird gesendet.'):
                    return
            reply = client.trigger(proof['path'], expected=proof)
            if reply.get('skipped'):
                self._finish('skipped', 'Qui hat den Auftrag nach seinen Filtern übersprungen.')
                return
            if (not reply.get('accepted') or reply.get('scope_changed')
                    or reply.get('directory_id') != proof['directory_id']
                    or _path_key(reply.get('scan_root') or '') != _path_key(proof['path'])):
                self._update(status='unknown', error='Qui meldet einen abweichenden Prüfumfang.',
                             message='Auftrag in Qui prüfen; keine automatische Wiederholung.')
                return
            self._update(run_id=reply['run_id'], status='accepted', message='Qui hat den Auftrag angenommen.')
        except Exception as error:
            uncertain = getattr(error, 'uncertain', False) or (self._job.get('_submitted') and not isinstance(error, ClientError))
            message = self._safe(str(error)) if isinstance(error, ClientError) else 'Qui-Auftrag konnte nicht sicher gestartet werden.'
            if uncertain:
                self._update(status='unknown', error=message,
                             message='Der Auftrag könnte in Qui laufen. Dort prüfen; er wird nicht erneut gesendet.')
            else:
                self._finish('failed', message, error=message)
            return
        finally:
            if client:
                client.close()
        self._monitor()

    def _monitor(self):
        client = QuiClient(self.config)
        try:
            while not self._stop.is_set():
                job = deepcopy(self._job)
                try:
                    live = client.status(job['directory_id'])['runs']
                    found = [row for row in live if row['id'] == job['run_id']]
                    if not found:
                        found = [row for row in client.runs(job['directory_id']) if row['id'] == job['run_id']]
                    if len(found) != 1:
                        self._update(status='unknown', error='Der angenommene Qui-Lauf ist nicht mehr eindeutig abrufbar.',
                                     message='Ergebnis in Qui prüfen; es wird kein fehlender Treffer angenommen.')
                        return
                    run = found[0]
                    if (run['directory_id'] != job['directory_id'] or run.get('triggered_by') != 'webhook'
                            or _path_key(run.get('scan_root') or '') != _path_key(job['path'])):
                        self._update(status='unknown', error='Qui hat den Lauf mit einem anderen Prüfumfang zusammengeführt.',
                                     message='Gesamtergebnisse können diesem Film nicht eindeutig zugeordnet werden. In Qui prüfen.')
                        return
                    progress = {key: run[key] for key in COUNTS if type(run.get(key)) is int and run[key] >= 0}
                    status = 'completed' if run['status'] == 'success' else run['status']
                    if status not in ACTIVE | TERMINAL:
                        raise ClientError('Qui meldet einen unbekannten Auftragsstatus.')
                    if status in TERMINAL:
                        # Keep the shared operation slot until optional details and
                        # history are complete; an older worker must not replace a
                        # new scan's state while finishing its last GET request.
                        if not self._update(progress=progress, error=None,
                                            message='Qui hat den Lauf beendet. Ergebnisdetails werden geladen.'):
                            return
                        result = dict(injections=[], details_available=True, details_truncated=False)
                        try:
                            rows = client.run_results(job['directory_id'], job['run_id'])
                            used = 0
                            result['details_truncated'] = len(rows) >= 100
                            for row in rows:
                                size = len(json.dumps(row, ensure_ascii=False, allow_nan=False).encode('utf-8')) + 2
                                if used + size > self.RESULT_BYTES:
                                    result['details_truncated'] = True
                                    break
                                result['injections'].append(row)
                                used += size
                        except ClientError:
                            result['details_available'] = False
                        added = progress.get('torrents_added')
                        completed = (f'Qui abgeschlossen: {added} Torrent(s) übernommen.' if added is not None
                                     else 'Qui abgeschlossen. Die Anzahl übernommener Torrents wurde nicht gemeldet.')
                        message = (completed + ' Bibliotheks-Scan aktualisiert die Hardlink-Anzeige.'
                                   if status == 'completed' else 'Qui hat den Auftrag abgebrochen.' if status == 'canceled'
                                   else 'Der Qui-Auftrag ist fehlgeschlagen. Details in Qui prüfen.')
                        self._finish(status, message, result=result)
                        return
                    if not self._update(status=status, progress=progress, error=None,
                        message={'queued': 'Auftrag wartet in Qui.', 'scanning': 'Qui liest den Filmordner.',
                                 'searching': 'Qui sucht passende Torrents.', 'injecting': 'Qui übernimmt passende Torrents.'}
                        .get(status, 'Qui-Auftrag wird verfolgt.')):
                        return
                except Exception as error:
                    logger.warning('Qui monitoring unavailable (%s)', type(error).__name__)
                    self._update(status='unreachable', error='Qui ist momentan nicht sicher erreichbar.',
                                 message='Überwachung wird erneut versucht. Der Auftrag in Qui kann weiterlaufen.')
                if self._stop.wait(self.POLL_SECONDS):
                    return
        finally:
            client.close()

    def dismiss(self, job_id):
        with self.scans.lock:
            if not self._job or not hmac.compare_digest(self._job['id'].encode(), job_id.encode()):
                raise ClientError('Qui-Auftrag nicht gefunden.')
            if self._job.get('status') in TERMINAL:
                return self.public()
            self._stop.set()
            self._job.update(status='detached', phase='detached', finished_at=now(), error=None,
                message='Überwachung beendet. Der Auftrag wurde in Qui nicht gestoppt; dort prüfen.')
            self._save()
            self._state()
            self._history('detached', self._job['message'])
            self._batch_job_finished()
            return self.public()
