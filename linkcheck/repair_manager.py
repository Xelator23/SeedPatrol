"""One reviewed repair plan at a time, sharing the scan worker's mutex."""

from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import hmac
import logging
import secrets
import threading
import time

from . import library_tags
from .clients import ClientError
from .history import record_history, worker_event
from .repair_fs import execute_repair, recover_repairs
from .repair_plan import prepare_repair, prepare_scheduled_repair, series_copies
from .scanner import _path_key
from .series_scope import series_scope_title, validate_series_scope
from .tracker_groups import project_snapshot

logger = logging.getLogger(__name__)


class RepairManager:
    PLAN_SECONDS = 15 * 60

    def __init__(self, config, store, scan_manager):
        self.config, self.store, self.scans = config, store, scan_manager
        self._plan = None
        self._expires = 0
        self._result = None
        self._error = None
        self._blocked = False
        self._recovery_warnings = []
        if config.repair_enabled:
            self._recover()

    def _recover(self):
        """Keep existing recovery blocks even when settings are changed."""
        config = self.config
        if config.repair_enabled:
            try:
                recovery = recover_repairs(config)
                self._blocked = self._blocked or bool(recovery.get('blocked'))
                self._recovery_warnings = list(dict.fromkeys(self._recovery_warnings + list(recovery.get('warnings') or [])))
                if self._blocked:
                    self._error = self._error or 'Eine frühere Reparatur muss geklärt werden. Sicherungen bleiben erhalten.'
            except Exception as error:
                logger.error('Repair recovery failed (%s)', type(error).__name__)
                self._blocked = True
                self._error = 'Reparatur-Wiederherstellung fehlgeschlagen. Sicherungen bleiben erhalten.'

    def reconfigure(self, config):
        with self.scans.lock:
            if self.scans.state['running']:
                raise ClientError('Einstellungen können erst nach dem laufenden Vorgang geändert werden.')
            was_enabled = self.config.repair_enabled
            self.config = config
            self._plan = self._result = None
            self._expires = 0
            if not self._blocked:
                self._error = None
            if config.repair_enabled and not was_enabled:
                self._recover()

    def _check_enabled(self):
        if not self.config.repair_enabled:
            raise PermissionError('Hardlink-Reparatur ist deaktiviert. REPAIR_ENABLED und den /data-Schreibzugriff aktivieren.')
        if self._blocked:
            raise ClientError(self._error or 'Eine frühere Reparatur muss zuerst geklärt werden.')

    def public(self):
        with self.scans.lock:
            if self._plan is not None and time.monotonic() >= self._expires:
                self._plan = None
            plan = None
            if self._plan is not None:
                raw = self._plan
                plan = dict(id=raw['id'], movie_id=raw['movie_id'], tracker_id=raw['tracker_id'],
                            library=raw.get('library', 'radarr'),
                            title=raw.get('movie_title', ''), torrent_name=raw.get('torrent_name', ''),
                            created_at=raw['created_at'], expires_at=raw['expires_at'],
                            warnings=deepcopy(raw.get('warnings', [])), files=[])
                if 'series_scope' in raw:
                    plan['series_scope'] = dict(raw['series_scope'])
                for item in raw['files']:
                    action = ('already_linked' if item.get('already_linked') else
                              'replace' if item.get('target_signature') else 'link')
                    plan['files'].append(dict(source=item['source'], target=item['target'],
                                              kind=item['kind'], action=action))
                for item in raw.get('remove_files', []):
                    plan['files'].append(dict(source=None, target=item['target'], kind=item['kind'],
                                              action='remove', replacement_target=item['replacement_target']))
            return dict(plan=plan, result=deepcopy(self._result), error=self._error,
                        blocked=self._blocked, recovery_warnings=list(self._recovery_warnings))

    def _begin(self, kind, movie_id, title, library, worker, *args, series_scope=None):
        self.scans.cancel.clear()
        self.scans.state = dict(running=True, phase=kind, kind=kind, current=0, total=0,
                                detail='Hardlink-Reparatur wird vorbereitet.', error=None,
                                cancel_requested=False, cancellable=True, bytes_done=0, bytes_total=0,
                                movie_id=movie_id, movie_title=title, library=library)
        if series_scope:
            self.scans.state['series_scope'] = dict(series_scope)
        self.scans.thread = threading.Thread(target=self._run, args=(worker, *args), daemon=True,
                                             name='linkcheck-repair')
        self.scans.thread.start()

    def start_plan(self, movie_id, tracker_id, library='radarr', *, series_scope=None):
        with self.scans.lock:
            self._check_enabled()
            if self.scans.state['running']:
                return False
            if library not in ('radarr', 'sonarr'):
                raise ClientError('Ungültige Bibliothek.')
            trackers = self.store.list_trackers()
            tracker = next((row for row in trackers if row['id'] == tracker_id and not row['ignored']), None)
            if tracker is None:
                raise KeyError('Tracker fehlt in der Auswertung.')
            if series_scope is not None:
                if library != 'sonarr' or movie_id is not None:
                    raise ClientError('Genau eine Serie oder Staffel in Sonarr auswählen.')
                series_scope = validate_series_scope(series_scope)
                copies = series_copies(self.store.snapshot(library), tracker, series_scope)
                title = series_scope_title(copies[0], series_scope)
            else:
                snapshot = project_snapshot(self.store.snapshot(library), [tracker])
                movie = next((row for row in (snapshot or {}).get('movies', []) if row.get('id') == movie_id), None)
                if movie is None:
                    raise KeyError('Mediendatei fehlt in der Auswertung.')
                status = (movie.get('statuses') or {}).get(tracker_id, {}).get('status')
                if status not in {'copy', 'linked', 'shared'}:
                    raise ClientError('Zuerst den SHA-Scan für diese Datei abschließen.')
                title = movie.get('title')
            self._plan = self._result = self._error = None
            self._begin('repair_plan', movie_id, title, library, self._prepare, movie_id, tracker_id,
                        library, series_scope, series_scope=series_scope)
            return True

    def start_apply(self, plan_id):
        with self.scans.lock:
            self._check_enabled()
            if self.scans.state['running']:
                return False
            if self._plan is None or time.monotonic() >= self._expires:
                self._plan = None
                raise ClientError('Der Reparaturplan ist abgelaufen. Bitte erneut prüfen.')
            if not hmac.compare_digest(self._plan['id'].encode(), plan_id.encode()):
                raise ClientError('Reparaturplan nicht gefunden. Bitte erneut prüfen.')
            plan = self._plan
            self._plan = self._result = self._error = None
            self._begin('repair_apply', plan['movie_id'], plan.get('movie_title'), plan['library'], self._apply,
                        plan, series_scope=plan.get('series_scope'))
            return True

    def _progress(self, data):
        update = dict(data)
        if update.get('phase') in {'repair_commit', 'repair_cleanup'}:
            update['cancellable'] = False
        self.scans.progress(update)

    def _live_plan(self, movie_id, tracker_id, library, scope):
        plan = prepare_repair(self.config, self.store, movie_id, tracker_id,
                              self._progress, self.scans.cancel, library, **(dict(series_scope=scope) if scope else {}))
        if any(f['kind'] == 'video' and not f.get('already_linked') for f in plan['files']):
            binding = library_tags.binding(self.scans, library)
            if binding:
                notice = library_tags.notice(self.scans, library)
                plan = dict(plan, tag_binding=binding, warnings=[*plan.get('warnings', []), notice])
        return plan

    def _prepare(self, movie_id, tracker_id, library, scope):
        plan = self._live_plan(movie_id, tracker_id, library, scope)
        with self.scans.lock:
            if self.scans.cancel.is_set():
                return False
            now = time.time()
            plan = deepcopy(plan)
            plan.update(id=secrets.token_urlsafe(32), library=library,
                        created_at=datetime.fromtimestamp(now, timezone.utc).isoformat(),
                        expires_at=datetime.fromtimestamp(now + self.PLAN_SECONDS, timezone.utc).isoformat())
            self._expires = time.monotonic() + self.PLAN_SECONDS
            self._plan = plan
            return True

    def _apply(self, plan):
        fresh = self._live_plan(plan['movie_id'], plan['tracker_id'], plan['library'], plan.get('series_scope'))
        keys = ('source', 'target', 'kind', 'source_signature', 'target_signature', 'sha256', 'already_linked')
        def file_claims(value):
            return sorted(tuple(item.get(key) for key in keys) for item in value.get('files', []))
        def removal_claims(value):
            fields = ('target', 'kind', 'target_signature', 'sha256', 'replacement_target')
            return sorted(tuple(item.get(key) for key in fields) for item in value.get('remove_files', []))
        if (fresh.get('library', 'radarr') != plan['library']
                or fresh.get('tag_binding') != plan.get('tag_binding')
                or fresh.get('series_scope') != plan.get('series_scope')
                or fresh.get('tracker_hosts') != plan.get('tracker_hosts')
                or fresh.get('episodes') != plan.get('episodes')
                or fresh.get('episode_claim') != plan.get('episode_claim')
                or fresh.get('torrent_hash') != plan.get('torrent_hash')
                or sorted(fresh.get('source_domains', [])) != sorted(plan.get('source_domains', []))
                or file_claims(fresh) != file_claims(plan)
                or removal_claims(fresh) != removal_claims(plan)):
            raise ClientError('Dateien oder Torrent-Zuordnung haben sich seit der Vorschau geändert. Bitte erneut prüfen.')
        if 'series_scope' in plan:
            return self._apply_series(plan)
        result = execute_repair(self.config, plan, self._progress, self.scans.cancel)
        if result.get('cancelled'):
            return False
        if result.get('verified') is not True:
            raise ClientError('Die Hardlink-Reparatur konnte nicht bestätigt werden.')
        service = 'Sonarr' if plan['library'] == 'sonarr' else 'Radarr'
        public = dict(movie_id=plan['movie_id'], title=plan.get('movie_title', ''), library=plan['library'],
                      linked_count=result.get('linked_count', 0), already_linked_count=result.get('already_linked_count', 0),
                      removed_count=result.get('removed_count', 0),
                      verified=True, message=f'Hardlinks hergestellt und geprüft. {service}-Pfad und Dateiname bleiben erhalten.')
        if public['removed_count']:
            public['message'] += ' Alte NFO-Dateien wurden nach Prüfung der neuen Hardlinks entfernt.'
        try:
            self._update_movies([plan])
        except Exception as error:
            logger.error('Repair snapshot refresh failed (%s)', type(error).__name__)
            public['message'] = 'Hardlinks hergestellt und geprüft. Bitte einen normalen Scan zum Aktualisieren der Anzeige starten.'
        if public['linked_count']:
            public['message'] = self._tag_links(plan, [plan], public['message'])
        with self.scans.lock:
            self._result = public
        return True

    def _tag_links(self, plan, completed, message):
        if not plan.get('tag_binding'):
            return message
        pairs = [dict(hash=item['torrent_hash'], source=f['source'], target=f['target'])
                 for item in completed for f in item['files'] if f['kind'] == 'video' and not f.get('already_linked')]
        outcome = library_tags.apply_linked(self.scans, plan['library'], pairs)
        return ' '.join(filter(None, (message, outcome)))

    def _apply_series(self, plan):
        """One reviewed selection, one recoverable transaction per episode file."""
        completed = []
        total = len(plan['episodes'])

        def progress(data):
            self._progress(dict(data, current=len(completed), total=total))

        try:
            for entry in plan['episodes']:
                if self.scans.cancel.is_set():
                    return False
                result = execute_repair(self.config, entry, progress, self.scans.cancel)
                if result.get('cancelled'):
                    return False
                if result.get('verified') is not True or result.get('linked_count') != 1:
                    raise ClientError('Die Hardlink-Reparatur konnte nicht bestätigt werden.')
                completed.append(entry)
            return True
        finally:
            if completed:
                count = len(completed)
                message = f'{count} von {total} Videodateien verknüpft und geprüft.'
                try:
                    self._update_movies(completed)
                except Exception as error:
                    logger.error('Series repair snapshot refresh failed (%s)', type(error).__name__)
                    message += ' Bitte einen normalen Scan zum Aktualisieren der Anzeige starten.'
                if count == total:
                    message = self._tag_links(plan, completed, message)
                with self.scans.lock:
                    self._result = dict(movie_id=None, library='sonarr', series_scope=plan['series_scope'],
                                        title=plan['movie_title'], message=message, linked_count=count,
                                        already_linked_count=0, removed_count=0, verified=count == total)
                    self.scans.state.update(current=count, total=total)

    def _update_movies(self, plans, *, store=None, scanned_at=None):
        library = plans[0]['library']
        store = self.store if store is None else store
        with store.lock:
            snapshot = store.snapshot(library)
            if scanned_at is not None and snapshot.get('scanned_at') != scanned_at:
                raise ClientError('Die Auswertung wurde inzwischen aktualisiert.')
            movies = {row['id']: row for row in snapshot['movies']}
            for plan in plans:
                self._mark_linked(movies[plan['movie_id']], plan)
            store.set_snapshot(snapshot, library)

    @staticmethod
    def _mark_linked(movie, plan):
        # The engine verified each source/target inode. Only source torrent's
        # observed raw tracker hosts receive a positive; all other evidence stays.
        video = next(row for row in plan['files'] if row['kind'] == 'video')
        if movie.get('path') != video['target']:
            raise ValueError('Snapshot path changed')
        if not video.get('already_linked'):
            for domain, status in movie.get('statuses', {}).items():
                if domain not in plan.get('source_domains', []) and status.get('status') in {'linked', 'shared'}:
                    movie['statuses'][domain] = dict(status='unknown',
                        reason='Datei nach Reparatur ersetzt. Verbindung mit einem normalen Scan erneut prüfen.',
                        torrent_names=status.get('torrent_names', []))
        for domain in plan.get('source_domains', []):
            movie.setdefault('statuses', {})[domain] = dict(
                status='linked', reason='Hardlink zur Torrent-Datei nach Reparatur bestätigt.',
                torrent_names=[plan.get('torrent_name') or 'Torrent'])
        movie['repaired_at'] = datetime.now(timezone.utc).isoformat()

    def _run(self, worker, *args):
        started = time.monotonic()
        context = dict(self.scans.state)
        status = 'error'
        history_plan = args[0] if args and isinstance(args[0], dict) else None
        try:
            success = worker(*args)
            with self.scans.lock:
                if self.scans.state.get('kind') == 'repair_plan' and self.scans.cancel.is_set():
                    self._plan = None
                    success = False
                if success:
                    status = 'success'
                    self.scans.progress(dict(phase='complete', detail='Reparaturplan bereit.' if self._plan else 'Hardlink-Reparatur abgeschlossen.'))
                else:
                    status = 'cancelled'
                    self._cancelled()
        except Exception as error:
            with self.scans.lock:
                if (self.scans.cancel.is_set() and self.scans.state.get('cancellable', True)
                        and not getattr(error, 'blocked', False)):
                    status = 'cancelled'
                    self._cancelled()
                else:
                    self._error = str(error) if isinstance(error, ClientError) else 'Hardlink-Reparatur fehlgeschlagen. Zugriffsrechte und Pfade prüfen.'
                    if getattr(error, 'blocked', False):
                        self._blocked = True
                        self._recovery_warnings = [self._error]
                    self.scans.state.update(phase='error', error=self._error)
                    if not isinstance(error, ClientError):
                        logger.error('Repair failed (%s)', type(error).__name__)
        finally:
            with self.scans.lock:
                event = worker_event('repair', context, status, time.monotonic() - started,
                                     plan=self._plan or history_plan, result=self._result, error=self._error)
                event['details']['blocked'] = self._blocked
                record_history(self.store, event, self.config)
                self.scans.state['running'] = False

    def _cancelled(self):
        detail = self._result['message'] if self._result else 'Keine Reparatur übernommen.'
        self.scans.progress(dict(phase='cancelled', detail='Abgebrochen. ' + detail))


