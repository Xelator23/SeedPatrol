import hmac
import json
import logging
import threading
import time
from copy import deepcopy
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, Response, jsonify, request, send_from_directory

from . import __version__, instances, library_tags
from .automation import register_automation
from .scan_actions import ScanActions
from .config import Config
from .qui import QuiClient
from .qui_manager import QuiManager
from .qui_search_manager import QuiSearchManager
from .settings import apply_settings, public_settings, settings_values
from .scanner import enrich_media_info
from .series_scope import in_scope, series_scope_title, validate_series_scope
from .repair_manager import RepairManager
from .release_manager import register_releases
from .library_tag_manager import register_library_tags
from .nfo_manager import NfoManager
from .torrent_import_manager import TorrentImportManager
from .store import Store
from .tracker_groups import project_snapshot
from .seedvault_manager import register_seedvault

logger = logging.getLogger(__name__)


class ScanManager:
    def __init__(self, config, store, scanner):
        self.config, self.store, self.scanner = config, store, scanner
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.state = dict(running=False, phase='idle', current=0, total=0, detail='',
                          error=None, cancel_requested=False, movie_id=None, movie_title=None, kind='scan', cancellable=True)
        self.thread = None

    def status(self):
        with self.lock:
            return dict(self.state)

    def progress(self, data):
        with self.lock:
            update = {key: value for key, value in data.items()
                      if key in ('phase', 'current', 'total', 'detail', 'bytes_done', 'bytes_total', 'cancellable')}
            if 'detail' in update and self.state.get('movie_title'):
                update['detail'] = f"{self.state['movie_title']}: {update['detail']}"
            self.state.update(update)

    def start(self, deep=False, movie_id=None, library='radarr', series_scope=None, *,
              scheduled_instance=None, scheduled_config=None, followup=None):
        from .clients import ClientError
        with self.lock:
            if self.state['running']:
                return False
            if scheduled_instance is not None or scheduled_config is not None or followup is not None:
                if (not scheduled_instance or scheduled_config is None or movie_id is not None
                        or series_scope is not None or library not in ('radarr', 'sonarr')):
                    raise ValueError('Die Automatik benötigt eine vollständige Bibliothek und ihre Instanz.')
                registry = self.store.instance_registry() or instances.initial(self.config)
                targets = {**registry['active_instances'], library: scheduled_instance}
                if instances.resolve(self.config, registry, targets) != scheduled_config:
                    raise ValueError('Die geplante Instanz wurde geändert.')
            movie_title = None
            if series_scope is not None:
                if library != 'sonarr' or movie_id is not None:
                    raise ClientError('Für die Serien- oder Staffelprüfung Sonarr ohne Einzeldatei auswählen.')
                series_scope = validate_series_scope(series_scope)
                if not deep and 'season' in series_scope:
                    raise ClientError('Der Einzelscan prüft alle Staffeln einer Serie.')
                previous = self.store.snapshot(library)
                first = next((row for row in (previous or {}).get('movies', []) if in_scope(row, series_scope)), None)
                if first is None:
                    raise KeyError(series_scope['series_id'])
                movie_title = series_scope_title(first, series_scope)
            elif movie_id is not None:
                if type(movie_id) is not int or movie_id <= 0 or not deep and library != 'radarr':
                    raise ClientError('Für den Film-Einzelscan eine gültige Radarr-ID auswählen.')
                previous = self.store.snapshot(library)
                movie = next((item for item in (previous or {}).get('movies', [])
                              if item.get('id') == movie_id), None)
                if movie is None:
                    raise KeyError(movie_id)
                movie_title = movie.get('title') or f'Film {movie_id}'
            targeted = movie_id is not None or series_scope is not None
            selected_instance = self.store.active_instance(library) if targeted else None
            action = 'SHA-Prüfung' if deep else 'Einzelscan'
            self.cancel.clear()
            self.state = dict(running=True, phase='starting', current=0, total=0, deep=deep,
                              detail=f'{movie_title}: {action} wird vorbereitet' if movie_title else 'Scan wird vorbereitet',
                              error=None, cancel_requested=False, bytes_done=0, bytes_total=0,
                              movie_id=movie_id, movie_title=movie_title, kind='scan', cancellable=True)
            self.state['library'] = library
            if scheduled_instance is not None:
                self.state['scheduled_instance'] = scheduled_instance
            if series_scope is not None:
                self.state['series_scope'] = dict(series_scope)
            self.thread = threading.Thread(target=self._run, args=(deep, movie_id, library, series_scope),
                                           kwargs=dict(selected_instance=selected_instance,
                                                       scheduled_instance=scheduled_instance,
                                                       scheduled_config=scheduled_config, followup=followup),
                                           daemon=True, name='linkcheck-scan')
            try:
                self.thread.start()
            except Exception:
                self.thread = None
                self.state.update(running=False, phase='error', error='Scan konnte nicht gestartet werden.')
                raise
            return True

    @staticmethod
    def _merge_partial(previous, result, movie_id, series_scope, title, *, deep=True):
        """SHA binds exact saved files. A normal scan refreshes the selected title."""
        from .clients import ClientError
        movies = result.get('movies')
        timestamp = result.get('scanned_at')
        if (result.get('partial') is not True or result.get('movie_id') != movie_id
                or result.get('series_scope') != series_scope
                or series_scope is not None and result.get('library') != 'sonarr'
                or not deep and result.get('deep') is not False
                or not deep and series_scope is None and result.get('library', 'radarr') != 'radarr'
                or not isinstance(movies, list) or not movies
                or any(not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] <= 0 for row in movies)
                or not isinstance(timestamp, str) or not timestamp.strip()):
            raise ClientError('Die Prüfung lieferte kein eindeutiges Ergebnis. Die letzte Auswertung bleibt erhalten.')
        matches = {i: row for i, row in enumerate((previous or {}).get('movies', []))
                   if (in_scope(row, series_scope) if series_scope is not None else row.get('id') == movie_id)}
        by_id = {row['id']: row for row in movies}
        refresh_series = series_scope is not None and not deep
        same_files = len(matches) == len(movies) and by_id.keys() == {row['id'] for row in matches.values()}
        if not matches or len(by_id) != len(movies) or not (refresh_series or same_files):
            raise ClientError('Die Auswahl ist in der gespeicherten Auswertung nicht mehr eindeutig vorhanden.')
        merged = deepcopy(previous)
        if refresh_series:
            ScanManager._replace_series(merged, result, matches, series_scope)
        else:
            for index, saved in matches.items():
                row = by_id[saved['id']]
                if series_scope is not None and any(row.get(k) != saved.get(k)
                        for k in ('series_id', 'tvdb_id', 'season', 'episodes', 'path')):
                    raise ClientError('Die Folgenzuordnung hat sich geändert. Bitte Sonarr erneut scannen.')
                if deep:
                    merged['movies'][index].update(deepcopy(row), sha_scanned_at=timestamp)
                else:
                    merged['movies'][index] = dict(row, scanned_at=timestamp)
        # A successful targeted scan cannot make a partial library complete.
        if result.get('complete') is not True:
            merged['complete'] = False
        warnings = list(merged.get('warnings') or [])
        for warning in result.get('warnings') or []:
            if isinstance(warning, str) and warning.strip():
                action = 'SHA-Prüfung' if deep else 'Einzelscan'
                scoped = f'{action} {title}: {warning}'
                if warning not in warnings and scoped not in warnings:
                    warnings.append(scoped)
        if warnings or 'warnings' in merged:
            merged['warnings'] = warnings
        return merged

    @staticmethod
    def _replace_series(merged, result, matches, scope):
        """Account for added, removed and regrouped episodes only in this series."""
        from .clients import ClientError
        rows = result['movies']
        missing = result.get('no_file_episodes')
        remaining = [row for i, row in enumerate(merged['movies']) if i not in matches]
        if (not isinstance(missing, list) or any(not in_scope(row, scope) for row in rows + missing)
                or {row.get('tvdb_id') for row in matches.values()} != {row.get('tvdb_id') for row in rows}
                or {row['id'] for row in rows}.intersection(row['id'] for row in remaining)
                or any(not row.get('episodes') for row in rows)
                or len(missing) != result.get('excluded_no_file')
                or len(missing) + sum(len(row['episodes']) for row in rows) != result.get('episode_count')):
            raise ClientError('Die Folgenzuordnung ist nicht eindeutig. Bitte Sonarr erneut scannen.')
        # Keep the original position and the full-library timestamp.
        index = min(matches)
        remaining[index:index] = [dict(row, scanned_at=result['scanned_at']) for row in rows]
        merged['movies'] = remaining
        merged['no_file_episodes'] = [row for row in merged.get('no_file_episodes', [])
                                      if not in_scope(row, scope)] + missing
        merged['excluded_no_file'] = len(merged['no_file_episodes'])
        merged['library_count'] = merged['episode_count'] = (
            merged['excluded_no_file'] + sum(len(row['episodes']) for row in merged['movies']))

    def _run(self, deep, movie_id=None, library='radarr', series_scope=None, *,
             selected_instance=None, scheduled_instance=None, scheduled_config=None, followup=None):
        from .clients import ClientError
        from .history import record_history
        config = self.config if scheduled_config is None else scheduled_config
        started = time.monotonic()
        result = None
        try:
            options = {'deep': deep}
            if not deep and (movie_id is not None or series_scope is not None):
                options['single'] = True
            if followup is not None and followup.repair_evidence is not None:
                options['repair_evidence'] = followup.repair_evidence
            if library == 'sonarr':
                options['library'] = library
            if movie_id is not None:
                options['movie_id'] = movie_id
            if series_scope is not None:
                options['series_scope'] = dict(series_scope)
            snapshot = self.scanner(config, self.store, self.progress, self.cancel, **options)
            result = snapshot
            # Serialize cancellation with committing the result.
            with self.lock:
                if self.cancel.is_set() or snapshot.get('cancelled'):
                    self.progress(dict(phase='cancelled', detail='Abgebrochen. Der vorherige Scan bleibt erhalten.'))
                else:
                    with self.store.lock:
                        if movie_id is not None or series_scope is not None:
                            if selected_instance != self.store.active_instance(library):
                                raise ClientError('Die aktive Instanz hat sich geändert. Bitte erneut prüfen.')
                            snapshot = self._merge_partial(self.store.snapshot(library), snapshot, movie_id,
                                                           series_scope, self.state['movie_title'], deep=deep)
                        elif snapshot.get('partial'):
                            raise ClientError('Unvollständiger Prüfumfang. Die letzte Auswertung bleibt erhalten.')
                        self.store.set_snapshot(snapshot, library, instance_id=selected_instance or scheduled_instance)
                    self.progress(dict(phase='complete', detail='SHA-Prüfung abgeschlossen' if deep else 'Scan abgeschlossen'))
        except ClientError as error:
            with self.lock:
                self.state.update(phase='error', error=str(error))
                self.progress(dict(detail='Vorheriges Ergebnis bleibt erhalten.'))
        except Exception as error:
            # Do not log request details, file paths or URLs containing credentials.
            logger.error('Scan failed (%s)', type(error).__name__)
            with self.lock:
                self.state.update(phase='error', error='Scan fehlgeschlagen. Konfiguration und Zugriffsrechte prüfen.')
                self.progress(dict(detail='Vorheriges Ergebnis bleibt erhalten.'))
        finally:
            with self.lock:
                phase = self.state.get('phase')
                status = 'success' if phase == 'complete' else 'cancelled' if phase == 'cancelled' else 'error'
                run_actions = status == 'success' and followup is not None
                self.state['running'] = run_actions
                scope = 'series' if series_scope is not None else 'movie' if movie_id is not None else 'library'
                details = dict(stage='scan', scope=scope,
                               deep=bool(deep), duration_seconds=round(time.monotonic() - started, 2))
                if status == 'error':
                    details['error'] = self.state.get('error')
                if status == 'success' and isinstance(result, dict):
                    details.update(complete=result.get('complete') is True,
                                   movie_count=len(result.get('movies') or []),
                                   warning_count=len(result.get('warnings') or []))
                    for key in ('library_count', 'excluded_no_file', 'series_count', 'episode_count'):
                        if type(result.get(key)) is int:
                            details[key] = result[key]
                title = 'SHA-Prüfung' if deep else 'Einzelscan' if scope != 'library' else 'Bibliotheksscan'
                if scheduled_instance is not None:
                    title = 'Automatik · ' + title
                record_history(self.store, dict(kind='sha' if deep else 'scan', status=status, library=library,
                    title=title, movie_id=movie_id, instance_id=selected_instance or scheduled_instance,
                    movie_title=self.state.get('movie_title') or '',
                    summary={'success': 'Prüfung abgeschlossen.', 'cancelled': 'Prüfung abgebrochen; vorheriges Ergebnis bleibt erhalten.',
                             'error': 'Prüfung fehlgeschlagen; vorheriges Ergebnis bleibt erhalten.'}[status],
                    details=details), config)
        if run_actions:
            # Keep the same worker reserved, including its cancellation event.
            # A failed follow-up cannot undo the already committed scan.
            try:
                report, partial = followup.run(result)
            except Exception as error:
                logger.error('Scheduled follow-up failed (%s)', type(error).__name__)
                report, partial = 'Folgeaktion fehlgeschlagen. Bitte die History prüfen.', True
            with self.lock:
                self.state.update(running=False, phase='cancelled' if self.cancel.is_set() else 'complete',
                                  detail=report, last_report=report, action_partial=partial, cancellable=False)

    def stop(self):
        with self.lock:
            if self.state['running'] and self.state.get('cancellable', True) and self.state['phase'] not in {'complete', 'cancelled', 'error'}:
                self.cancel.set()
                self.state['cancel_requested'] = True


