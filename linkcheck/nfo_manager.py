"""Direction-specific NFO previews with a shared worker lock and single-use confirmations."""

from copy import deepcopy
from datetime import datetime, timezone
import hmac
import logging
import secrets
import threading
import time

from . import sonarr_nfo
from .clients import ClientError
from .history import _text, record_history
from .scanner import _Cancelled, _check_cancel


class NfoManager:
    PLAN_SECONDS = 900

    def __init__(self, scans, imports, *, to_library=False):
        self.scans, self.imports = scans, imports
        self.to_library = to_library
        self.reset()

    def reset(self):
        self._plan = self._result = self._error = None
        self._scope = dict(library=None, movie_id=None, series_id=None, title='')
        self._expires = 0

    def _active(self):
        if time.monotonic() >= self._expires:
            self._plan = None
        return self._plan

    def public(self):
        with self.scans.lock:
            plan = self._active()
            return dict(plan=deepcopy(plan['public']) if plan else None,
                        result=deepcopy(self._result), error=self._error, **self._public_scope())

    def _public_scope(self):
        if self.to_library:
            return {key: self._scope[key] for key in ('library', 'movie_id', 'series_id', 'title')}
        return dict(series_id=self._scope['series_id'], series_title=self._scope['title'])

    def _library_scope(self, library, movie_id, series_id, hosts):
        movies = (self.scans.store.snapshot(library) or {}).get('movies', [])
        if library == 'sonarr':
            rows = [row for row in movies if row.get('series_id') == series_id]
            key = 'series_title'
        else:
            rows = [row for row in movies if row.get('id') == movie_id]
            key = 'title'
        if not rows or (library == 'radarr' and len(rows) != 1):
            raise ClientError('Die Auswahl fehlt in der letzten Auswertung. Bitte zuerst die Bibliothek scannen.')
        # Snapshot names only help narrow the inventory. All evidence is checked live.
        names = frozenset(name for row in rows for host, status in row.get('statuses', {}).items()
                          if host in hosts for name in status.get('torrent_names', ()) if isinstance(name, str) and name)
        return dict(library=library, movie_id=movie_id, series_id=series_id,
                    title=_text(rows[0].get(key), 240), torrent_names=names)

    def start(self, *, tracker_ids=None, library='sonarr', movie_id=None, series_id=None, plan_id=None):
        with self.scans.lock:
            if self.scans.state['running']:
                return False
            applying = plan_id is not None
            if applying:
                self.imports._check_enabled()
                plan = self._active()
                if not plan or not plan['plans'] or not hmac.compare_digest(plan_id.encode(), plan['public']['id'].encode()):
                    raise ClientError('Der NFO-Plan ist leer, abgelaufen oder ungültig. Bitte neu prüfen.')
                tracker_ids = plan['public']['tracker_ids']
                library = self._scope['library']
                selected = self.scans.store.preferences().get('selected_trackers')
                if selected is not None and set(selected) != set(tracker_ids):
                    raise ClientError('Die Tracker-Auswahl hat sich geändert. Bitte neu prüfen.')
            if not self.scans.config.public()['sonarr_configured' if library == 'sonarr' else 'configured']:
                raise ClientError('Zuerst die Bibliothek und die Torrent-Verbindung einrichten.')
            hosts = sonarr_nfo.tracker_hosts(self.scans.store, tracker_ids)
            if applying and hosts != plan['hosts']:
                raise ClientError('Die Tracker-Zuordnung hat sich geändert. Bitte neu prüfen.')
            plans = plan['plans'] if applying else None
            if applying:
                scope = self._scope
            elif self.to_library:
                scope = self._library_scope(library, movie_id, series_id, hosts)
            else:
                scope = dict(library='sonarr', series_id=series_id, movie_id=None, title='')
            self.reset()
            self._scope = scope
            kind = ('nfo_repair_' if self.to_library else 'nfo_') + ('apply' if applying else 'plan')
            self.scans.cancel.clear()
            self.scans.state = dict(running=True, library=library, kind=kind, phase=kind, current=0, total=0,
                                    movie_id=None, movie_title=None, cancellable=not applying, cancel_requested=False,
                                    bytes_done=0, bytes_total=0, detail='NFO-Prüfung wird vorbereitet.', error=None)
            self.scans.thread = threading.Thread(target=self._run, args=(tracker_ids, hosts, plans),
                                                 name='linkcheck-' + kind, daemon=True)
            self.scans.thread.start()
            return True

    def _check_write(self, plan):
        with self.scans.lock:
            self.imports._check_enabled(plan=plan)
            media_ids = ({key for f in plan['files'] for key in f['video_ids']} if self.to_library
                         else {f['movie_id'] for f in plan['files']})
            if any(row['movie_id'] in media_ids and row.get('library', 'radarr') == self._scope['library']
                   for row in self.imports._pending_imports):
                raise ClientError('Für diese Mediendatei ist noch ein Torrent-Import offen.')

    def _preview(self, hosts):
        scans = self.scans
        if self.to_library:
            from . import library_nfo
            return library_nfo.preview(scans.config, hosts, self._scope, scans.progress, scans.cancel, scans.store)
        rows = None
        series_id = self._scope['series_id']
        if series_id is not None:
            rows = sonarr_nfo.read_series(scans.config, series_id)
            with scans.lock:
                self._scope['title'] = (_text(rows[0].get('series_title'), 240) if rows else '') or f'Serie {series_id}'
        return sonarr_nfo.preview(scans.config, hosts, scans.progress, scans.cancel, series_rows=rows)

    def _apply(self, hosts, plans):
        scans = self.scans
        if self.to_library:
            from . import library_nfo
            return library_nfo.apply(scans.config, hosts, self._scope, plans, scans.progress, scans.cancel,
                                     self._check_write, scans.store)
        return sonarr_nfo.apply(scans.config, hosts, plans, scans.progress, scans.cancel,
                                self._check_write, series_id=self._scope['series_id'])

    def _run(self, tracker_ids, hosts, plans):
        started = time.monotonic()
        scans = self.scans
        status, message = 'success', ''
        applying = plans is not None
        series_id, movie_id = self._scope['series_id'], self._scope['movie_id']
        details = dict(scope='series' if series_id is not None else 'movie' if movie_id else 'library',
                       stage='apply' if applying else 'preview')
        try:
            if not applying:
                plans, warnings = self._preview(hosts)
                files = [dict(source=item['source'], target=item['target'], title=item['title'],
                              **({} if self.to_library else dict(active=plan['active'])))
                         for plan in plans for item in plan['files']]
                expires_at = datetime.fromtimestamp(time.time() + self.PLAN_SECONDS, timezone.utc).isoformat()
                public = dict(id=secrets.token_urlsafe(32), files=files, tracker_ids=tracker_ids,
                              warnings=warnings, expires_at=expires_at, **self._public_scope())
                if not self.to_library:
                    public['active'] = sum(plan['active'] for plan in plans)
                details.update(file_count=len(files), warning_count=len(warnings))
                message = f'{len(files)} NFOs zum Verlinken gefunden. {len(warnings)} Hinweise.'
                with scans.lock:
                    _check_cancel(scans.cancel)
                    self._expires = time.monotonic() + self.PLAN_SECONDS
                    self._plan = dict(public=public, hosts=hosts, plans=plans)
            else:
                result = self._apply(hosts, plans)
                details.update(linked_count=result['linked'], warning_count=len(result['warnings']),
                               files_skipped=result['skipped'])
                message = f"{result['linked']} NFOs verlinkt, {result['skipped']} ausgelassen."
                if not self.to_library:
                    message += (f" Datenprüfung für {result['rechecked']} Torrents angefordert, "
                                f"{result['resumed']} nach 100 % wieder gestartet.")
                if result['warnings']:
                    message += ' ' + result['warnings'][0]
                    if not result['linked'] or not self.to_library and (
                            not result['rechecked'] or not result['resumed'] and all(plan['active'] for plan in plans)):
                        status = 'error'
                with scans.lock:
                    self._result = result
        except _Cancelled:
            status, message = 'cancelled', 'NFO-Prüfung abgebrochen.'
        except Exception as error:
            status = 'error'
            if isinstance(error, ClientError):
                message = str(error)
            else:
                logging.getLogger(__name__).error('NFO check failed (%s)', type(error).__name__)
                message = 'NFO-Prüfung fehlgeschlagen. Verbindung und Dateizugriff prüfen.'
        finally:
            with scans.lock:
                if status == 'error':
                    details['error'] = self._error = message
                details['duration_seconds'] = time.monotonic() - started
                library = self._scope['library']
                direction = f'Torrent → {library.capitalize()}' if self.to_library else 'Sonarr → Torrent'
                operation = 'NFOs verlinken' if applying else 'NFO-Prüfung'
                record_history(scans.store, dict(kind='repair', library=library, status=status, summary=message,
                               movie_id=movie_id, movie_title=self._scope['title'] or (f'Serie {series_id}' if series_id else ''),
                               title=f'{direction} · {operation}',
                               details=details), scans.config)
                scans.state.update(running=False, phase='complete' if status == 'success' else status,
                                   detail=message, error=self._error, cancellable=False)
