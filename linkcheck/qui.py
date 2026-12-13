"""Qui v1.37.0 Directory Scan API; one explicit webhook, otherwise GET only.

No settings, cancellation, reset, retry or qBittorrent mutation endpoints are
called. A webhook delegates matching and additions to Qui's existing settings.
"""

import json
import math
from pathlib import PurePosixPath, PureWindowsPath
import re
import time

import requests

from .clients import ClientError
from .config import optional_instance_id, service_url


ACTIVE_STATUSES = frozenset({'queued', 'scanning', 'searching', 'injecting'})
TERMINAL_STATUSES = frozenset({'success', 'failed', 'canceled'})
MAX_JSON_BYTES = 4 * 1024 * 1024
_SECRETS = ('qui_api_key', 'radarr_api_key', 'sonarr_api_key', 'qbit_password', 'app_password')


class QuiError(ClientError):
    def __init__(self, message, *, uncertain=False):
        super().__init__(message)
        self.uncertain = bool(uncertain)


def _id(value):
    if type(value) is not int or not 1 <= value <= (1 << 63) - 1:
        raise QuiError('Qui: ungültige Kennung.')
    return value


def _enum(value, allowed, default='unknown'):
    return value if isinstance(value, str) and value in allowed else default


def _path(value):
    if (not isinstance(value, str) or not value or len(value) > 4096
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
            or '://' in value or value.startswith(('//', '\\\\'))):
        raise QuiError('Qui: ein eindeutiger absoluter Filmordner ist erforderlich.')
    path = PureWindowsPath(value) if re.match(r'^[A-Za-z]:[\\/]', value) else PurePosixPath(value)
    if not path.is_absolute() or '..' in path.parts or (isinstance(path, PurePosixPath) and '\\' in value):
        raise QuiError('Qui: relative Pfade und übergeordnete Pfadsegmente sind nicht erlaubt.')
    return path


