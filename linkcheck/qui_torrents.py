"""Instance-bound adapter for the native Qui v1.37.0 torrent API.

Uses the normal Qui API key, without direct qBittorrent or proxy access.
Imports are added stopped; the executor confirms that state before requesting
qBittorrent 5's recheck, which stops a previously stopped torrent afterwards.
"""

import base64
import binascii
import ipaddress
import json
import math
import re
import struct
import time
from urllib.parse import urlsplit

import requests

from .clients import MAX_TORRENT_TAG_CHARS, _CATEGORY_PREFERENCES, _category_preferences, _export_torrent, _tag_parameter
from .config import optional_instance_id
from .qui import QuiClient, QuiError, _path


PAGE_SIZE = 2000
MAX_TORRENTS = 100000
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_ICONS_BYTES = 4 * 1024 * 1024
FRESH_ATTEMPTS = 21
FRESH_INTERVAL = 0.25


def _hash(value):
    if not isinstance(value, str) or not re.fullmatch(r'(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})', value):
        raise QuiError('Qui: ungültige Torrent-Kennung.')
    return value.lower()


def _string(value, maximum=4096):
    if not isinstance(value, str) or len(value) > maximum or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise QuiError('Qui: ungültiges Textfeld in der API-Antwort.')
    return value


def _host(value):
    if not isinstance(value, str) or not value or len(value) > 253:
        raise QuiError('Qui: ungültiger Tracker-Hostname.')
    value = value.strip().lower().rstrip('.')
    try:
        return ipaddress.ip_address(value.strip('[]')).compressed
    except ValueError:
        pass
    if (not value or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                         for label in value.split('.'))):
        raise QuiError('Qui: ungültiger Tracker-Hostname.')
    return value


def _tracker_origin(value):
    if not isinstance(value, str):
        raise QuiError('Qui: ungültige Tracker-Antwort.')
    if value in ('** [DHT] **', '** [PeX] **', '** [LSD] **', ''):
        return ''
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ('http', 'https', 'udp') or not parsed.hostname:
            raise ValueError()
        host = _host(parsed.hostname)
    except ValueError:
        raise QuiError('Qui: Tracker-Hostname konnte nicht sicher gelesen werden.') from None
    # Only the announce hostname is needed. Never return credentials/passkeys.
    return 'https://' + ('[' + host + ']' if ':' in host else host) + '/'


def _array(value, maximum):
    if not isinstance(value, list) or len(value) > maximum or not all(isinstance(row, dict) for row in value):
        raise QuiError('Qui: unvollständige oder unerwartete API-Liste.')
    return value


