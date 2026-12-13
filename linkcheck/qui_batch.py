"""Durable, serial film-folder queue; restart never starts another webhook."""

from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import time

from .clients import ClientError
from .qui import QuiClient
from .scanner import _path_key, _radarr_file


JOB_ACTIVE = {'submitting', 'accepted', 'queued', 'scanning', 'searching', 'injecting', 'unreachable', 'unknown'}
JOB_DONE = {'completed', 'failed', 'canceled', 'skipped', 'detached'}
MAX_ENTRIES = 20000


def validate_batch_movie_ids(movie_ids):
    """Require an explicit, bounded selection before opening any remote client."""
    if (not isinstance(movie_ids, list) or not 1 <= len(movie_ids) <= MAX_ENTRIES
            or any(type(identity) is not int or not 1 <= identity <= 999999999999 for identity in movie_ids)
            or len(set(movie_ids)) != len(movie_ids)):
        raise ClientError('Eine nichtleere, eindeutige Filmauswahl mit höchstens 20000 gültigen Filmkennungen ist erforderlich.')
    return list(movie_ids)


def _scope(batch):
    # Queues created before explicit selection covered the saved library.
    return 'selection' if batch.get('scope') == 'selection' else 'library'


def _now():
    return datetime.now(timezone.utc).isoformat()


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def _binding(config):
    return _digest([config.qui_url, config.qui_api_key, config.qui_instance_id, config.movie_root])


class _CachedReads:
    """One read-only preview uses one configuration read and one status per dir."""
    def __init__(self, client, config):
        self.client, self.config, self.cache = client, config, {}

    def _read(self, name, *args):
        key = (name, args)
        if key not in self.cache:
            self.cache[key] = getattr(self.client, name)(*args)
        return deepcopy(self.cache[key])

    def _instances(self):
        return self._read('_instances')

    def settings(self):
        return self._read('settings')

    def directories(self):
        return self._read('directories')

    def status(self, directory_id):
        return self._read('status', directory_id)

    def _text(self, value, maximum=240):
        return self.client._text(value, maximum)

    def preflight(self, path):
        return QuiClient.preflight(self, path)