def create_app(config=None, store=None, scanner=None):
    config = config or Config.from_env()
    store = store or Store(Path(config.config_dir) / 'linkcheck.sqlite3')
    overrides = store.settings()
    if overrides:
        config = apply_settings(config, overrides, stored=True)
    registry = store.instance_registry() or instances.initial(config)
    mutations = 0
    store.configure_torrent_backend(config)
    if scanner is None:
        from .scanner import scan
        scanner = scan
    app = Flask(__name__, static_folder='static', static_url_path='/static')
    app.config['MAX_CONTENT_LENGTH'] = 64 * 1024
    manager = ScanManager(config, store, scanner)
    repairs = RepairManager(config, store, manager)
    imports = TorrentImportManager(config, store, manager, repairs)
    nfos = NfoManager(manager, imports)
    nfo_repairs = NfoManager(manager, imports, to_library=True)
    qui = QuiManager(config, store, manager)
    qui_search = QuiSearchManager(config, store, manager, imports=imports)
    vault = register_seedvault(app, manager, imports)
    releases = register_releases(app, manager, imports)
    tag_jobs = register_library_tags(app, manager, imports, vault)
    register_automation(app, manager, vault, lambda: registry,
                        lambda: mutations or any(t and t.is_alive() for t in (qui.thread, qui_search.thread)),
                        ScanActions(manager, repairs, imports, qui_search, releases, vault))
    qui.resume()
    app.extensions.update(linkcheck_store=store, linkcheck_manager=manager, linkcheck_config=config,
                          linkcheck_repairs=repairs, linkcheck_imports=imports, linkcheck_qui=qui,
                          linkcheck_qui_search=qui_search, linkcheck_nfos=nfos, linkcheck_nfo_repairs=nfo_repairs)

    @app.before_request
    def access():
        nonlocal mutations
        if request.path in ('/healthz', '/icon.png'):
            return None
        if config.app_password:
            auth = request.authorization
            if not auth or not hmac.compare_digest((auth.username or '').encode(), config.app_username.encode()) or not hmac.compare_digest(
                    (auth.password or '').encode(), config.app_password.encode()):
                return Response('Anmeldung erforderlich', 401, {'WWW-Authenticate': 'Basic realm="SeedPatrol"'})
        if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            origin = request.headers.get('Origin')
            try:
                parsed_origin = urlsplit(origin) if origin else None
                invalid_origin = parsed_origin and (parsed_origin.scheme not in ('http', 'https')
                                                    or parsed_origin.netloc != request.host)
            except ValueError:
                invalid_origin = True
            if request.headers.get('X-LinkCheck-Request') != '1' or invalid_origin:
                return jsonify(error='Anfrageherkunft nicht erlaubt.'), 403
            if (request.method == 'POST' and (request.path == '/api/torrent-import/plan'
                    or request.path == '/api/torrent-import/path' and request.mimetype == 'multipart/form-data')):
                request.max_content_length = 16 * 1024 * 1024 + 64 * 1024
                if request.mimetype != 'multipart/form-data':
                    return jsonify(error='Eine .torrent-Datei als Formular hochladen.'), 415
            elif not request.is_json:
                return jsonify(error='JSON-Anfrage erforderlich.'), 415
            elif request.path in ('/api/seedvault/preview', '/api/releases/apply'):
                request.max_content_length = 1024 * 1024
        if request.path.startswith('/api/'):
            with manager.lock:
                # Bind requests from an open tab to its original connection set.
                # Never hold the worker lock while waiting for remote services.
                expected = request.headers.get('X-SeedPatrol-Revision')
                writing = request.method in ('POST', 'PUT', 'PATCH', 'DELETE')
                multi = any(len(rows) > 1 for rows in registry['instances'].values())
                if (expected is not None or writing and multi) and expected != registry['revision']:
                    return jsonify(error='Die Instanzen wurden geändert. Bitte die Seite neu laden.',
                                   instance_changed=True), 409
                if writing:
                    mutations += 1
                    request.environ['seedpatrol.mutation'] = True

    @app.teardown_request
    def finish_request(error):
        nonlocal mutations
        if request.environ.pop('seedpatrol.mutation', False):
            with manager.lock:
                mutations -= 1

    @app.errorhandler(413)
    def too_large(error):
        return jsonify(error='Die Anfrage ist zu groß. .torrent-Dateien dürfen höchstens 16 MiB groß sein.'), 413

    @app.after_request
    def headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self'; "
            "script-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'")
        cacheable_poster = (
            request.path.startswith('/api/posters/') and response.status_code == 200
            or request.endpoint == 'seedvault_poster' and response.status_code in (200, 304)
        )
        if request.path.startswith('/api/') and not cacheable_poster:
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.get('/healthz')
    def health():
        return jsonify(status='ok', version=__version__)

    @app.get('/')
    def index():
        return send_from_directory(app.static_folder, 'index.html')

    @app.get('/icon.png')
    def icon():
        # DockerMan fetches branding without application credentials.
        return send_from_directory(app.static_folder, 'icon.png', mimetype='image/png', max_age=86400)

    @app.get('/api/state')
    def state():
        library = request.args.get('library')
        if library not in (None, 'radarr', 'sonarr'):
            return jsonify(error='Unbekannte Bibliothek.'), 400
        with manager.lock:
            public_config = config.public()
            with store.lock:
                trackers = store.list_trackers()
                preferences = store.preferences()
                snapshot = store.snapshot() if library != 'sonarr' else None
                series = store.snapshot('sonarr') if library != 'radarr' else None
                summary = store.sonarr_summary()
                sonarr_open_count = (store.sonarr_open_count(trackers, preferences)
                                     if public_config['sonarr_configured'] else None)
            libraries = instances.public(registry)
            scan_state, repair_state, import_state = manager.status(), repairs.public(), imports.public()
            nfo_state, nfo_repair_state = nfos.public(), nfo_repairs.public()
            release_state = releases.public()
            seedvault_open_count = vault.open_count
        snapshot = project_snapshot(snapshot, trackers)
        if snapshot is not None:
            # Display-only enrichment of the copied snapshot: no rescans or writes.
            for movie in snapshot.get('movies', []):
                movie['media_info'], movie['media_info_sources'] = enrich_media_info(
                    movie.get('media_info'), movie.get('media_info_sources'), movie.get('path'))
        return jsonify(version=__version__, config=public_config, trackers=trackers, **libraries,
                       sonarr_snapshot=project_snapshot(series, trackers), sonarr_summary=summary,
                       sonarr_open_count=sonarr_open_count,
                       preferences=preferences, snapshot=snapshot, scan=scan_state, repair=repair_state,
                       torrent_import=import_state, qui=qui.public(), nfo=nfo_state, nfo_repair=nfo_repair_state,
                       release=release_state, seedvault_open_count=seedvault_open_count)

    @app.get('/api/settings')
    def get_settings():
        with manager.lock:
            return jsonify(**public_settings(config), **instances.public(registry, details=True))

    @app.post('/api/instances/switch')
    @app.put('/api/settings')
    def save_settings():
        nonlocal config, registry
        data = request.get_json(silent=True)
        switching = request.method == 'POST'
        with manager.lock:
            changing_instances = (switching or (isinstance(data, dict) and 'instances' in data)
                                  or any(len(rows) > 1 for rows in registry['instances'].values()))
            if ((mutations > 1 and changing_instances) or manager.state['running'] or (qui.thread and qui.thread.is_alive())
                    or (qui_search.thread and qui_search.thread.is_alive())):
                return jsonify(error='Einstellungen können erst nach dem laufenden Vorgang geändert werden.'), 409
            try:
                update = instances.switch if switching else instances.draft
                updated, next_registry = update(config, registry, data)
                discard = set(instances.discarded(config, updated, registry, next_registry))
            except ValueError as error:
                return jsonify(error=str(error)), 400
            active = registry['active_instances']
            invalidate = ('radarr', active['radarr']) in discard
            invalidate_series = ('sonarr', active['sonarr']) in discard
            for proof in vault.pending.values():
                library = proof['title']['library']
                if not any(r['id'] == proof['targets'][library] for r in next_registry['instances'][library]):
                    return jsonify(error='Diese Instanz hat noch offene SeedVault-Übernahmen. Bitte zuerst abschließen.'), 409
            if switching:
                imports._check_journals()
                if (imports._blocked or repairs.public().get('blocked')
                        or any(row.get('library', 'radarr') == data['library'] for row in imports._pending_imports)):
                    return jsonify(error='Bitte zuerst die offene Reparatur oder den Import dieser Instanz klären.'), 409
            try:
                store.set_settings(settings_values(updated), instance_registry=next_registry,
                                   discard_instances=discard)
            except Exception as error:
                logger.error('Settings save failed (%s)', type(error).__name__)
                return jsonify(error='Einstellungen konnten nicht gespeichert werden. Schreibzugriff auf das Konfigurationsverzeichnis prüfen.'), 500
            config, registry = updated, next_registry
            store.configure_torrent_backend(updated)
            manager.config = updated
            app.extensions['linkcheck_cross_repair'].reset()
            vault.reset()
            releases.reset()
            tag_jobs.reset()
            repairs.reconfigure(updated)
            imports.reconfigure(updated)
            nfos.reset()
            nfo_repairs.reset()
            qui.reconfigure(updated)
            if active['radarr'] != registry['active_instances']['radarr']:
                qui.load_instance()
            qui_search.reconfigure(updated)
            app.extensions['linkcheck_config'] = updated
            if invalidate or invalidate_series or switching:
                # Automation may still need the completed worker's terminal status.
                manager.state = manager.state.copy()
                manager.state.pop('series_scope', None)
                manager.state.pop('library', None)
                manager.state.pop('scheduled_instance', None)
                manager.state.update(phase='idle', detail='' if switching else 'Einstellungen geändert. Ein neuer Scan ist erforderlich.',
                                     error=None, movie_id=None, movie_title=None, current=0, total=0,
                                     bytes_done=0, bytes_total=0, cancel_requested=False, kind='scan', cancellable=True)
            return jsonify(**public_settings(config), **instances.public(registry, details=True), requires_rescan=invalidate,
                           sonarr_requires_rescan=invalidate_series)

    def test_connections(candidate, connections=None):
        from .clients import RadarrClient, create_torrent_client as QbitClient
        from .sonarr import SonarrClient
        result = {}
        services = [('radarr', RadarrClient, candidate, 'Radarr'), ('qbit', QbitClient, candidate,
                     'Qui' if candidate.torrent_backend == 'qui' else 'qBittorrent')]
        if candidate.sonarr_url or candidate.sonarr_api_key:
            services.append(('sonarr', SonarrClient, candidate, 'Sonarr'))
        if connections:
            for library, rows in connections['instances'].items():
                for index, row in enumerate(rows):
                    if row['id'] == connections['active_instances'][library] or not row[library + '_url']:
                        continue
                    targets = {**connections['active_instances'], library: row['id']}
                    profile = instances.resolve(candidate, connections, targets)
                    services.append((f'{library}_{index}', SonarrClient if library == 'sonarr' else RadarrClient,
                                     profile, library.capitalize() + ' · ' + row['name']))
        for service, client_type, profile, label in services:
            client = None
            try:
                client = client_type(profile)
                if service.startswith('sonarr'):
                    client.test()
                elif service.startswith('radarr'):
                    count = len(client.movies())
                else:
                    client.login()
                    count = len(client.torrents())
                result[service] = dict(ok=True, message='Verbunden' if service.startswith('sonarr') else f'Verbunden · {count} Einträge')
            except Exception:
                # Draft credentials and service responses must never be reflected.
                result[service] = dict(ok=False, message='Verbindung fehlgeschlagen. Adresse und Zugangsdaten prüfen.')
            finally:
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
            result[service]['service'] = label
        return result

    @app.post('/api/settings/test')
    def test_settings():
        with manager.lock:
            if manager.state['running']:
                return jsonify(error='Verbindungen können nach dem laufenden Vorgang getestet werden.'), 409
            try:
                candidate, connections = instances.draft(config, registry, request.get_json(silent=True))
            except ValueError as error:
                return jsonify(error=str(error)), 400
        return jsonify(test_connections(candidate, connections))

    @app.get('/api/history')
    def history():
        limit, offset = request.args.get('limit', '50'), request.args.get('offset', '0')
        kind = request.args.get('kind')
        library = request.args.get('library')
        if (set(request.args) - {'limit', 'offset', 'kind', 'library'} or library not in (None, 'radarr', 'sonarr')
                or not limit.isascii() or not limit.isdigit() or len(limit) > 3 or not 1 <= int(limit) <= 200
                or not offset.isascii() or not offset.isdigit() or len(offset) > 9
                or kind is not None and kind not in {'scan', 'sha', 'repair', 'import', 'qui', 'seedvault', 'release', 'tags'}):
            return jsonify(error='Ungültige History-Auswahl.'), 400
        return jsonify(store.list_history(limit=int(limit), offset=int(offset), kind=kind, library=library))

    @app.get('/api/history/<int:event_id>')
    def history_detail(event_id):
        if not 1 <= event_id <= (1 << 63) - 1:
            return jsonify(error='Ungültiger History-Eintrag.'), 400
        event = store.get_history(event_id)
        if event is None:
            return jsonify(error='History-Eintrag nicht gefunden. Er wurde möglicherweise gelöscht.'), 404
        return jsonify(event)

    @app.delete('/api/history/<int:event_id>')
    def delete_history(event_id):
        if not 1 <= event_id <= (1 << 63) - 1:
            return jsonify(error='Ungültiger History-Eintrag.'), 400
        if request.get_json(silent=True) != {}:
            return jsonify(error='Leeres JSON-Objekt erforderlich.'), 400
        if not store.delete_history(event_id):
            return jsonify(error='History-Eintrag nicht gefunden.'), 404
        return jsonify(deleted=True)

    @app.delete('/api/history')
    def clear_history():
        if request.get_json(silent=True) != {}:
            return jsonify(error='Leeres JSON-Objekt erforderlich.'), 400
        return jsonify(deleted_count=store.clear_history())

    @contextmanager
    def qui_activity(detail):
        from .clients import ClientError
        with manager.lock:
            if manager.state['running']:
                raise ClientError('Es läuft bereits ein Vorgang. Bitte dessen Abschluss abwarten.')
            previous = deepcopy(manager.state)
            manager.state = dict(running=True, phase='qui_preview', kind='qui_preview',
                                 detail=detail, error=None, cancellable=False, cancel_requested=False,
                                 current=0, total=0, bytes_done=0, bytes_total=0,
                                 movie_id=None, movie_title=None)
        try:
            yield
        finally:
            with manager.lock:
                manager.state = previous

    @app.post('/api/qui/test')
    def qui_test():
        from .clients import ClientError
        client = None
        try:
            with qui_activity('Qui-Verbindung wird geprüft.'):
                candidate = apply_settings(config, request.get_json(silent=True))
                client = QuiClient(candidate)
                instances = client.instances()
                message = 'Qui verbunden. Instanz wählen und Settings speichern.'
                try:
                    directories = client.directories()
                except ClientError:
                    directories = []
                    message += ' Für frühere Ordnerscans die Dir-Scan-Berechtigung prüfen. Für die gezielte Suche Such-Indexer auf der Tracker-Seite laden.'
                return jsonify(ok=True, message=message, instances=instances, directories=directories)
        except ValueError as error:
            return jsonify(error=str(error)), 400
        except ClientError as error:
            return jsonify(error=str(error)), 409
        except Exception as error:
            logger.warning('Qui connection test failed (%s)', type(error).__name__)
            return jsonify(error='Qui-Verbindung konnte nicht geprüft werden.'), 502
        finally:
            if client:
                client.close()

    @app.get('/api/qui/preview/<int:movie_id>')
    def qui_preview(movie_id):
        from .clients import ClientError
        try:
            with qui_activity('Filmordner und Qui-Einstellungen werden geprüft.'):
                return jsonify(qui.preview(movie_id))
        except ClientError as error:
            return jsonify(error=str(error)), 409
        except Exception as error:
            logger.warning('Qui preview failed (%s)', type(error).__name__)
            return jsonify(error='Qui-Vorschau konnte nicht erstellt werden.'), 502

    @app.post('/api/qui/scan')
    def qui_scan():
        from .clients import ClientError
        data = request.get_json(silent=True)
        if (not isinstance(data, dict) or set(data) != {'movie_id', 'preview_id'}
                or type(data.get('movie_id')) is not int or not 1 <= data['movie_id'] <= 999999999999
                or not isinstance(data.get('preview_id'), str) or not 1 <= len(data['preview_id']) <= 128):
            return jsonify(error='Film und bestätigte Qui-Vorschau erforderlich.'), 400
        try:
            return jsonify(started=True, **qui.start(data['movie_id'], data['preview_id'])), 202
        except ClientError as error:
            return jsonify(error=str(error)), 409
        except Exception as error:
            logger.warning('Qui submission failed (%s)', type(error).__name__)
            return jsonify(error='Qui-Auftrag konnte nicht sicher angelegt werden. Status prüfen.'), 502

    @app.post('/api/qui/dismiss')
    def qui_dismiss():
        from .clients import ClientError
        data = request.get_json(silent=True)
        if (not isinstance(data, dict) or set(data) != {'job_id'}
                or not isinstance(data.get('job_id'), str) or not 1 <= len(data['job_id']) <= 128):
            return jsonify(error='Gültige Qui-Auftragskennung erforderlich.'), 400
        try:
            return jsonify(qui.dismiss(data['job_id']))
        except ClientError as error:
            return jsonify(error=str(error)), 409

    def qui_token(value):
        return (isinstance(value, str) and 1 <= len(value) <= 128
                and all(char.isascii() and (char.isalnum() or char in '-_') for char in value))

    def search_response(action, *, code=200):
        from .clients import ClientError
        try:
            return jsonify(action()), code
        except PermissionError as error:
            return jsonify(error=str(error)), 403
        except KeyError:
            return jsonify(error='Film oder Suchtreffer nicht mehr vorhanden. Bitte erneut suchen.'), 404
        except ValueError:
            return jsonify(error='Ungültige Suchauswahl oder Indexer-Zuordnung.'), 400
        except ClientError as error:
            return jsonify(error=str(error)), 409
        except Exception as error:
            logger.warning('Scoped Qui search failed (%s)', type(error).__name__)
            return jsonify(error='Die gezielte Qui-Suche konnte nicht abgeschlossen werden. Status und Verbindung prüfen.'), 502

    @app.get('/api/qui/search/indexers')
    def qui_search_indexers():
        return search_response(qui_search.indexers)

    @app.post('/api/qui/search/mappings')
    def qui_search_mappings():
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {'mappings'} or not isinstance(data['mappings'], dict):
            return jsonify(error='Eine ausdrückliche Tracker-/Indexer-Zuordnung angeben.'), 400
        return search_response(lambda: qui_search.save_mappings(data['mappings']))

    @app.post('/api/qui/search/preview')
    def qui_search_preview():
        from .clients import ClientError
        from .qui_batch import validate_batch_movie_ids
        data = request.get_json(silent=True)
        series_options = {'series_scope', 'episode_only', 'packs_only'}
        if (not isinstance(data, dict) or set(data) - series_options - {'library', 'retry_job_id'} != {'movie_ids', 'tracker_ids'}
                or data.get('library', 'radarr') not in ('radarr', 'sonarr')
                or (data.get('library') != 'sonarr' and series_options.intersection(data))):
            return jsonify(error='Dateien und Such-Tracker ausdrücklich auswählen.'), 400
        trackers = data['tracker_ids']
        if (not isinstance(trackers, list) or not 1 <= len(trackers) <= 5000
                or any(not isinstance(value, str) or not 1 <= len(value) <= 253
                       or any(ord(char) < 32 or ord(char) == 127 for char in value) for value in trackers)
                or len(set(trackers)) != len(trackers)):
            return jsonify(error='Mindestens einen eindeutigen Such-Tracker auswählen.'), 400
        try:
            validate_batch_movie_ids(data['movie_ids'])
            options = {}
            if 'retry_job_id' in data:
                identity = data['retry_job_id']
                if not isinstance(identity, str) or not 1 <= len(identity) <= 128:
                    raise ClientError('Ungültiger Suchauftrag für die Wiederholung.')
                options['retry_job_id'] = identity
            if data.get('library') == 'sonarr':
                options['library'] = 'sonarr'
                if 'series_scope' in data:
                    options['series_scope'] = validate_series_scope(data['series_scope'])
                if 'episode_only' in data:
                    if type(data['episode_only']) is not bool or (data['episode_only'] and
                            (len(data['movie_ids']) != 1 or 'series_scope' in data)):
                        raise ClientError('Für eine Einzelfolge genau eine Datei ohne Serien- oder Staffelauswahl angeben.')
                    options['episode_only'] = data['episode_only']
                if 'packs_only' in data:
                    if type(data['packs_only']) is not bool:
                        raise ClientError('Für „Nur Staffelpacks“ wird ein Wahrheitswert benötigt.')
                    episode_only = options.get('episode_only', len(data['movie_ids']) == 1 and 'series_scope' not in options)
                    if data['packs_only'] and episode_only:
                        raise ClientError('„Nur Staffelpacks“ ist bei einer Einzelfolgensuche nicht verfügbar.')
                    options['packs_only'] = data['packs_only']
        except ClientError as error:
            return jsonify(error=str(error)), 400
        return search_response(lambda: qui_search.preview(data['movie_ids'], trackers, **options))

    @app.post('/api/qui/search/start')
    def qui_search_start():
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {'preview_id'} or not qui_token(data['preview_id']):
            return jsonify(error='Eine gültige Vorschau für die gezielte Suche auswählen.'), 400
        return search_response(lambda: qui_search.start(data['preview_id']), code=202)

    @app.get('/api/qui/search')
    def qui_search_status():
        return search_response(qui_search.status)

    @app.post('/api/qui/search/stop')
    def qui_search_stop():
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {'job_id'} or not qui_token(data['job_id']):
            return jsonify(error='Den laufenden Suchauftrag auswählen.'), 400
        return search_response(lambda: qui_search.stop(data['job_id']))

    @app.post('/api/qui/search/srrdb')
    def qui_search_srrdb():
        from .clients import ClientError
        from .history import sanitize_candidate_verification
        from .srrdb import corrected_release, lookup_nfos

        data = request.get_json(silent=True)
        keys = set(data) - {'release'} if isinstance(data, dict) else set()
        current = (keys == {'job_id', 'candidate_id'} and qui_token(data['job_id'])
                   and qui_token(data['candidate_id']))
        archived = (keys == {'history_id', 'position'} and type(data['history_id']) is int
                    and 1 <= data['history_id'] < 1 << 63 and type(data['position']) is int
                    and 0 <= data['position'] < 100)
        if (request.args or not (current or archived)
                or 'release' in data and (not isinstance(data['release'], str) or not 1 <= len(data['release']) <= 255)):
            return jsonify(error='Genau einen Suchtreffer für die srrDB-Abfrage auswählen.'), 400

        def lookup():
            # Only an existing conflict can be queried. A manual correction
            # is used for this request only and never changes the search job.
            if current:
                job = qui_search.status()
                if job.get('job_id') != data['job_id']:
                    raise KeyError
                matches = [row for movie in job.get('movies', []) for row in movie.get('candidates', [])
                           if row.get('id') == data['candidate_id']]
                if len(matches) != 1:
                    raise KeyError
                candidate = matches[0]
            else:
                event = store.get_history(data['history_id'])
                if not event or event.get('kind') != 'qui':
                    raise KeyError
                rows = event.get('details', {}).get('qui_search_result', {}).get('candidates', [])
                if not isinstance(rows, list) or data['position'] >= len(rows):
                    raise KeyError
                candidate = rows[data['position']]
            verification = sanitize_candidate_verification(candidate.get('verification'))
            if not verification or not verification.get('nfo_conflict'):
                raise ClientError('Die srrDB-Abfrage ist nur für Treffer mit NFO-Konflikt verfügbar.')
            name = verification.get('srrdb_release') or candidate.get('title')
            if 'release' in data:
                name = corrected_release(name, data['release'])
            return lookup_nfos(name)

        return search_response(lookup)

    @app.post('/api/qui/search/srrdb/replace')
    def qui_search_replace_nfo():
        from .srrdb import valid_download

        data = request.get_json(silent=True)
        if (request.args or not isinstance(data, dict)
                or set(data) != {'job_id', 'candidate_id', 'release', 'filename', 'size', 'crc'}
                or not qui_token(data['job_id']) or not qui_token(data['candidate_id'])
                or not isinstance(data['release'], str) or not 1 <= len(data['release']) <= 255
                or not valid_download(data['filename'], data['size'], data['crc'])):
            return jsonify(error='Eine gültige srrDB-NFO und einen aktuellen Radarr-Treffer auswählen.'), 400
        return search_response(lambda: qui_search.replace_nfo(**data), code=202)

    @app.post('/api/qui/search/import')
    def qui_search_import():
        from .clients import ClientError
        data = request.get_json(silent=True)
        fields = {'job_id', 'candidate_id', 'save_path', 'category', 'tags'}
        def clean(value, maximum, empty=False):
            return (isinstance(value, str) and (empty or bool(value.strip())) and len(value) <= maximum
                    and not any(ord(char) < 32 or ord(char) == 127 for char in value))
        if (not isinstance(data, dict) or set(data) != fields
                or not qui_token(data['job_id']) or not qui_token(data['candidate_id'])
                or not clean(data['save_path'], 4096) or not clean(data['category'], 255, empty=True)
                or not isinstance(data['tags'], list) or len(data['tags']) > 100
                or any(not clean(tag, 128) or ',' in tag for tag in data['tags'])
                or len(set(data['tags'])) != len(data['tags'])):
            return jsonify(error='Suchtreffer, Kategorie, Tags und ausdrücklichen Zielpfad angeben.'), 400
        def prepare():
            with manager.lock:
                imports._check_enabled()
                connection = config
            selection = qui_search.candidate_torrent(data['job_id'], data['candidate_id'])
            movie_id, torrent_bytes = selection[:2]
            scope = {}
            if len(selection) > 2:
                if selection[2] != 'sonarr' or len(selection) not in (3, 4):
                    raise ClientError('Unbekannter Importbereich.')
                scope['library'] = 'sonarr'
                if len(selection) == 4:
                    scope['series_scope'] = validate_series_scope(selection[3])
            with manager.lock:
                if config is not connection:
                    raise ClientError('Die Verbindung wurde geändert. Suchtreffer und Importoptionen erneut prüfen.')
                if not imports.start_plan(movie_id, torrent_bytes, data['save_path'], data['category'], data['tags'], **scope):
                    raise ClientError('Es läuft bereits ein Vorgang. Bitte dessen Abschluss abwarten.')
            return dict(started=True)
        return search_response(prepare, code=202)

    @app.post('/api/qui/search/auto-import')
    def qui_search_auto_import():
        data = request.get_json(silent=True)
        fields = {'job_id', 'category', 'tags', 'connection_id'}
        def clean(value, maximum):
            return (isinstance(value, str) and bool(value.strip()) and len(value) <= maximum
                    and not any(ord(char) < 32 or ord(char) == 127 for char in value))
        if (not isinstance(data, dict) or set(data) != fields
                or not qui_token(data['job_id']) or not clean(data['category'], 255)
                or not isinstance(data['connection_id'], str) or len(data['connection_id']) != 64
                or any(char not in '0123456789abcdef' for char in data['connection_id'])
                or not isinstance(data['tags'], list) or len(data['tags']) > 100
                or any(not clean(tag, 128) or ',' in tag for tag in data['tags'])
                or len(set(data['tags'])) != len(data['tags'])):
            return jsonify(error='Aktuelle Suche, Kategorie, Tags und Torrent-Verbindung angeben.'), 400
        return search_response(lambda: qui_search.configure_auto_import(
            data['job_id'], data['category'], data['tags'], data['connection_id']), code=202)

    @app.post('/api/qui/batch/preview')
    def qui_batch_preview():
        from .clients import ClientError
        from .qui_batch import validate_batch_movie_ids
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) not in ({'movie_ids'}, {'batch_id'}):
            return jsonify(error='Eine ausdrückliche Filmauswahl oder die bestehende Warteschlangenkennung ist erforderlich.'), 400
        if 'batch_id' in data:
            if not qui_token(data['batch_id']):
                return jsonify(error='Gültige Warteschlangenkennung erforderlich.'), 400
        else:
            try:
                validate_batch_movie_ids(data['movie_ids'])
            except ClientError as error:
                return jsonify(error=str(error)), 400
        try:
            with qui_activity('Filmdateien und Qui-Einstellungen für die Sammelprüfung werden gelesen.'):
                if 'batch_id' in data:
                    return jsonify(qui.preview_batch(data['batch_id']))
                return jsonify(qui.preview_batch(movie_ids=data['movie_ids']))
        except ClientError as error:
            return jsonify(error=str(error)), 409
        except Exception as error:
            logger.warning('Qui batch preview failed (%s)', type(error).__name__)
            return jsonify(error='Die Cross-Seed-Sammelprüfung konnte nicht vorbereitet werden.'), 502

    @app.post('/api/qui/batch/start')
    def qui_batch_start():
        from .clients import ClientError
        data = request.get_json(silent=True)
        if (not isinstance(data, dict) or set(data) != {'preview_id'}
                or not qui_token(data['preview_id'])):
            return jsonify(error='Eine gültige Vorschau für die Sammelprüfung auswählen.'), 400
        try:
            return jsonify(started=True, **qui.start_batch(data['preview_id'])), 202
        except ClientError as error:
            return jsonify(error=str(error)), 409
        except Exception as error:
            logger.warning('Qui batch start failed (%s)', type(error).__name__)
            return jsonify(error='Die Warteschlange konnte nicht sicher gestartet werden. Status neu laden.'), 502

    @app.post('/api/qui/batch/resume')
    def qui_batch_resume():
        from .clients import ClientError
        data = request.get_json(silent=True)
        if (not isinstance(data, dict) or set(data) != {'batch_id', 'preview_id'}
                or not qui_token(data['batch_id']) or not qui_token(data['preview_id'])):
            return jsonify(error='Gültige Warteschlange und neue Vorschau auswählen.'), 400
        try:
            return jsonify(started=True, **qui.continue_batch(data['batch_id'], data['preview_id'])), 202
        except ClientError as error:
            return jsonify(error=str(error)), 409
        except Exception as error:
            logger.warning('Qui batch resume failed (%s)', type(error).__name__)
            return jsonify(error='Die Warteschlange konnte nicht sicher fortgesetzt werden. Status neu laden.'), 502

    @app.post('/api/qui/batch/stop')
    def qui_batch_stop():
        from .clients import ClientError
        data = request.get_json(silent=True)
        if (not isinstance(data, dict) or set(data) != {'batch_id'}
                or not qui_token(data['batch_id'])):
            return jsonify(error='Eine gültige Warteschlange auswählen.'), 400
        try:
            return jsonify(qui.stop_batch(data['batch_id']))
        except ClientError as error:
            return jsonify(error=str(error)), 409
        except Exception as error:
            logger.warning('Qui batch stop failed (%s)', type(error).__name__)
            return jsonify(error='Der Warteschlangen-Stopp konnte nicht gespeichert werden. Status neu laden.'), 502

    @app.get('/api/torrent-import/options')
    def import_options():
        from .clients import ClientError
        try:
            options = imports.options()
            with manager.lock:
                options['tag_rules'] = {key: library_tags.rules(manager, key) for key in instances.FIELDS}
            return jsonify(options)
        except PermissionError as error:
            return jsonify(error=str(error)), 403
        except ClientError as error:
            return jsonify(error=str(error)), 409

    @app.put('/api/torrent-import/preferences')
    def import_preferences():
        from .clients import ClientError
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {'category', 'connection_id'}:
            return jsonify(error='Kategorie und aktuelle Torrent-Verbindung angeben.'), 400
        try:
            return jsonify(imports.save_preferences(data['category'], data['connection_id']))
        except ValueError as error:
            return jsonify(error=str(error)), 400
        except PermissionError as error:
            return jsonify(error=str(error)), 403
        except ClientError as error:
            return jsonify(error=str(error)), 409
        except Exception as error:
            logger.warning('Import preferences could not be saved (%s)', type(error).__name__)
            return jsonify(error='Importkategorie konnte nicht gespeichert werden. Bitte erneut versuchen.'), 502

    @app.post('/api/torrent-import/path')
    def import_path():
        from .clients import ClientError
        from .torrent_meta import parse_torrent
        upload = request.mimetype == 'multipart/form-data'
        data = request.form if upload else request.get_json(silent=True)
        fields = {'category', 'connection_id'} if upload else {'category', 'connection_id', 'job_id', 'candidate_id'}
        if (not isinstance(data, dict) or set(data) != fields
                or upload and (any(len(data.getlist(key)) != 1 for key in data)
                               or set(request.files) != {'torrent'} or len(request.files.getlist('torrent')) != 1)):
            return jsonify(error='Kategorie, Verbindung und einen Suchtreffer oder eine .torrent-Datei angeben.'), 400
        category, connection_id = data['category'], data['connection_id']
        if (not isinstance(category, str) or len(category) > 255
                or any(ord(char) < 32 or ord(char) == 127 for char in category)
                or not isinstance(connection_id, str) or len(connection_id) != 64
                or any(char not in '0123456789abcdef' for char in connection_id)
                or not upload and (not qui_token(data['job_id']) or not qui_token(data['candidate_id']))):
            return jsonify(error='Kategorie, Verbindung oder Suchtrefferkennung ist ungültig.'), 400
        try:
            with manager.lock:
                imports._check_enabled()
                connection = config
                if not hmac.compare_digest(connection_id, imports._preference_connection(connection)):
                    raise ClientError('Torrent-Verbindung wurde geändert. Importoptionen neu laden.')
            if upload:
                uploaded = request.files['torrent']
                if not (uploaded.filename or '').lower().endswith('.torrent'):
                    return jsonify(error='Eine Datei mit der Endung .torrent auswählen.'), 400
                torrent_bytes = uploaded.read(16 * 1024 * 1024 + 1)
                if len(torrent_bytes) > 16 * 1024 * 1024:
                    return too_large(None)
                metadata = parse_torrent(torrent_bytes)
                result = imports.path_suggestion(category, connection_id, hosts=metadata['tracker_domains'])
            else:
                with qui_search.candidate_path_context(data['job_id'], data['candidate_id']) as groups:
                    result = imports.path_suggestion(category, connection_id, groups=groups)
            with manager.lock:
                if config is not connection:
                    raise ClientError('Die Verbindung wurde geändert. Importoptionen erneut laden.')
                return jsonify(result)
        except PermissionError as error:
            return jsonify(error=str(error)), 403
        except ValueError:
            return jsonify(error='Kategorie, Verbindung oder Torrent-Metadaten sind ungültig.'), 400
        except ClientError as error:
            return jsonify(error=str(error)), 409
        except Exception as error:
            logger.warning('Import path suggestion failed (%s)', type(error).__name__)
            return jsonify(error='Der Zielpfad konnte nicht aus den aktuellen Optionen ermittelt werden. Bitte manuell angeben.'), 502

    @app.post('/api/torrent-import/plan')
    def import_plan():
        from .clients import ClientError
        form = request.form
        library = form.get('library', 'radarr')
        scoped = 'series_scope' in form
        selector = 'series_scope' if scoped else 'movie_id'
        if (set(form) - {'library'} != {selector, 'category', 'tags', 'save_path'}
                or library not in ('radarr', 'sonarr')
                or scoped and library != 'sonarr'
                or any(len(form.getlist(key)) != 1 for key in form)
                or set(request.files) != {'torrent'} or len(request.files.getlist('torrent')) != 1):
            return jsonify(error='Auswahl, .torrent-Datei, Kategorie, Tags und Zielpfad vollständig angeben.'), 400
        options = {'library': library} if library == 'sonarr' else {}
        if scoped:
            try:
                if len(form['series_scope']) > 256:
                    raise ValueError()
                options['series_scope'] = validate_series_scope(json.loads(form['series_scope']))
            except (TypeError, ValueError, ClientError):
                return jsonify(error='Ungültige Serie oder Staffel.'), 400
        try:
            tags = json.loads(form['tags'])
        except (ValueError, TypeError):
            tags = None
        def clean(value, maximum, empty=False):
            return (isinstance(value, str) and (empty or bool(value.strip())) and len(value) <= maximum
                    and not any(ord(char) < 32 or ord(char) == 127 for char in value))
        if (not scoped and (not form['movie_id'].isascii() or not form['movie_id'].isdigit()
                or len(form['movie_id']) > 12 or int(form['movie_id']) <= 0)
                or not clean(form['category'], 255, empty=True) or not clean(form['save_path'], 4096)
                or not isinstance(tags, list) or len(tags) > 100
                or any(not clean(tag, 128) or ',' in tag for tag in tags)
                or len(set(tags)) != len(tags)):
            return jsonify(error='Film, Kategorie, Tags oder Zielpfad sind ungültig. Den Zielpfad ausdrücklich auswählen.'), 400
        uploaded = request.files['torrent']
        if not (uploaded.filename or '').lower().endswith('.torrent'):
            return jsonify(error='Eine Datei mit der Endung .torrent auswählen.'), 400
        torrent_bytes = uploaded.read(16 * 1024 * 1024 + 1)
        if len(torrent_bytes) > 16 * 1024 * 1024:
            return too_large(None)
        if not torrent_bytes:
            return jsonify(error='Die .torrent-Datei ist leer.'), 400
        if not config.public()['sonarr_configured' if library == 'sonarr' else 'configured']:
            return jsonify(error='Konfiguration unvollständig. Einstellungen prüfen.'), 400
        try:
            movie_id = None if scoped else int(form['movie_id'])
            if not imports.start_plan(movie_id, torrent_bytes, form['save_path'], form['category'], tags, **options):
                return jsonify(error='Es läuft bereits ein Scan, eine Reparatur oder ein Import.'), 409
        except PermissionError as error:
            return jsonify(error=str(error)), 403
        except KeyError:
            return jsonify(error='Film nicht in der Auswertung gefunden.'), 404
        except ClientError as error:
            return jsonify(error=str(error)), 409
        return jsonify(started=True), 202

    @app.post('/api/torrent-import/apply')
    def import_apply():
        from .clients import ClientError
        data = request.get_json(silent=True)
        if (not isinstance(data, dict) or set(data) != {'plan_id'}
                or not isinstance(data.get('plan_id'), str) or not 1 <= len(data['plan_id']) <= 128):
            return jsonify(error='Einen geprüften Importplan auswählen.'), 400
        try:
            if not imports.start_apply(data['plan_id']):
                return jsonify(error='Es läuft bereits ein Scan, eine Reparatur oder ein Import.'), 409
        except PermissionError as error:
            return jsonify(error=str(error)), 403
        except ClientError as error:
            return jsonify(error=str(error)), 409
        return jsonify(started=True), 202

    @app.post('/api/torrent-import/recover')
    def import_recover():
        from .clients import ClientError
        data = request.get_json(silent=True)
        if (not isinstance(data, dict) or set(data) != {'journal_id'}
                or not isinstance(data.get('journal_id'), str) or len(data['journal_id']) != 32
                or any(char not in '0123456789abcdef' for char in data['journal_id'])):
            return jsonify(error='Ein gültiges offenes Importjournal auswählen.'), 400
        try:
            if not imports.start_recovery(data['journal_id']):
                return jsonify(error='Es läuft bereits ein Scan, eine Reparatur oder ein Import.'), 409
        except PermissionError as error:
            return jsonify(error=str(error)), 403
        except KeyError:
            return jsonify(error='Dieser offene Import wurde nicht gefunden oder bereits geklärt.'), 404
        except ClientError as error:
            return jsonify(error=str(error)), 409
        return jsonify(started=True), 202

    @app.post('/api/sonarr/nfo/plan', defaults={'apply': False, 'to_library': False})
    @app.post('/api/sonarr/nfo/apply', defaults={'apply': True, 'to_library': False})
    @app.post('/api/nfo/plan', defaults={'apply': False, 'to_library': True})
    @app.post('/api/nfo/apply', defaults={'apply': True, 'to_library': True})
    def nfo_operation(apply, to_library):
        from .clients import ClientError
        data = request.get_json(silent=True)
        if apply:
            if (not isinstance(data, dict) or set(data) != {'plan_id'} or not isinstance(data['plan_id'], str)
                    or not 1 <= len(data['plan_id']) <= 128):
                return jsonify(error='Einen geprüften NFO-Plan auswählen.'), 400
        else:
            ids = data.get('tracker_ids') if isinstance(data, dict) else None
            if (not isinstance(ids, list) or not 1 <= len(ids) <= 1000
                    or any(not isinstance(key, str) or not 1 <= len(key) <= 256 for key in ids)
                    or len(ids) != len(set(ids))):
                return jsonify(error='Bitte mindestens einen Tracker für die NFO-Prüfung auswählen.'), 400
            if to_library:
                library = data.get('library')
                key = 'series_id' if library == 'sonarr' else 'movie_id'
                if library not in ('radarr', 'sonarr') or set(data) != {'library', key, 'tracker_ids'}:
                    return jsonify(error='Genau einen Radarr-Film oder eine Sonarr-Serie auswählen.'), 400
            else:
                key = 'series_id'
                if set(data) - {key} != {'tracker_ids'}:
                    return jsonify(error='Nur Tracker und optional eine Sonarr-Serie auswählen.'), 400
            if key in data and (type(data[key]) is not int or not 1 <= data[key] <= 2147483647):
                return jsonify(error='Bitte eine gültige Film- oder Serienkennung auswählen.'), 400
        try:
            operation = nfo_repairs if to_library else nfos
            if not operation.start(**data):
                return jsonify(error='Es läuft bereits ein Vorgang.'), 409
        except PermissionError as error:
            return jsonify(error=str(error)), 403
        except ClientError as error:
            return jsonify(error=str(error)), 409
        return jsonify(started=True), 202

    @app.post('/api/repair/plan')
    def repair_plan():
        from .clients import ClientError
        data = request.get_json(silent=True)
        scoped = isinstance(data, dict) and 'series_scope' in data
        selector = 'series_scope' if scoped else 'movie_id'
        if (not isinstance(data, dict) or set(data) - {'library'} != {selector, 'tracker_id'}
                or data.get('library', 'radarr') not in ('radarr', 'sonarr')
                or scoped and data.get('library') != 'sonarr'
                or not scoped and (type(data.get('movie_id')) is not int or data['movie_id'] <= 0)
                or not isinstance(data.get('tracker_id'), str) or not 1 <= len(data['tracker_id']) <= 253):
            return jsonify(error='Eine Datei, Serie oder Staffel und einen Tracker für die Reparatur auswählen.'), 400
        library = data.get('library', 'radarr')
        try:
            options = dict(series_scope=validate_series_scope(data['series_scope'])) if scoped else {}
        except ClientError as error:
            return jsonify(error=str(error)), 400
        if not config.public()['sonarr_configured' if library == 'sonarr' else 'configured']:
            return jsonify(error='Konfiguration unvollständig. Einstellungen prüfen.'), 400
        try:
            if not repairs.start_plan(data.get('movie_id'), data['tracker_id'], library=library, **options):
                return jsonify(error='Es läuft bereits ein Scan oder eine Reparatur.'), 409
        except PermissionError as error:
            return jsonify(error=str(error)), 403
        except KeyError:
            return jsonify(error='Auswahl oder Tracker nicht in der Auswertung gefunden.'), 404
        except ClientError as error:
            return jsonify(error=str(error)), 409
        return jsonify(started=True), 202

    @app.post('/api/repair/apply')
    def repair_apply():
        from .clients import ClientError
        data = request.get_json(silent=True)
        if (not isinstance(data, dict) or set(data) != {'plan_id'}
                or not isinstance(data.get('plan_id'), str) or not 1 <= len(data['plan_id']) <= 128):
            return jsonify(error='Einen geprüften Reparaturplan auswählen.'), 400
        try:
            if not repairs.start_apply(data['plan_id']):
                return jsonify(error='Es läuft bereits ein Scan oder eine Reparatur.'), 409
        except PermissionError as error:
            return jsonify(error=str(error)), 403
        except ClientError as error:
            return jsonify(error=str(error)), 409
        return jsonify(started=True), 202

    @app.post('/api/scan/single')
    def single_scan():
        data = request.get_json(silent=True)
        if (not isinstance(data, dict) or set(data) != {'library', 'id'}
                or data['library'] not in ('radarr', 'sonarr') or type(data['id']) is not int or data['id'] <= 0):
            return jsonify(error='Für den Einzelscan einen Film oder eine Serie auswählen.'), 400
        if data['library'] == 'sonarr':
            return launch_scan('sonarr', series_scope={'series_id': data['id']})
        return launch_scan('radarr', movie_id=data['id'])

    @app.post('/api/scan')
    def start_scan():
        data = request.get_json(silent=True)
        if (not isinstance(data, dict) or set(data) - {'deep', 'movie_id', 'library', 'series_scope'}
                or data.get('library', 'radarr') not in ('radarr', 'sonarr')):
            return jsonify(error='Ungültige Scan-Einstellungen.'), 400
        if not isinstance(data.get('deep', False), bool):
            return jsonify(error='deep muss true oder false sein.'), 400
        movie_id = data.get('movie_id')
        if 'movie_id' in data and (type(movie_id) is not int or movie_id <= 0 or data.get('deep') is not True):
            return jsonify(error='Eine Einzelprüfung benötigt deep=true und eine positive ganzzahlige movie_id.'), 400
        library = data.get('library', 'radarr')
        if 'series_scope' in data and data['series_scope'] is None:
            return jsonify(error='Eine Sonarr-Serie oder Staffel auswählen.'), 400
        if 'series_scope' in data and data.get('deep') is not True:
            return jsonify(error='Für die Serien- oder Staffelprüfung Sonarr und SHA ohne Einzeldatei auswählen.'), 400
        return launch_scan(library, data.get('deep', False), movie_id, data.get('series_scope'))

    def launch_scan(library, deep=False, movie_id=None, series_scope=None):
        from .clients import ClientError
        if not config.public()['sonarr_configured' if library == 'sonarr' else 'configured']:
            return jsonify(error='Konfiguration unvollständig. Einstellungen prüfen.'), 400
        try:
            if not manager.start(deep, movie_id=movie_id, library=library, series_scope=series_scope):
                return jsonify(error='Es läuft bereits ein Scan.'), 409
        except ClientError as error:
            return jsonify(error=str(error)), 400
        except KeyError:
            if library == 'sonarr':
                return jsonify(error='Keine Episodendateien in der Auswahl gefunden. Zuerst Sonarr normal scannen.'), 404
            return jsonify(error='Film nicht in der gespeicherten Auswertung gefunden. Zuerst normal scannen.'), 404
        return jsonify(started=True), 202

    @app.post('/api/scan/cancel')
    def cancel_scan():
        with manager.lock:
            if manager.status().get('kind') == 'qui_search':
                return search_response(lambda: qui_search.stop(qui_search.status().get('job_id')))
            manager.stop()
            return jsonify(cancel_requested=manager.status()['cancel_requested'])

    @app.put('/api/preferences')
    def preferences():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error='Ungültige Einstellungen.'), 400
        selected, mode = data.get('selected_trackers'), data.get('missing_mode')
        if not isinstance(selected, list) or len(selected) > 5000 or any(not isinstance(item, str) for item in selected):
            return jsonify(error='Tracker-Auswahl ungültig.'), 400
        if mode not in ('any', 'all'):
            return jsonify(error='Fehlend-Filter ungültig.'), 400
        with store.lock:
            store.set_preferences(selected, mode)
            saved = store.preferences()
            saved['sonarr_open_count'] = (store.sonarr_open_count(store.list_trackers(), saved)
                                          if config.public()['sonarr_configured'] else None)
        return jsonify(saved)

    @app.patch('/api/trackers/<path:tracker_id>')
    def tracker(tracker_id):
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not data or set(data) - {'name', 'ignored'}:
            return jsonify(error='Ungültige Tracker-Einstellung.'), 400
        if 'ignored' in data and not isinstance(data['ignored'], bool):
            return jsonify(error='ignored muss true oder false sein.'), 400
        if 'name' in data and (not isinstance(data['name'], str) or not data['name'].strip() or len(data['name']) > 120):
            return jsonify(error='Anzeigename muss 1 bis 120 Zeichen enthalten.'), 400
        if config.torrent_backend == 'qui' and 'name' in data:
            return jsonify(error='Namen und Gruppen werden in Qui verwaltet.'), 409
        try:
            with manager.lock:
                if manager.state['running']:
                    return jsonify(error='Tracker können erst nach dem laufenden Scan geändert werden.'), 409
                store.update_tracker(tracker_id, data.get('ignored'), data.get('name', '').strip() or None)
        except KeyError:
            return jsonify(error='Tracker nicht gefunden.'), 404
        return jsonify(trackers=store.list_trackers(), preferences=store.preferences())

    @app.post('/api/trackers/merge')
    def merge_trackers():
        if config.torrent_backend == 'qui':
            return jsonify(error='Namen und Gruppen werden in Qui verwaltet.'), 409
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {'target_id', 'source_ids'}:
            return jsonify(error='Ziel-Tracker und zugehörige Tracker auswählen.'), 400
        target, sources = data['target_id'], data['source_ids']
        if not isinstance(target, str) or not target or not isinstance(sources, list) or not 1 <= len(sources) <= 5000 or any(
                not isinstance(item, str) or not item for item in sources):
            return jsonify(error='Tracker-Auswahl ungültig.'), 400
        try:
            with manager.lock:
                if manager.state['running']:
                    return jsonify(error='Tracker können erst nach dem laufenden Scan zusammengefasst werden.'), 409
                store.merge_trackers(target, sources)
        except KeyError:
            return jsonify(error='Ein ausgewählter Tracker ist nicht mehr verfügbar. Liste neu laden.'), 404
        except ValueError:
            return jsonify(error='Unterschiedliche, aktive Tracker zum Zusammenfassen auswählen.'), 400
        return jsonify(trackers=store.list_trackers(), preferences=store.preferences())

    @app.post('/api/trackers/<path:tracker_id>/split')
    def split_tracker(tracker_id):
        if config.torrent_backend == 'qui':
            return jsonify(error='Namen und Gruppen werden in Qui verwaltet.'), 409
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or data:
            return jsonify(error='Leeres JSON-Objekt erforderlich.'), 400
        try:
            with manager.lock:
                if manager.state['running']:
                    return jsonify(error='Tracker können erst nach dem laufenden Scan getrennt werden.'), 409
                store.split_tracker(tracker_id)
        except KeyError:
            return jsonify(error='Tracker nicht gefunden.'), 404
        except ValueError:
            return jsonify(error='Dieser Tracker enthält keine zusammengefassten Adressen.'), 400
        return jsonify(trackers=store.list_trackers(), preferences=store.preferences())

    @app.post('/api/trackers/qui-sync')
    def sync_qui_tracker_metadata():
        from .clients import ClientError, create_torrent_client
        from .tracker_sources import sync_qui_trackers
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or data:
            return jsonify(error='Leeres JSON-Objekt erforderlich.'), 400
        client = None
        try:
            with qui_activity('Tracker-Namen, Gruppen und Icons werden aus Qui gelesen.'):
                if config.torrent_backend != 'qui':
                    return jsonify(error='Zuerst Qui als Verbindung auswählen und speichern.'), 409
                client = create_torrent_client(config)
                client.login()
                sync_qui_trackers(client, store)
                return jsonify(trackers=store.list_trackers(), preferences=store.preferences())
        except ClientError as error:
            return jsonify(error=str(error)), 409
        finally:
            if client is not None:
                client.close()

    @app.get('/api/tracker-icons/<path:tracker_id>')
    def tracker_icon(tracker_id):
        image = store.tracker_icon(tracker_id)
        if image is None:
            return Response(status=404)
        return Response(image, mimetype='image/png')

    @app.post('/api/connections/test')
    def connections():
        with manager.lock:
            current = config
        return jsonify(test_connections(current))

    @app.get('/api/sonarr/posters/<int:movie_id>', defaults={'library': 'sonarr'})
    @app.get('/api/posters/<int:movie_id>', defaults={'library': 'radarr'})
    def poster(movie_id, library):
        from .clients import RadarrClient
        from .sonarr import SonarrClient
        with manager.lock:
            current = config
            revision = request.args.get('instance')
            if ((revision is not None or len(registry['instances'][library]) > 1)
                    and revision != registry['revision']):
                return '', 404
            if not store.has_poster(library, movie_id):
                return '', 404
        client = None
        try:
            client = SonarrClient(current) if library == 'sonarr' else RadarrClient(current)
            data, mime = client.poster(movie_id)
            if mime.split(';')[0] not in ('image/jpeg', 'image/png', 'image/webp') or len(data) > 10 * 1024 * 1024:
                return '', 404
            return Response(data, mimetype=mime, headers={'Cache-Control': 'private, max-age=3600'})
        except Exception:
            return '', 404
        finally:
            if client is not None:
                client.close()

    return app