class _AutomationStopped(ClientError):
    pass


def run_scheduled_repairs(repairs, config, store, library, candidates, enabled):
    """Run on the reserved scan worker without using or replacing a manual plan."""
    scans = repairs.scans
    counts = dict(repaired=0, skipped=0, failed=0)
    completed = []
    total = len(candidates)
    if not total:
        return counts

    def history(status, message, movie=None):
        state = dict(library=library, movie_id=(movie or {}).get('id'), movie_title=(movie or {}).get('title'))
        event = worker_event('repair', state, status, time.monotonic() - started,
                             error=message if status == 'error' else None)
        event.update(title='Automatik · Hardlink-Reparatur', summary=message)
        event['details']['blocked'] = repairs._blocked
        if status == 'success':
            event['details'].update(linked_count=1, verified=True)
        record_history(store, event, config)

    def check_active():
        if scans.cancel.is_set() or not enabled():
            raise _AutomationStopped('Automatik deaktiviert oder abgebrochen.')
        with scans.lock:
            if repairs._blocked:
                raise ClientError(repairs._error or 'Wiederherstellung erforderlich.')
            if not (scans.state.get('running') and repairs.config.repair_enabled and config.repair_enabled):
                raise ClientError('Keine Freigabe für die automatische Hardlink-Reparatur.')
            if repairs._plan is not None and time.monotonic() < repairs._expires:
                raise _AutomationStopped('Eine manuelle Reparatur ist noch zur Bestätigung offen.')

    def progress(data):
        # execute_repair rolls back staged links if permission was revoked during hashing.
        if data.get('phase') == 'repair_commit':
            check_active()
        scans.progress(dict(data, phase='automation_repair', current=index, total=total,
                            cancellable=data.get('cancellable', True)))

    started = time.monotonic()
    try:
        check_active()
        snapshot = store.snapshot(library) or {}
        if (library not in ('radarr', 'sonarr') or snapshot.get('complete') is not True
                or snapshot.get('cancelled') or snapshot.get('partial') or snapshot.get('requires_rescan')):
            raise ClientError('Die automatische Reparatur benötigt einen vollständigen Scan.')
        movies = {row['id']: row for row in snapshot['movies']}
        paths = Counter(_path_key(row['path']) for row in snapshot['movies'] if row.get('path'))
        if len(movies) != len(snapshot['movies']) or len({key for key, _ in candidates}) != total:
            raise ClientError('Die Zuordnung der Videodateien ist nicht eindeutig.')
        for index, (movie_id, tracker_id) in enumerate(candidates):
            started = time.monotonic()
            check_active()
            movie = movies.get(movie_id)
            progress(dict(detail='Automatik prüft die SHA-Kopie.', cancellable=True, bytes_done=0, bytes_total=0))
            try:
                if not movie or not movie.get('path') or paths[_path_key(movie['path'])] != 1:
                    raise ClientError('Kein eindeutiger Dateipfad im aktuellen Scan.')
                plan = prepare_scheduled_repair(config, store, movie, tracker_id, progress, scans.cancel, library)
            except ClientError as error:
                counts['skipped'] += 1
                history('cancelled', f'Übersprungen. {error}', movie)
                continue
            check_active()
            try:
                result = execute_repair(config, plan, progress, scans.cancel)
                if result.get('cancelled'):
                    raise _AutomationStopped('Reparatur abgebrochen.')
                if result.get('verified') is not True or result.get('linked_count') != 1:
                    raise ClientError('Der Hardlink konnte nicht bestätigt werden.')
            except _AutomationStopped:
                raise
            except ClientError as error:
                if getattr(error, 'blocked', False):
                    with scans.lock:
                        repairs._blocked = True
                        repairs._error = str(error)
                        repairs._recovery_warnings = [repairs._error]
                    raise
                counts['failed'] += 1
                history('error', str(error), movie)
                continue
            completed.append(plan)
            counts['repaired'] += 1
            history('success', 'Video als Hardlink verknüpft und geprüft.', movie)
    except _AutomationStopped as error:
        counts['skipped'] = total - counts['repaired'] - counts['failed']
        history('cancelled', str(error))
    except ClientError as error:
        history('error', str(error))
        raise
    except Exception as error:
        logger.error('Scheduled repair failed (%s)', type(error).__name__)
        history('error', 'Automatische Reparatur fehlgeschlagen.')
        raise ClientError('Automatische Reparatur fehlgeschlagen.') from None
    finally:
        if completed:
            try:
                repairs._update_movies(completed, store=store, scanned_at=snapshot.get('scanned_at'))
            except Exception as error:
                logger.error('Scheduled repair snapshot refresh failed (%s)', type(error).__name__)
                history('error', 'Hardlinks erstellt. Für die Anzeige erneut scannen.')
                if not repairs._blocked:
                    raise ClientError('Hardlinks erstellt. Für die Anzeige erneut scannen.') from None
    return counts