class QuiBatchMixin:
    def _init_batch(self):
        self._batch = self.store.qui_batch() if hasattr(self.store, 'qui_batch') else None
        self._batch_preview = None
        self._batch_expires = 0
        self._batch_worker_active = False

    def _save_batch(self):
        self._batch['updated_at'] = _now()
        self.store.set_qui_batch(self._batch)

    def _batch_reserves_slot(self):
        return bool(self._batch_worker_active or self._batch and self._batch['status'] in ('running', 'stopping'))

    def _current_batch_entry(self):
        if (not self._batch or not self._job or self._job.get('_batch_id') != self._batch['id']):
            return None
        index = self._job.get('_batch_index')
        if type(index) is not int or not 0 <= index < len(self._batch['entries']):
            return None
        return self._batch['entries'][index]

    def _public_batch(self):
        batch = self._batch
        if not batch:
            return None
        entries = batch['entries']
        excluded = sum(row['status'] == 'excluded' for row in entries)
        processed = sum(row['status'] in JOB_DONE for row in entries)
        current = next((row for row in entries if row['status'] == 'active'), None)
        pending = sum(row['status'] == 'pending' for row in entries)
        history_pending = self._batch_history_pending()
        return dict(id=batch['id'], scope=_scope(batch), status=batch['status'], total=len(entries), eligible=len(entries) - excluded,
            excluded=excluded, processed=processed, pending=pending,
            current=dict(movie_id=current['movie_id'], title=current['title']) if current else None,
            stop_requested=batch.get('stop_requested', False),
            history_pending=history_pending,
            requires_confirmation=(pending > 0 or history_pending) and not batch.get('_auto_continue', False),
            message=batch.get('message', ''), started_at=batch.get('started_at'),
            updated_at=batch.get('updated_at'), finished_at=batch.get('finished_at'))

    def _preview_context(self, snapshot, library):
        old, live, owners = defaultdict(list), defaultdict(list), defaultdict(set)
        for row in snapshot['movies']:
            identity = row.get('id')
            if type(identity) is int and identity > 0:
                old[identity].append(row)
        for row in library:
            identity = row.get('id')
            if type(identity) is not int or identity <= 0:
                continue
            live[identity].append(row)
            _, file = _radarr_file(row)
            if isinstance(file, str) and file:
                for parent in Path(file).absolute().parents:
                    owners[_path_key(str(parent))].add(identity)
        return dict(old=old, live=live, owners=owners)

    def preview_batch(self, batch_id=None, *, movie_ids=None):
        from .qui_manager import QuiClient as CurrentQuiClient, RadarrClient
        if batch_id is None:
            movie_ids = validate_batch_movie_ids(movie_ids)
        elif movie_ids is not None:
            raise ClientError('Beim Fortsetzen bleibt die ursprüngliche Filmauswahl unverändert. Nur die Warteschlangenkennung senden.')
        with self.scans.lock:
            if (self.thread and self.thread.is_alive()) or (self._job and self._job['status'] in JOB_ACTIVE):
                raise ClientError('Zuerst den aktuellen Qui-Auftrag abschließen oder manuell klären.')
            if self._batch and any(row['status'] == 'active' for row in self._batch['entries']):
                raise ClientError('Ein gespeicherter Qui-Auftrag ist nicht eindeutig geklärt. Keine neue Warteschlange starten.')
            snapshot = self.store.snapshot()
            if (not isinstance(snapshot, dict) or snapshot.get('partial') is True or snapshot.get('cancelled') is True
                    or not isinstance(snapshot.get('movies'), list) or not snapshot['movies']):
                raise ClientError('Für die Warteschlange zuerst einen vollständigen Bibliotheks-Scan ausführen.')
            if batch_id is not None:
                if not self._batch or self._batch['id'] != batch_id:
                    raise ClientError('Qui-Warteschlange nicht gefunden.')
                candidates = [deepcopy(row) for row in self._batch['entries'] if row['status'] == 'pending']
                scope = _scope(self._batch)
            else:
                saved = defaultdict(list)
                for row in snapshot['movies']:
                    if isinstance(row, dict) and type(row.get('id')) is int:
                        saved[row['id']].append(row)
                if any(len(saved[identity]) != 1 for identity in movie_ids):
                    raise ClientError('Die Filmauswahl ist nicht eindeutig in der gespeicherten Auswertung vorhanden. Ansicht neu laden.')
                candidates = [dict(movie_id=identity, title=saved[identity][0].get('title', '')) for identity in movie_ids]
                scope = 'selection'
            if (not candidates and not (batch_id is not None and self._batch_history_pending())) or len(candidates) > MAX_ENTRIES:
                raise ClientError('Keine verbleibenden Filme oder zu viele Filme für eine einzelne Warteschlange.')
            connection = _binding(self.config)
        radarr, client = RadarrClient(self.config), None
        try:
            library = radarr.movies()
            context = self._preview_context(snapshot, library)
            client = CurrentQuiClient(self.config)
            cached = _CachedReads(client, self.config)
            entries, settings_groups, seen = [], {}, set()
            for candidate in candidates:
                identity = candidate['movie_id']
                if type(identity) is not int or identity <= 0 or identity in seen:
                    raise ClientError('Der gespeicherte Scan enthält keine eindeutigen Filmkennungen.')
                seen.add(identity)
                entry = dict(movie_id=identity, title=self._safe(candidate.get('title') or f'Film {identity}'))
                try:
                    movie = self._movie(identity, context)
                except ClientError as error:
                    entry.update(status='excluded', reason=self._safe(str(error)))
                    entries.append(entry)
                    continue
                # API failures abort the preview instead of silently excluding all films.
                proof = dict(movie, **cached.preflight(movie['path']))
                entry.update(title=proof['title'], path=proof['path'], proof_digest=_digest(proof), status='pending')
                entries.append(entry)
                group = dict(directory={'id': proof['directory_id'], 'path': proof['directory_path']},
                    instance=proof.get('instance', {'id': proof['instance_id'], 'name': f"Instanz {proof['instance_id']}"}),
                    settings=proof['settings'])
                settings_groups[_digest(group)] = group
        finally:
            radarr.close()
            if client:
                client.close()
        public_entries = [dict(movie_id=row['movie_id'], title=row['title'],
            status='ready' if row['status'] == 'pending' else 'excluded', **({'reason': row['reason']} if 'reason' in row else {}))
            for row in entries]
        eligible = sum(row['status'] == 'pending' for row in entries)
        if len(json.dumps(entries, ensure_ascii=False).encode()) > 3500 * 1024:
            raise ClientError('Diese Film-Warteschlange ist zu groß für die sichere Speicherung.')
        with self.scans.lock:
            if connection != _binding(self.config):
                raise ClientError('Einstellungen wurden geändert. Vorschau erneut prüfen.')
            token = secrets.token_urlsafe(24)
            self._batch_preview = dict(id=token, batch_id=batch_id, scope=scope, entries=entries, binding=connection)
            self._batch_expires = time.monotonic() + self.PREVIEW_SECONDS
        scope_warning = ('Nur die ausdrücklich ausgewählten Filme werden geprüft. Die Auswahl bleibt nach der Bestätigung unverändert.'
            if scope == 'selection' else
            'Diese ältere Warteschlange wurde für die gesamte damalige Auswertung angelegt; sie ist nicht auf den aktuellen Filter begrenzt.')
        if batch_id is not None:
            scope_warning += ' Fortgesetzt werden ausschließlich ihre verbleibenden Filme; aktuelle Filter fügen keine Filme hinzu.'
        return dict(preview_id=token, batch_id=batch_id, scope=scope, total=len(entries), eligible=eligible,
            excluded=len(entries) - eligible, entries=public_entries, settings_groups=list(settings_groups.values()),
            ready=bool(eligible) or batch_id is not None, expires_in=self.PREVIEW_SECONDS,
            warnings=[scope_warning,
                'Qui übernimmt passende Treffer nach seinen Einstellungen. Jeder Filmordner wird einzeln und nacheinander übergeben.',
                'Die Warteschlange kann lange laufen. Nach Neustart oder unsicherem Zustand ist eine neue Bestätigung erforderlich.'])

    def _confirmed_batch_preview(self, token, batch_id):
        preview = self._batch_preview
        if (not isinstance(token, str) or not preview or time.monotonic() >= self._batch_expires
                or not hmac.compare_digest(preview['id'].encode(), token.encode())
                or preview['batch_id'] != batch_id or preview['binding'] != _binding(self.config)):
            raise ClientError('Die Warteschlangen-Vorschau ist abgelaufen. Bitte erneut prüfen.')
        if batch_id is None and not any(row['status'] == 'pending' for row in preview['entries']):
            raise ClientError('Es gibt keine sicher prüfbaren Filme in dieser Vorschau.')
        return preview

    def _require_batch_idle(self):
        if self.scans.state['running'] or (self.thread and self.thread.is_alive()):
            raise ClientError('Es läuft bereits ein Vorgang. Bitte dessen Abschluss abwarten.')
        if self._batch and any(row['status'] == 'active' for row in self._batch['entries']):
            raise ClientError('Ein gespeicherter Qui-Auftrag ist nicht eindeutig geklärt.')
        self._ensure_batch_history()

    def _batch_history_pending(self):
        return bool(self._current_batch_entry() is not None and self._job['status'] in JOB_DONE
                    and not self._job.get('_history_recorded'))

    def _batch_history_failed(self):
        if self._current_batch_entry() is not None:
            self._batch.update(status='paused', _auto_continue=False,
                message='Ergebnis konnte nicht in der History gespeichert werden. Es bleibt im aktuellen Auftrag; Fortsetzung erneut bestätigen.')

    def _ensure_batch_history(self):
        if self._batch_history_pending():
            self._history(self._job['status'], self._job.get('message', ''))
            if self._batch_history_pending():
                raise ClientError('Das letzte Qui-Ergebnis konnte noch nicht archiviert werden. Schreibzugriff auf /config prüfen und erneut versuchen.')

    def start_batch(self, preview_id):
        with self.scans.lock:
            if self._batch and self._batch.get('_start_preview_id') == preview_id:
                return self.public()
            self._require_batch_idle()
            preview = self._confirmed_batch_preview(preview_id, None)
            previous = self._batch
            self._batch = dict(id=secrets.token_urlsafe(24), scope=preview['scope'], status='running', entries=deepcopy(preview['entries']),
                stop_requested=False, started_at=_now(), updated_at=_now(), finished_at=None,
                message='Film-Warteschlange wird gestartet.', _auto_continue=True,
                _binding=preview['binding'], _start_preview_id=preview_id, _last_preview_id=preview_id)
            try:
                self._save_batch()
            except Exception:
                self._batch = previous
                raise
            self._batch_preview = None
            self._batch_worker_active = True
            self._batch_state()
            self._launch(self._run_batch)
            return self.public()

    def continue_batch(self, batch_id, preview_id):
        with self.scans.lock:
            if not self._batch or self._batch['id'] != batch_id:
                raise ClientError('Qui-Warteschlange nicht gefunden.')
            if self._batch.get('_last_preview_id') == preview_id:
                return self.public()
            self._require_batch_idle()
            preview = self._confirmed_batch_preview(preview_id, batch_id)
            updates = {row['movie_id']: row for row in preview['entries']}
            previous = deepcopy(self._batch)
            for index, row in enumerate(self._batch['entries']):
                if row['status'] == 'pending':
                    if row['movie_id'] not in updates:
                        raise ClientError('Warteschlange wurde geändert. Vorschau erneut prüfen.')
                    self._batch['entries'][index] = deepcopy(updates[row['movie_id']])
            self._batch.update(status='running', stop_requested=False, _auto_continue=True,
                _binding=preview['binding'], _last_preview_id=preview_id, finished_at=None,
                message='Bestätigte Warteschlange wird fortgesetzt.')
            try:
                self._save_batch()
            except Exception:
                self._batch = previous
                raise
            self._batch_preview = None
            self._batch_worker_active = True
            self._batch_state()
            self._launch(self._run_batch)
            return self.public()

    def stop_batch(self, batch_id):
        with self.scans.lock:
            if not self._batch or self._batch['id'] != batch_id:
                raise ClientError('Qui-Warteschlange nicht gefunden.')
            if self._batch['status'] in ('completed', 'paused'):
                return self.public()
            self._batch.update(stop_requested=True, _auto_continue=False,
                status='stopping' if self.thread and self.thread.is_alive() else 'paused',
                message='Keine weiteren Filme werden gestartet. Ein aktueller Qui-Lauf wird weiter überwacht.')
            if self._job and self._current_batch_entry() and self._job['status'] in ('unknown', 'unreachable'):
                self._batch['status'] = 'blocked'
            if not self._current_batch_entry() and any(row['status'] == 'active' for row in self._batch['entries']):
                self._batch['status'] = 'blocked'
            self._save_batch()
            self._batch_state()
            return self.public()

    def _batch_state(self):
        if (self.scans.state.get('running')
                and self.scans.state.get('kind') not in ('qui_scan', 'qui_batch')):
            return
        if self._job and self._job['status'] in JOB_ACTIVE:
            self._state()
            return
        batch = self._public_batch()
        if batch:
            self.scans.state = dict(running=self._batch_reserves_slot(), kind='qui_batch', phase='qui_batch',
                current=batch['processed'], total=batch['eligible'], cancellable=False, cancel_requested=False,
                detail=batch['message'], error=None, movie_id=None, movie_title=None, bytes_done=0, bytes_total=0)

    def _batch_job_updated(self):
        entry = self._current_batch_entry()
        if entry and self._job['status'] in ('unknown', 'unreachable'):
            self._batch.update(status='blocked', _auto_continue=False,
                message='Unklarer Qui-Zustand. Weitere Filme warten auf manuelle Prüfung und neue Bestätigung.')
            self._save_batch()

    def _batch_job_finished(self):
        entry = self._current_batch_entry()
        if not entry or self._job['status'] not in JOB_DONE:
            return
        if self._job.get('_batch_not_submitted'):
            entry['status'] = 'pending'
        else:
            entry['status'] = self._job['status']
        if self._job['status'] not in ('completed', 'skipped'):
            self._batch['_auto_continue'] = False
        pending = any(row['status'] == 'pending' for row in self._batch['entries'])
        if self._batch_history_pending():
            self._batch_history_failed()
        elif not pending:
            self._batch.update(status='completed', _auto_continue=False, finished_at=_now(), message='Warteschlange abgeschlossen.')
        elif not self._batch.get('_auto_continue'):
            self._batch.update(status='paused', message='Weitere Filme warten auf eine neue Vorschau und Bestätigung.')
        self._save_batch()

    def _batch_before_submit(self):
        with self.scans.lock:
            entry = self._current_batch_entry()
            if not entry or self._batch.get('_auto_continue'):
                return True
            self._job['_batch_not_submitted'] = True
            self._finish('canceled', 'Warteschlange vor der Übergabe gestoppt. Dieser Film bleibt vorgemerkt.')
            return False

    def _resume_batch(self):
        if not self._batch or self._batch['status'] == 'completed':
            return
        self._batch.update(_auto_continue=False, status='paused',
            message='Nach Neustart werden keine weiteren Filme gestartet. Restliche Warteschlange erneut bestätigen.')
        entry = self._current_batch_entry()
        if entry:
            if self._job['status'] in JOB_DONE:
                self._history(self._job['status'], self._job.get('message', ''))
                self._batch_job_finished()
            else:
                entry['status'] = 'active'
                if not self._job.get('run_id') or self._job['status'] in ('unknown', 'unreachable'):
                    self._batch['status'] = 'blocked'
        elif any(row['status'] == 'active' for row in self._batch['entries']):
            self._batch['status'] = 'blocked'
            self._batch['message'] = 'Gespeicherter Auftrag ist nicht eindeutig zuordenbar. Keine automatische Fortsetzung.'
        self._save_batch()
        self._batch_state()

    def _run_batch(self):
        from .qui_manager import binding
        try:
            while True:
                with self.scans.lock:
                    if not self._batch or not self._batch.get('_auto_continue') or self._stop.is_set():
                        return
                    pending = [(index, row) for index, row in enumerate(self._batch['entries']) if row['status'] == 'pending']
                    if not pending:
                        self._batch.update(status='completed', _auto_continue=False, finished_at=_now(), message='Warteschlange abgeschlossen.')
                        self._save_batch()
                        return
                    index, entry = pending[0]
                    wanted = deepcopy(entry)
                try:
                    proof = self._check(wanted['movie_id'])
                    if _digest(proof) != wanted['proof_digest'] or self._batch['_binding'] != _binding(self.config):
                        raise ClientError('Film oder Qui-Einstellungen wurden geändert. Die restliche Warteschlange erneut bestätigen.')
                except ClientError as error:
                    with self.scans.lock:
                        self._batch.update(status='paused', _auto_continue=False, message=self._safe(str(error)))
                        self._save_batch()
                    return
                with self.scans.lock:
                    if not self._batch.get('_auto_continue') or self._stop.is_set():
                        return
                    # Durable job receipt comes first. If writing the queue then
                    # fails, recovery treats this unsubmitted receipt as unknown.
                    previous_job = self._job
                    self._job = dict(id=secrets.token_urlsafe(24), movie_id=proof['movie_id'], title=proof['title'], path=proof['path'],
                        status='submitting', phase='submitting', message='Film und Qui-Einstellungen werden erneut geprüft.',
                        run_id=None, directory_id=proof['directory_id'], instance_id=proof['instance_id'],
                        started_at=_now(), updated_at=_now(), finished_at=None, progress={}, result=None, error=None,
                        _binding=binding(self.config), _submitted=False, _history_recorded=False,
                        _batch_id=self._batch['id'], _batch_index=index)
                    try:
                        self._save()
                    except Exception:
                        self._job = previous_job
                        raise
                    entry['status'] = 'active'
                    self._save_batch()
                    self._state()
                self._submit(proof)  # Includes GET monitoring and individual history.
                with self.scans.lock:
                    if self._job['status'] not in ('completed', 'skipped'):
                        return
        except Exception:
            with self.scans.lock:
                self._batch.update(status='blocked', _auto_continue=False,
                    message='Warteschlange konnte nicht sicher fortgesetzt werden. Gespeicherten Auftrag prüfen.')
                try:
                    self._save_batch()
                except Exception:
                    pass
        finally:
            with self.scans.lock:
                self._batch_worker_active = False
                if self._batch and self._batch['status'] == 'stopping':
                    self._batch.update(status='paused', message='Weitere Filme warten auf neue Bestätigung.')
                    try:
                        self._save_batch()
                    except Exception:
                        self._batch['status'] = 'blocked'
                # The terminal transition may already have released the slot.
                # Never replace the state of a new scan started in that interval.
                if self.scans.state.get('kind') in ('qui_scan', 'qui_batch'):
                    self._batch_state()