class QuiTorrentClient(QuiClient):
    service = 'Qui'

    def __init__(self, config, session=None):
        try:
            instance_id = optional_instance_id(config.qui_instance_id)
        except (ValueError, AttributeError):
            instance_id = None
        if instance_id is None:
            raise QuiError('Qui: zuerst eine gültige Torrent-Instanz auswählen.')
        super().__init__(config, session=session)
        self.instance_id = instance_id
        self.prefix = f'api/instances/{instance_id}'

    def _json_request(self, method, route, *, params=None, payload=None, maximum=MAX_JSON_BYTES,
                      data=None, files=None, expected_status=200):
        response = None
        mutating = method == 'POST'
        started = time.monotonic()
        try:
            body_args = {'data': data, 'files': files} if files is not None else {'json': payload}
            response = self.session.request(method, self.base_url + '/' + route,
                params=params, timeout=self.timeout, allow_redirects=False, stream=True, **body_args)
            status = response.status_code
            if status in (401, 403):
                raise QuiError('Qui: API-Schlüssel und Berechtigungen für Instanz, Torrents und Einstellungen prüfen.')
            if status == 409:
                raise QuiError('Qui: die ausgewählte Torrent-Instanz ist deaktiviert oder nicht verfügbar.')
            if 300 <= status < 400:
                raise QuiError('Qui: Weiterleitung abgelehnt; Server-Adresse und Basispfad prüfen.', uncertain=mutating)
            if status != expected_status:
                raise QuiError(f'Qui: Torrent-Anfrage fehlgeschlagen (HTTP {status}).',
                               uncertain=mutating and (200 <= status < 400 or status >= 500))
            if response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise QuiError('Qui: keine gültige JSON-Antwort erhalten.', uncertain=mutating)
            length = response.headers.get('Content-Length')
            if length is not None and (len(length) > 20 or not length.isascii() or not length.isdigit() or int(length) > maximum):
                raise QuiError('Qui: API-Antwort überschreitet die erlaubte Größe.', uncertain=mutating)
            body = bytearray()
            for chunk in response.iter_content(chunk_size=65536):
                if time.monotonic() - started > self.timeout:
                    raise QuiError('Qui: Zeitüberschreitung beim Lesen der Antwort.', uncertain=mutating)
                if chunk:
                    if len(body) + len(chunk) > maximum:
                        raise QuiError('Qui: API-Antwort überschreitet die erlaubte Größe.', uncertain=mutating)
                    body.extend(chunk)
            try:
                value = json.loads(body)
            except (ValueError, UnicodeDecodeError, RecursionError):
                raise QuiError('Qui: ungültige JSON-Antwort erhalten.', uncertain=mutating) from None
            return value, response.headers
        except requests.RequestException:
            raise QuiError('Qui: Verbindung fehlgeschlagen oder Zeitüberschreitung.' +
                           (' Der Zustand muss direkt in Qui geprüft werden.' if mutating else ''), uncertain=mutating) from None
        finally:
            if response is not None:
                response.close()

    def _read(self, suffix, *, params=None):
        return self._json_request('GET', self.prefix + '/' + suffix, params=params)[0]

    def login(self):
        rows, _ = self._json_request('GET', 'api/instances')
        matches = [row for row in _array(rows, 1000) if type(row.get('id')) is int and row['id'] == self.instance_id]
        if (len(matches) != 1 or matches[0].get('isActive') is False
                or matches[0].get('hasDecryptionError') is True):
            raise QuiError('Qui: die ausgewählte Torrent-Instanz ist nicht eindeutig verfügbar.')

    def _torrent(self, row):
        result = dict(hash=_hash(row.get('hash')))
        for key in ('name', 'save_path', 'state'):
            result[key] = _string(row.get(key))
        progress = row.get('progress')
        if type(progress) not in (int, float) or not 0 <= progress <= 1 or not math.isfinite(progress):
            raise QuiError('Qui: Torrent-Fortschritt konnte nicht sicher gelesen werden.')
        result['progress'] = progress
        for key in ('content_path', 'category', 'download_path'):
            if key in row:
                result[key] = _string(row[key])
        if 'tags' in row:
            result['tags'] = _string(row['tags'], MAX_TORRENT_TAG_CHARS)
        for key in ('size', 'total_size', 'amount_left'):
            if key in row:
                if type(row[key]) is not int or not 0 <= row[key] <= (1 << 63) - 1:
                    raise QuiError('Qui: ungültige Torrent-Dateigröße.')
                result[key] = row[key]
        for key in ('num_complete', 'num_seeds'):
            if type(row.get(key)) is int:
                result[key] = row[key]
        if type(row.get('auto_tmm')) is bool:
            result['auto_tmm'] = row['auto_tmm']
        if row.get('tracker'):
            result['tracker'] = _tracker_origin(row['tracker'])
        return result

    def _page(self, page, torrent_hash=None):
        params = dict(limit=PAGE_SIZE, page=page, sort='hash', order='asc', groupCopies='false')
        if torrent_hash is not None:
            params['filters'] = json.dumps({'hashes': [torrent_hash]}, separators=(',', ':'))
        for attempt in range(FRESH_ATTEMPTS):
            value, headers = self._json_request('GET', self.prefix + '/torrents', params=params)
            if not isinstance(value, dict):
                raise QuiError('Qui: unerwartete Torrent-Liste.')
            meta = value.get('cacheMetadata')
            fresh = (isinstance(meta, dict) and meta.get('source') == 'fresh'
                     and meta.get('isStale') is False and headers.get('X-Data-Source') == 'fresh')
            if fresh:
                break
            if attempt + 1 == FRESH_ATTEMPTS:
                raise QuiError('Qui: kein aktuelles Torrent-Inventar verfügbar. Der bisherige Scan bleibt erhalten.')
            time.sleep(FRESH_INTERVAL)
        total, more = value.get('total'), value.get('hasMore')
        if (type(total) is not int or not 0 <= total <= MAX_TORRENTS or type(more) is not bool
                or value.get('partialResults', False) is not False or value.get('isCrossInstance', False) is not False):
            raise QuiError('Qui: Torrent-Inventar ist unvollständig oder instanzübergreifend.')
        raw_rows = value.get('torrents')
        # Qui's nil Go slice serializes as null for a confirmed empty inventory.
        if 'torrents' in value and raw_rows is None and total == 0 and more is False:
            raw_rows = []
        rows = [self._torrent(row) for row in _array(raw_rows, PAGE_SIZE)]
        if (len(rows) != min(PAGE_SIZE, max(0, total - page * PAGE_SIZE))
                or more != (page * PAGE_SIZE + len(rows) < total)):
            raise QuiError('Qui: Torrent-Seiten sind unvollständig oder wurden während des Lesens geändert.')
        return rows, total, more

    def torrents(self):
        result, expected_total, page = [], None, 0
        previous = ''
        while True:
            rows, total, more = self._page(page)
            if expected_total is not None and total != expected_total:
                raise QuiError('Qui: Torrent-Inventar wurde während des Lesens geändert. Scan erneut starten.')
            expected_total = total
            for row in rows:
                if row['hash'] <= previous:
                    raise QuiError('Qui: doppelte oder ungeordnete Torrent-Kennungen; Inventar nicht vollständig bestätigt.')
                previous = row['hash']
            result.extend(rows)
            if not more:
                return result
            page += 1

    def torrent_by_hash(self, torrent_hash):
        torrent_hash = _hash(torrent_hash)
        rows, total, more = self._page(0, torrent_hash)
        if total > 1 or more or (rows and rows[0]['hash'] != torrent_hash):
            raise QuiError('Qui: Torrent konnte nicht eindeutig zugeordnet werden.')
        return rows[0] if rows else None

    def files(self, torrent_hash):
        rows = _array(self._read('torrents/' + _hash(torrent_hash) + '/files', params={'refresh': '1'}), 100000)
        result, seen = [], set()
        for row in rows:
            name, size = _string(row.get('name')), row.get('size')
            if name in seen or type(size) is not int or not 0 <= size <= (1 << 63) - 1:
                raise QuiError('Qui: ungültige oder doppelte Torrent-Datei.')
            seen.add(name)
            item = dict(name=name, size=size)
            if 'progress' in row:
                progress = row['progress']
                if type(progress) not in (int, float) or not 0 <= progress <= 1 or not math.isfinite(progress):
                    raise QuiError('Qui: ungültiger Datei-Fortschritt.')
                item['progress'] = progress
            for key in ('index', 'priority'):
                if type(row.get(key)) is int and row[key] >= 0:
                    item[key] = row[key]
            result.append(item)
        return result

    def export_torrent(self, torrent_hash):
        torrent_hash = _hash(torrent_hash)
        if len(torrent_hash) != 40:
            raise QuiError('Qui: für den Export wird ein v1-Torrent benötigt.')
        return _export_torrent(self, self.prefix + '/torrents/' + torrent_hash + '/export', error=QuiError)

    def trackers(self, torrent_hash):
        rows = _array(self._read('torrents/' + _hash(torrent_hash) + '/trackers'), 10000)
        result = []
        for row in rows:
            origin = _tracker_origin(row.get('url'))
            if origin:
                result.append({'url': origin})
        return result

    def _category_data(self):
        values = self._read('categories')
        if not isinstance(values, dict) or len(values) > 10000:
            raise QuiError('Qui: Kategorien konnten nicht gelesen werden.')
        return values

    def categories(self):
        return sorted(_string(name, 200) for name in self._category_data())

    def _preference_values(self, keys):
        values = {}
        for field in _array(self._read('preferences'), 2000):
            key = field.get('key')
            if not isinstance(key, str):
                raise QuiError('Qui: qBittorrent-Einstellungen konnten nicht sicher gelesen werden.')
            if key in keys:
                if key in values:
                    raise QuiError('Qui: qBittorrent-Einstellungen sind nicht eindeutig.')
                values[key] = field.get('value')
        return values

    def category_target(self, destination):
        from .seedvault_paths import resolve_category_path

        categories = self._category_data()
        preferences = _category_preferences(self._preference_values(_CATEGORY_PREFERENCES), self.service)
        return resolve_category_path(categories, preferences, destination)

    def set_category(self, torrent_hash, category):
        self._bulk('setCategory', torrent_hash, category=category)

    def tags(self):
        names = self._read('tags')
        if (not isinstance(names, list) or len(names) > 10000
                or not all(isinstance(name, str) for name in names)):
            raise QuiError('Qui: Tags konnten nicht gelesen werden.')
        return sorted(set(names))

    def add_tags(self, torrent_hash, tags):
        self._bulk('addTags', torrent_hash, tags=tags)

    def remove_tags(self, torrent_hash, tags):
        self._bulk('removeTags', torrent_hash, tags=tags)

    def import_options(self):
        categories = self._category_data()
        result = []
        for name, row in categories.items():
            if not isinstance(row, dict):
                raise QuiError('Qui: ungültige Kategorie.')
            result.append(dict(name=_string(name, 200), save_path=_string(row.get('savePath', ''))))
        return dict(categories=sorted(result, key=lambda row: row['name']),
                    tags=[_string(tag, 200) for tag in self.tags()])

    def import_preflight(self):
        # A failed refresh must never leave a previous successful proof usable.
        self._import_api_version = None
        app = self._read('app-info')
        version = app.get('version') if isinstance(app, dict) else None
        api = app.get('webAPIVersion') if isinstance(app, dict) else None
        version_match = re.fullmatch(r'v?([0-9]+)\.[0-9]+\.[0-9]+(?:\.[0-9]+)?', version) if isinstance(version, str) and len(version) <= 64 else None
        if (version_match is None or int(version_match.group(1)) < 5
                or not isinstance(api, str) or len(api) > 32 or not re.fullmatch(r'[0-9]+\.[0-9]+(?:\.[0-9]+)?', api)):
            raise QuiError('Qui: für den sicheren Import ist eine bestätigte qBittorrent-Version ab 5.0 erforderlich.')
        api_version = tuple(int(part) for part in api.split('.'))
        api_version += (0,) * (3 - len(api_version))
        if api_version[0] != 2 or api_version < (2, 11, 0):
            raise QuiError('Qui: für den sicheren Import ist die qBittorrent-WebAPI ab 2.11 erforderlich.')

        required = {'incomplete_files_ext', 'autorun_enabled', 'autorun_on_torrent_added_enabled'}
        preferences = self._preference_values(required)
        if preferences.get('incomplete_files_ext') is not False:
            raise QuiError('Qui: die Dateiendung für unvollständige Downloads muss in qBittorrent deaktiviert sein.')
        if any(preferences.get(key) is not False for key in required - {'incomplete_files_ext'}):
            raise QuiError('Qui: automatische Programmausführung beim Hinzufügen und Abschluss muss in qBittorrent deaktiviert sein.')
        self._import_api_version = api_version
        return api_version

    def add_torrent_stopped(self, torrent_bytes, save_path, category, tags):
        if (not isinstance(torrent_bytes, bytes) or not 0 < len(torrent_bytes) <= MAX_JSON_BYTES
                or not isinstance(save_path, str) or not save_path.strip()
                or not isinstance(category, str) or not isinstance(tags, list) or len(tags) > 1000):
            raise QuiError('Qui: ungültige Daten für den Torrent-Import.')
        _string(save_path)
        _string(category, 200)
        for tag in tags:
            if not isinstance(tag, str) or not tag or ',' in tag:
                raise QuiError('Qui: ungültige Tags für den Torrent-Import.')
            _string(tag, 200)
        if getattr(self, '_import_api_version', None) is None:
            self.import_preflight()
        # Qui v1.37 maps paused=true to both qBittorrent paused and stopped.
        # Omit skip_checking/seedMode: qBittorrent must perform its hash check.
        # The executor independently confirms stopped before requesting recheck.
        value, _ = self._json_request('POST', self.prefix + '/torrents', expected_status=201,
            data={'savepath': save_path, 'category': category, 'tags': ','.join(tags),
                  'paused': 'true', 'autoTMM': 'false', 'contentLayout': 'Original', 'useDownloadPath': 'false'},
            files={'torrent': ('import.torrent', torrent_bytes, 'application/x-bittorrent')})
        if (not isinstance(value, dict) or type(value.get('added')) is not int or value['added'] != 1
                or type(value.get('failed')) is not int or value['failed'] != 0
                or value.get('failedFiles') or value.get('failedURLs')):
            raise QuiError('Qui: Torrent-Import wurde nicht eindeutig bestätigt. Zustand direkt in Qui prüfen.', uncertain=True)

    def _bulk(self, action, torrent_hash, *, category=None, tags=None):
        payload = {'action': action, 'hashes': [_hash(torrent_hash)]}
        if action in ('addTags', 'removeTags'):
            payload['tags'] = _tag_parameter(tags, self.service, error=QuiError)
        elif category is not None:
            payload['category'] = category
        value, _ = self._json_request('POST', self.prefix + '/torrents/bulk-action',
            payload=payload)
        if value != {'message': 'Bulk action completed successfully'}:
            raise QuiError('Qui: Aktion wurde nicht eindeutig bestätigt. Zustand direkt in Qui prüfen.', uncertain=True)

    def recheck(self, torrent_hash):
        self._bulk('recheck', torrent_hash)

    def stop_import(self, torrent_hash):
        self._bulk('pause', torrent_hash)

    def start_import(self, torrent_hash):
        """Normally resume exactly the v1 torrent verified by the executor."""
        if not isinstance(torrent_hash, str) or not re.fullmatch(r'[0-9a-f]{40}', torrent_hash):
            raise QuiError('Qui: ungültiger Import-Torrent-Hash.')
        # Qui 1.37 calls this action resume; forceStart is a separate action.
        # Its ACK does not replace the executor's fresh torrent-state check.
        self._bulk('resume', torrent_hash)

    def _layout_text(self, value, maximum=4096):
        """Keep exact folder names; reject secrets instead of renaming them."""
        value = _string(value, maximum)
        if (re.search(r'(?i)(?:https?|udp)://|magnet:|\b(?:api[_-]?key|password|passwort|passkey|token|authorization)\s*[:=]', value)
                or any(secret and secret in value for secret in
                       (getattr(self.config, field, '') for field in
                        ('qui_api_key', 'radarr_api_key', 'sonarr_api_key', 'qbit_password', 'app_password')))):
            raise QuiError('Qui: die Ordnerregel enthält nicht verwendbare oder vertrauliche Angaben.')
        return value

    def import_link_layout(self):
        """Read the selected instance's link preset; never infer or create paths."""
        rows, _ = self._json_request('GET', 'api/instances')
        matches = [row for row in _array(rows, 1000)
                   if type(row.get('id')) is int and row['id'] == self.instance_id]
        if (len(matches) != 1 or matches[0].get('isActive') is not True
                or matches[0].get('hasDecryptionError') is True):
            raise QuiError('Qui: die ausgewählte Torrent-Instanz ist nicht eindeutig verfügbar.')
        row = matches[0]
        if any(type(row.get(key)) is not bool for key in
               ('useHardlinks', 'useReflinks', 'fallbackToRegularMode')):
            raise QuiError('Qui: die Link-Ordnerregel ist unvollständig.')
        preset = row.get('hardlinkDirPreset')
        if preset not in ('flat', 'by-tracker', 'by-instance'):
            raise QuiError('Qui: unbekannte Link-Ordnerregel.')
        raw_dirs = self._layout_text(row.get('hardlinkBaseDir'))
        base_dirs = [part.strip() for part in raw_dirs.split(',') if part.strip()]
        if len(base_dirs) > 64:
            raise QuiError('Qui: zu viele Link-Basisverzeichnisse.')
        for path in base_dirs:
            _path(path)
        result = dict(instance_id=self.instance_id, instance_name=self._layout_text(row.get('name')),
            enabled=row['useHardlinks'] or row['useReflinks'], use_hardlinks=row['useHardlinks'],
            use_reflinks=row['useReflinks'], base_dirs=base_dirs, dir_preset=preset,
            fallback_to_regular_mode=row['fallbackToRegularMode'])
        result['customizations'] = self._tracker_customizations(exact_names=True)
        return result

    def tracker_customizations(self):
        return self._tracker_customizations()

    def _tracker_customizations(self, *, exact_names=False):
        rows, _ = self._json_request('GET', 'api/tracker-customizations')
        rows = [] if rows is None else _array(rows, 1000)
        result, seen_ids, seen_hosts = [], set(), set()
        for row in rows:
            identity, domains = row.get('id'), row.get('domains')
            if (type(identity) is not int or not 1 <= identity <= (1 << 63) - 1 or identity in seen_ids
                    or not isinstance(domains, list) or not 1 <= len(domains) <= 1000):
                raise QuiError('Qui: ungültige Tracker-Zusammenfassung.')
            hosts = list(dict.fromkeys(_host(domain) for domain in domains))
            if seen_hosts.intersection(hosts):
                raise QuiError('Qui: Tracker-Zusammenfassungen enthalten überlappende Hostnamen.')
            name = (self._layout_text(row.get('displayName')) if exact_names
                    else self._text(row.get('displayName'), 160))
            if not name:
                raise QuiError('Qui: Tracker-Anzeigename fehlt.')
            seen_ids.add(identity)
            seen_hosts.update(hosts)
            result.append(dict(id=identity, name=name, hosts=hosts))
        return result

    def tracker_icons(self):
        icons, _ = self._json_request('GET', 'api/tracker-icons', maximum=MAX_ICONS_BYTES)
        if icons is None:
            return {}
        if not isinstance(icons, dict) or len(icons) > 10000:
            raise QuiError('Qui: ungültige Tracker-Icons.')
        result = {}
        for domain, value in icons.items():
            try:
                host = _host(domain)
                prefix = 'data:image/png;base64,'
                if not isinstance(value, str) or not value.startswith(prefix) or len(value) > 350000:
                    continue
                data = base64.b64decode(value[len(prefix):], validate=True)
                if not 33 <= len(data) <= 256 * 1024 or data[:16] != b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR':
                    continue
                width, height = struct.unpack('>II', data[16:24])
                if not 1 <= width <= 1024 or not 1 <= height <= 1024:
                    continue
                result[host] = prefix + base64.b64encode(data).decode('ascii')
            except (QuiError, ValueError, binascii.Error, struct.error):
                continue
        return result