class QuiClient:
    def __init__(self, config, session=None):
        self.config = config
        try:
            self.base_url = service_url(config.qui_url)
        except (ValueError, AttributeError):
            raise QuiError('Qui: zuerst eine gültige Server-Adresse eintragen.') from None
        if not config.qui_api_key:
            raise QuiError('Qui: zuerst den API-Schlüssel eintragen.')
        self.timeout = config.request_timeout
        self.session = session or requests.Session()
        self.session.trust_env = False
        self.session.headers.update({'X-API-Key': config.qui_api_key})

    def close(self):
        self.session.close()

    def _text(self, value, maximum=240):
        if not isinstance(value, str):
            return ''
        for field in _SECRETS:
            secret = getattr(self.config, field, '')
            if secret:
                value = value.replace(secret, '[verborgen]')
        value = re.sub(r'(?i)\b(?:(?:https?|udp)://|magnet:)\S+', '[URL verborgen]', value)
        value = re.sub(r'(?i)\b(?:api[_-]?key|password|passwort|passkey|token|authorization)\s*[:=]\s*[^\s,;]+',
                       '[Zugangsdaten verborgen]', value)
        return ' '.join(value.split())[:maximum]

    def _tags(self, value):
        return [self._text(item, 128) for item in value[:100] if isinstance(item, str)] if isinstance(value, list) else []

    def _request(self, method, route, *, params=None, payload=None):
        """Fixed local routes only; mutating outcomes are uncertain on transport failure."""
        mutating = method == 'POST'
        response = None
        started = time.monotonic()
        try:
            response = self.session.request(method, self.base_url + '/' + route, params=params,
                json=payload, timeout=self.timeout, allow_redirects=False, stream=True)
            status = response.status_code
            if status in {401, 403}:
                raise QuiError('Qui: API-Schlüssel oder Berechtigungen prüfen (Instances lesen, Dir Scan lesen/ausführen, keine Instanzbeschränkung).')
            if status == 404:
                raise QuiError('Qui: Instanz, Verzeichnis oder API-Endpunkt nicht gefunden.')
            if status == 409:
                raise QuiError('Qui: Verzeichniszuordnung oder aktueller Zustand ist nicht eindeutig. In Qui prüfen.')
            if 400 <= status < 500:
                raise QuiError(f'Qui: Anfrage abgelehnt (HTTP {status}).')
            if 300 <= status < 400:
                raise QuiError('Qui: Weiterleitung abgelehnt. Server-Adresse und Basispfad prüfen.', uncertain=mutating)
            if status not in ({200, 202, 204} if mutating else {200}):
                raise QuiError(f'Qui: Anfrage fehlgeschlagen (HTTP {status}).', uncertain=mutating)
            if status == 204:
                return status, None
            mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
            if mime != 'application/json':
                raise QuiError('Qui: ungültige API-Antwort erhalten.', uncertain=mutating)
            length = response.headers.get('Content-Length')
            if length is not None and (len(length) > 20 or not length.isascii() or not length.isdigit() or int(length) > MAX_JSON_BYTES):
                raise QuiError('Qui: API-Antwort überschreitet die erlaubte Größe.', uncertain=mutating)
            body = bytearray()
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if time.monotonic() - started > self.timeout:
                    raise QuiError('Qui: Zeitüberschreitung beim Lesen der Antwort.', uncertain=mutating)
                if chunk:
                    if len(body) + len(chunk) > MAX_JSON_BYTES:
                        raise QuiError('Qui: API-Antwort überschreitet die erlaubte Größe.', uncertain=mutating)
                    body.extend(chunk)
            try:
                return status, json.loads(body)
            except (ValueError, UnicodeDecodeError, RecursionError):
                raise QuiError('Qui: ungültige JSON-Antwort erhalten.', uncertain=mutating) from None
        except requests.RequestException:
            raise QuiError('Qui: Verbindung fehlgeschlagen oder Zeitüberschreitung.' +
                           (' Der Start könnte bereits erfolgt sein; nicht automatisch wiederholen.' if mutating else ''),
                           uncertain=mutating) from None
        finally:
            if response is not None:
                response.close()

    def _get(self, route, expected, params=None):
        _, value = self._request('GET', route, params=params)
        if not isinstance(value, expected) or (expected is list and not all(isinstance(item, dict) for item in value)):
            raise QuiError('Qui: unerwartete API-Antwort erhalten.')
        return value

    def _instances(self):
        return self._get('api/instances', list)

    def instances(self):
        return [{'id': _id(row.get('id')), 'name': self._text(row.get('name'), 120)} for row in self._instances()]

    def settings(self):
        row = self._get('api/dir-scan/settings', dict)
        result = {}
        for raw, public in (('enabled', 'enabled'), ('allowPartial', 'allow_partial'),
                ('skipPieceBoundarySafetyCheck', 'skip_piece_boundary_safety_check'),
                ('startPaused', 'start_paused'), ('downloadMissingFiles', 'download_missing_files')):
            result[public] = row.get(raw) if type(row.get(raw)) is bool else None
        result['match_mode'] = _enum(row.get('matchMode'), {'strict', 'flexible'})
        for raw, public in (('sizeTolerancePercent', 'size_tolerance_percent'), ('minPieceRatio', 'min_piece_ratio'),
                ('maxSearcheesPerRun', 'max_searchees_per_run'), ('maxSearcheeAgeDays', 'max_searchee_age_days')):
            value = row.get(raw)
            result[public] = value if type(value) in (int, float) and 0 <= value <= (1 << 63) - 1 and math.isfinite(value) else None
        result.update(category=self._text(row.get('category'), 200), tags=self._tags(row.get('tags')))
        return result

    def directories(self):
        result = []
        for row in self._get('api/dir-scan/directories', list):
            path = str(_path(row.get('path')))
            if self._text(path, 4096) != path:
                raise QuiError('Qui: ein Verzeichnispfad enthält nicht darstellbare oder vertrauliche Angaben.')
            identity = _id(row.get('targetInstanceId'))
            result.append(dict(id=_id(row.get('id')), path=path, instance_id=identity, target_instance_id=identity,
                enabled=row.get('enabled') is True, qbit_path_prefix=self._text(row.get('qbitPathPrefix'), 4096),
                category=self._text(row.get('category'), 200), tags=self._tags(row.get('tags')),
                allowed_download_clients=self._tags(row.get('allowedDownloadClients')),
                arr_instance_id=row.get('arrInstanceId') if type(row.get('arrInstanceId')) is int and row['arrInstanceId'] > 0 else None))
        return result

    def _run(self, row, directory_id):
        if not isinstance(row, dict) or type(row.get('directoryId')) is not int or row['directoryId'] != directory_id:
            raise QuiError('Qui: Lauf gehört nicht zum gewählten Verzeichnis.')
        status = row.get('status')
        if not isinstance(status, str) or status not in ACTIVE_STATUSES | TERMINAL_STATUSES:
            raise QuiError('Qui: unbekannter Laufstatus; Ergebnis kann nicht sicher zugeordnet werden.')
        result = dict(id=_id(row.get('id')), directory_id=directory_id, status=status,
            triggered_by=_enum(row.get('triggeredBy'), {'manual', 'scheduled', 'webhook'}),
            scan_root=self._text(row.get('scanRoot'), 4096), started_at=self._text(row.get('startedAt'), 64),
            completed_at=self._text(row.get('completedAt'), 64) or None)
        for raw, public in (('filesFound', 'files_found'), ('filesSkipped', 'files_skipped'),
                            ('matchesFound', 'matches_found'), ('torrentsAdded', 'torrents_added')):
            value = row.get(raw)
            result[public] = value if type(value) is int and 0 <= value <= (1 << 63) - 1 else None
        # Upstream errors can include tracker URLs, passkeys or response bodies.
        result['message'] = 'Qui meldet einen fehlgeschlagenen Lauf. Details direkt in Qui prüfen.' if status == 'failed' else ''
        return result

    def status(self, directory_id):
        directory_id = _id(directory_id)
        value = self._get(f'api/dir-scan/directories/{directory_id}/status', dict)
        if not isinstance(value.get('runs'), list):
            raise QuiError('Qui: Laufstatus enthält keine eindeutige Liste.')
        return {'runs': [self._run(row, directory_id) for row in value['runs']]}

    def runs(self, directory_id, limit=20):
        directory_id = _id(directory_id)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise QuiError('Qui: ungültiges Verlaufslimit.')
        rows = self._get(f'api/dir-scan/directories/{directory_id}/runs', list, params={'limit': limit})
        return [self._run(row, directory_id) for row in rows]

    def run_results(self, directory_id, run_id, limit=100, offset=0):
        directory_id, run_id = _id(directory_id), _id(run_id)
        if type(limit) is not int or not 1 <= limit <= 256 or type(offset) is not int or not 0 <= offset <= 100000:
            raise QuiError('Qui: ungültige Ergebnisauswahl.')
        rows = self._get(f'api/dir-scan/directories/{directory_id}/runs/{run_id}/injections', list,
                         params={'limit': limit, 'offset': offset})
        result = []
        for row in rows:
            if (type(row.get('directoryId')) is not int or row['directoryId'] != directory_id
                    or type(row.get('runId')) is not int or row['runId'] != run_id
                    or _enum(row.get('status'), {'added', 'failed'}) == 'unknown'):
                raise QuiError('Qui: Ergebnis gehört nicht eindeutig zum gewählten Lauf.')
            item = dict(id=_id(row.get('id')), run_id=run_id, directory_id=directory_id, status=row['status'])
            for raw, public in (('searcheeName', 'searchee_name'), ('torrentName', 'torrent_name'),
                    ('contentType', 'content_type'), ('indexerName', 'indexer_name'), ('trackerDisplayName', 'tracker_display_name'),
                    ('category', 'category'), ('createdAt', 'created_at')):
                item[public] = self._text(row.get(raw))
            domain = row.get('trackerDomain')
            item['tracker_domain'] = domain.lower() if isinstance(domain, str) and re.fullmatch(r'[A-Za-z0-9.-]{1,253}', domain) else ''
            item['link_mode'] = _enum(row.get('linkMode'), {'hardlink', 'reflink', 'regular'})
            item['tags'] = self._tags(row.get('tags'))
            item['message'] = 'Qui konnte diesen Treffer nicht übernehmen. Details direkt in Qui prüfen.' if row['status'] == 'failed' else ''
            result.append(item)
        return result

    def preflight(self, filmfolder):
        folder, root = _path(filmfolder), _path(self.config.movie_root)
        if folder == root or not folder.is_relative_to(root):
            raise QuiError('Qui darf nur einen einzelnen Filmordner innerhalb der Filmbibliothek prüfen.')
        try:
            instance_id = optional_instance_id(self.config.qui_instance_id)
        except ValueError:
            raise QuiError('Qui: ungültige Zielinstanz.') from None
        if instance_id is None:
            raise QuiError('Zuerst eine Qui-Zielinstanz in den Einstellungen auswählen.')
        instances = [row for row in self._instances() if type(row.get('id')) is int and row['id'] == instance_id]
        if len(instances) != 1:
            raise QuiError('Qui: die gewählte Zielinstanz ist nicht eindeutig verfügbar.')
        raw_instance = instances[0]
        capabilities = raw_instance.get('capabilities')
        if (raw_instance.get('isActive') is False or raw_instance.get('hasDecryptionError') is True
                or not isinstance(capabilities, dict) or capabilities.get('read') is not True):
            raise QuiError('Qui: die Zielinstanz benötigt aktiven Dateisystem-Lesezugriff und gültige Zugangsdaten.')
        settings = self.settings()
        # Global enabled controls the scheduler, not on-demand webhook scans.
        matches = [row for row in self.directories() if row['enabled'] and row['instance_id'] == instance_id
                   and folder.is_relative_to(_path(row['path']))]
        if not matches:
            raise QuiError('Qui: kein aktiviertes Directory-Scan-Verzeichnis passt zum Filmordner und zur gewählten Instanz.')
        longest = max(len(_path(row['path']).parts) for row in matches)
        matches = [row for row in matches if len(_path(row['path']).parts) == longest]
        if len(matches) != 1:
            raise QuiError('Qui: mehrere Directory-Scan-Verzeichnisse passen gleich genau. Zuordnung in Qui prüfen.')
        directory = matches[0]
        if any(run['status'] in ACTIVE_STATUSES for run in self.status(directory['id'])['runs']):
            raise QuiError('Qui: für dieses Verzeichnis läuft oder wartet bereits ein Scan. Dessen Abschluss abwarten.')
        instance = dict(id=instance_id, name=self._text(raw_instance.get('name'), 120),
                        filesystem_mode=self._text(raw_instance.get('filesystemMode'), 32))
        for raw, public in (('useHardlinks', 'use_hardlinks'), ('useReflinks', 'use_reflinks'),
                            ('fallbackToRegularMode', 'fallback_to_regular_mode')):
            instance[public] = raw_instance.get(raw) if type(raw_instance.get(raw)) is bool else None
        instance['hardlink_base_dir'] = self._text(raw_instance.get('hardlinkBaseDir'), 4096)
        effective = dict(settings)
        effective['category'] = directory['category'] or settings['category']
        effective['tags'] = list(dict.fromkeys(tag for tag in [*settings['tags'], *directory['tags']] if tag))
        return dict(directory_id=directory['id'], directory_path=directory['path'], scan_root=str(folder),
                    instance_id=instance_id, instance=instance, directory=directory, settings=effective,
                    global_settings=settings,
                    warnings=['Qui übernimmt passende Treffer nach seinen eigenen Einstellungen. Ein neuer Checker-Scan bestätigt anschließend die Hardlinks.'])

    def trigger(self, filmfolder, *, expected=None):
        prepared = self.preflight(filmfolder)
        if expected is not None and (not isinstance(expected, dict)
                or any(key not in expected or expected[key] != value for key, value in prepared.items())):
            raise QuiError('Qui-Einstellungen oder Ordnerzuordnung wurden geändert. Die Vorschau erneut prüfen.')
        status, response = self._request('POST', 'api/dir-scan/webhook/scan',
            params={'instanceId': prepared['instance_id']}, payload={'path': prepared['scan_root']})
        if status == 204 or (status == 200 and isinstance(response, dict) and response.get('skipped') is True):
            return dict(accepted=False, skipped=True, run_id=None, directory_id=prepared['directory_id'],
                directory_path=prepared['directory_path'], scan_root=prepared['scan_root'],
                requested_path=prepared['scan_root'], scope_changed=False, status='skipped',
                message='Qui hat die Anfrage übersprungen; es wurde kein neuer Lauf bestätigt.')
        if (status != 202 or not isinstance(response, dict) or type(response.get('runId')) is not int
                or not 1 <= response['runId'] <= (1 << 63) - 1
                or type(response.get('directoryId')) is not int or response['directoryId'] != prepared['directory_id']):
            raise QuiError('Qui hat keinen eindeutig zugeordneten Lauf bestätigt. Vor einem erneuten Start direkt in Qui prüfen.', uncertain=True)
        try:
            scope_changed = (_path(response.get('scanRoot')) != _path(prepared['scan_root'])
                             or _path(response.get('directoryPath')) != _path(prepared['directory_path']))
        except QuiError:
            scope_changed = True
        return dict(accepted=True, skipped=False, run_id=response['runId'], directory_id=prepared['directory_id'],
            directory_path=prepared['directory_path'], scan_root=self._text(response.get('scanRoot'), 4096),
            requested_path=prepared['scan_root'], scope_changed=scope_changed, status='accepted',
            message='Qui hat den Lauf angenommen. Wartend oder laufend wird erst anhand des Laufstatus bestätigt.')
