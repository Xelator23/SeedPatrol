"""Selected-indexer searches through Qui 1.37/1.38, without Directory Scan or add.

Qui exposes search results, but no read-only metainfo download endpoint. A
result may therefore be downloaded only from its configured Prowlarr/Jackett
download route, using a separate session that never carries the Qui API key.
"""

from datetime import timezone
from email.utils import parsedate_to_datetime
import json
import math
import re
import time
from urllib.parse import parse_qs, unquote, urlsplit

import requests

from .clients import ClientError
from .qui import QuiClient, QuiError
from .scanner import _check_cancel
from .torrent_meta import MAX_TORRENT_BYTES, parse_torrent


MAX_INDEXERS = 1000
MAX_RESULTS = 1000
SEARCH_LIMIT = 100
MAX_RATE_RETRIES = 3
MAX_RETRY_AFTER = 900
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_URL_LENGTH = 16384
MOVIES = 2000
TV = 5000


class QuiRateLimitError(QuiError):
    def __init__(self, retry_after=None):
        super().__init__('Qui: Suchlimit erreicht. Bitte später erneut suchen.')
        self.retry_after = retry_after


def _retry_after(value):
    """Return seconds, or None for a missing or invalid Retry-After header."""
    if not isinstance(value, str) or not value.isascii():
        return None
    value = value.strip(' \t')
    if value.isdigit():
        digits = value.lstrip('0')
        # Refuse oversized delays instead of retrying before the server allows.
        return int(digits or '0') if len(digits) <= 9 else MAX_RETRY_AFTER + 1
    if not value or len(value) > 80 or not value.isprintable():
        return None
    try:
        deadline = parsedate_to_datetime(value)
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        return max(0, math.ceil(deadline.timestamp() - time.time()))
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _search_exclusion(row, request):
    """Mirror Qui's searchFitsIndexer for the two parent categories we send.

    Since 1.38 Qui excludes unsupported indexers *before* computing partial
    and missingIndexerIds. Unknown/empty metadata may still be resolved by
    Qui during the search. Never infer a parent just from a child ID.
    """
    category = request['categories'][0]
    categories = row.get('categories')
    if categories is not None:
        if (not isinstance(categories, list) or any(
                not isinstance(cat, dict) or type(cat.get('category_id')) is not int
                or (cat.get('parent_category_id') is not None and type(cat['parent_category_id']) is not int)
                for cat in categories)):
            return 'ungültige Kategorieangaben'
        if categories and not any(category in (cat['category_id'], cat.get('parent_category_id')) for cat in categories):
            return 'keine Filmkategorie (2000)' if category == MOVIES else 'keine Serienkategorie (5000)'

    capabilities = row.get('capabilities')
    if capabilities is None or capabilities == []:
        return ''
    if not isinstance(capabilities, list) or any(not isinstance(cap, str) for cap in capabilities):
        return 'ungültige Angaben zu Suchfunktionen'
    # Qui accepts the base capability OR a parameter-specific one for a
    # parameter actually present. Generic "search" alone does not qualify.
    if category == MOVIES:
        supported = {'movie-search'}
        for field in ('imdb_id', 'tmdb_id', 'year'):
            if field in request:
                supported.add('movie-search-' + field.replace('_', ''))
    else:
        supported = {'tv-search'}
        if 'tvdb_id' in request:
            supported.add('tv-search-tvdbid')
        if request['season'] > 0:
            supported.add('tv-search-season')
            if request.get('episode', 0) > 0:
                supported.add('tv-search-ep')
    if not any(cap.strip().lower() in supported for cap in capabilities):
        return 'keine passende Filmsuche' if category == MOVIES else 'keine passende Seriensuche'
    return ''


def _identity(value):
    if type(value) is not int or not 1 <= value <= 999999999999:
        raise QuiError('Qui: ungültige Indexer-Kennung.')
    return value


def _string(value, maximum, *, empty=True):
    if (not isinstance(value, str) or len(value) > maximum or (not empty and not value.strip())
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise QuiError('Qui: ungültiges oder zu langes Textfeld in den Suchdaten.')
    return value


def _url(value, *, query=False):
    _string(value, MAX_URL_LENGTH, empty=False)
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username is not None or parsed.password is not None or parsed.fragment
                or (parsed.query and not query) or '\\' in value
                or '%' in parsed.path or '//' in parsed.path
                or any(part in ('.', '..') for part in parsed.path.split('/'))
                or any(char.isspace() for char in parsed.netloc + parsed.path)):
            raise ValueError()
        # Accessing port validates malformed and out-of-range values.
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        origin = (parsed.scheme, parsed.hostname.encode('idna').decode('ascii').lower(), port)
    except (ValueError, UnicodeError):
        raise QuiError('Qui: keine sichere Indexer- oder Download-Adresse verfügbar.') from None
    return parsed, origin


def _body(response, maximum, deadline, cancel=None):
    if cancel is not None:
        _check_cancel(cancel)
    length = response.headers.get('Content-Length')
    if length is not None and (not isinstance(length, str) or len(length) > 20
            or not length.isascii() or not length.isdigit() or int(length) > maximum):
        raise QuiError('Qui: die Antwort überschreitet die erlaubte Größe.')
    body = bytearray()
    for chunk in response.iter_content(chunk_size=65536):
        if cancel is not None:
            _check_cancel(cancel)
        if time.monotonic() > deadline:
            raise QuiError('Qui: Zeitüberschreitung beim Lesen der Antwort.')
        if chunk:
            if len(body) + len(chunk) > maximum:
                raise QuiError('Qui: die Antwort überschreitet die erlaubte Größe.')
            body.extend(chunk)
    if cancel is not None:
        _check_cancel(cancel)
    return bytes(body)


class QuiSearchClient(QuiClient):
    def __init__(self, config, session=None, download_session=None):
        if session is not None and session is download_session:
            raise QuiError('Qui: Suche und Torrentdownload benötigen getrennte Verbindungen.')
        super().__init__(config, session=session)
        self.on_rate_limit = None
        self.download_session = download_session or requests.Session()
        self._reset_download_session()

    def _reset_download_session(self):
        self.download_session.trust_env = False
        self.download_session.headers.clear()
        self.download_session.headers.update({'Accept': 'application/x-bittorrent, application/octet-stream'})
        self.download_session.auth = None
        if hasattr(self.download_session, 'proxies'):
            self.download_session.proxies.clear()
        if hasattr(self.download_session, 'cookies'):
            self.download_session.cookies.clear()

    def close(self):
        try:
            super().close()
        finally:
            self.download_session.close()

    def _json(self, method, route, payload=None):
        # Only the search worker opts in. A rejected request is safe to repeat,
        # unlike a timeout or an accepted, queued search.
        retries = 0
        while True:
            try:
                return self._json_once(method, route, payload)
            except QuiRateLimitError as error:
                delay = error.retry_after
                if (self.on_rate_limit is None or retries >= MAX_RATE_RETRIES
                        or delay is not None and delay > MAX_RETRY_AFTER):
                    raise
            retries += 1
            self.on_rate_limit(delay, retries)

    def _json_once(self, method, route, payload):
        response = None
        # The pinned search handler can wait five minutes for queued indexers.
        read_timeout = max(self.timeout, 300) if method == 'POST' else self.timeout
        started = time.monotonic()
        try:
            response = self.session.request(method, self.base_url + '/' + route, json=payload,
                timeout=(min(self.timeout, 30), read_timeout), allow_redirects=False, stream=True)
            status = response.status_code
            if status in (401, 403):
                raise QuiError('Qui: API-Schlüssel benötigt Indexers Read; für Torrent-Downloadlinks zusätzlich Torrents Write.')
            if status == 429:
                raise QuiRateLimitError(_retry_after(response.headers.get('Retry-After')))
            if 300 <= status < 400:
                raise QuiError('Qui: Weiterleitung abgelehnt. Server-Adresse und Basispfad prüfen.')
            if status not in ((200, 202) if method == 'POST' else (200,)):
                raise QuiError(f'Qui: Suchanfrage fehlgeschlagen (HTTP {status}).')
            if response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise QuiError('Qui: keine gültige JSON-Suchantwort erhalten.')
            raw = _body(response, MAX_JSON_BYTES, started + read_timeout + min(self.timeout, 30))
            try:
                return status, json.loads(raw)
            except (ValueError, UnicodeError, RecursionError):
                raise QuiError('Qui: ungültige JSON-Suchantwort erhalten.') from None
        except requests.RequestException:
            raise QuiError('Qui: Suche nicht sicher abgeschlossen; Verbindung oder Zeitüberschreitung. Es wurde kein Torrent hinzugefügt.') from None
        finally:
            if response is not None:
                response.close()

    def indexers(self):
        return self._indexers()

    def _indexers(self, request=None):
        _, rows = self._json('GET', 'api/torznab/indexers')
        if rows is None:
            rows = []  # An empty Go slice can serialize as null.
        if not isinstance(rows, list) or len(rows) > MAX_INDEXERS:
            raise QuiError('Qui: ungültige Indexer-Liste.')
        result, seen = [], set()
        for row in rows:
            if not isinstance(row, dict):
                raise QuiError('Qui: ungültiger Indexer-Eintrag.')
            identity = _identity(row.get('id'))
            if identity in seen or type(row.get('enabled')) is not bool:
                raise QuiError('Qui: Indexer-Liste ist nicht eindeutig.')
            seen.add(identity)
            backend = row.get('backend')
            if backend not in ('prowlarr', 'jackett', 'native'):
                raise QuiError('Qui: unbekannte Indexer-Anbindung.')
            base_url = _string(row.get('base_url'), 4096, empty=False)
            _url(base_url)
            name = self._text(_string(row.get('name'), 500, empty=False), 200)
            entry = dict(id=identity, name=name, enabled=row['enabled'], backend=backend,
                base_url=base_url.rstrip('/'), indexer_id=_string(row.get('indexer_id', ''), 200),
                has_basic_auth=bool(row.get('basic_username')))
            capabilities = row.get('capabilities')
            if isinstance(capabilities, list) and all(isinstance(cap, str) for cap in capabilities):
                caps = {cap.strip().lower() for cap in capabilities}
                if 'tv-search-tvdbid' in caps:
                    entry['tvdb_search'] = True
                    entry['tv_title_search'] = bool(caps & {'tv-search', 'tv-search-q'})
            if request is not None and identity in request['indexer_ids']:
                entry['exclusion'] = _search_exclusion(row, request)
                # Qui can strip unsupported IDs. Never leave just a season number.
                if not request['query'] and not entry.get('tvdb_search') and not entry['exclusion']:
                    entry['exclusion'] = 'keine TVDB-ID-Suche'
            result.append(entry)
        return result

    def search(self, movie, indexer_ids):
        if not isinstance(movie, dict):
            raise QuiError('Qui: gültige Radarr-Filmdaten sind erforderlich.')
        title = _string(movie.get('title'), 500, empty=False).strip()
        request = dict(query=title, categories=[MOVIES])
        imdb = movie.get('imdbId')
        if isinstance(imdb, str) and re.fullmatch(r'tt[0-9]{5,12}', imdb):
            request['imdb_id'] = imdb
        tmdb, year = movie.get('tmdbId'), movie.get('year')
        if type(tmdb) is int and 1 <= tmdb <= 999999999999:
            request['tmdb_id'] = tmdb
        if type(year) is int and 1800 <= year <= 9999:
            request['year'] = year
        return self._search(request, indexer_ids)

    def search_tv(self, series, indexer_ids, season, episode=None):
        """Search for one season or episode, never using the movies category."""
        if (not isinstance(series, dict) or type(season) is not int or not 0 <= season <= 9999
                or (episode is not None and (type(episode) is not int or not 0 <= episode <= 999999))):
            raise QuiError('Qui: gültige Sonarr-Serien-, Staffel- und Folgendaten sind erforderlich.')
        title = _string(series.get('series_title', series.get('title', '')), 500).strip()
        request = dict(query=title, categories=[TV], season=season)
        tvdb = series.get('tvdb_id', series.get('tvdbId'))
        if type(tvdb) is int and 1 <= tvdb <= 999999999999:
            request['tvdb_id'] = str(tvdb)
        elif not title:
            raise QuiError('Qui: Serientitel oder gültige TVDB-ID erforderlich.')
        if episode is not None:
            request['episode'] = episode
        return self._search(request, indexer_ids)

    def _search(self, request, indexer_ids):
        if (not isinstance(indexer_ids, list) or not 1 <= len(indexer_ids) <= MAX_INDEXERS
                or any(type(value) is not int or not 1 <= value <= 999999999999 for value in indexer_ids)
                or len(set(indexer_ids)) != len(indexer_ids)):
            raise QuiError('Qui: zuerst eine eindeutige, nichtleere Auswahl von Such-Indexern zuordnen.')
        request.update(indexer_ids=list(indexer_ids), limit=SEARCH_LIMIT, offset=0)
        enabled = {row['id']: row for row in self._indexers(request) if row['enabled']}
        if not set(indexer_ids).issubset(enabled):
            raise QuiError('Qui: mindestens ein ausgewählter Indexer fehlt oder ist deaktiviert. Zuordnung erneut prüfen.')
        selected = [enabled[i] for i in indexer_ids]
        excluded = [f"{row['name']} ({row['exclusion']})" for row in selected if row['exclusion']]
        notices = []
        if excluded:
            notices.append('Die Suche überspringt ' + ', '.join(excluded) + '.')
        indexer_ids = [row['id'] for row in selected if not row['exclusion']]
        if not indexer_ids:
            # An empty selection would cause Qui to search every indexer.
            return dict(candidates=[], complete=False, message=notices[0])
        request['indexer_ids'] = indexer_ids
        status, response = self._json('POST', 'api/torznab/search', request)
        if not isinstance(response, dict):
            raise QuiError('Qui: ungültige Suchantwort.')
        if status == 202 and 'results' not in response:
            notices.append('Qui hat die Suche vorgemerkt. Es liegt noch kein vollständiges Ergebnis vor.')
            return dict(candidates=[], complete=False, message=' '.join(notices))
        missing = response.get('missingIndexerIds', [])
        if (not isinstance(missing, list) or len(missing) > len(indexer_ids)
                or any(type(i) is not int or i not in indexer_ids for i in missing)
                or len(set(missing)) != len(missing)):
            raise QuiError('Qui: ungültige Zuordnung der nicht erreichbaren Indexer.')
        if missing:
            notices.append('Keine vollständige Antwort von ' + ', '.join(enabled[i]['name'] for i in missing) + '.')
        rows, total, partial = response.get('results'), response.get('total'), response.get('partial', False)
        if rows is None and 'results' in response and total == 0:
            rows = []
        if (not isinstance(rows, list) or len(rows) > MAX_RESULTS or type(total) is not int
                or not len(rows) <= total <= (1 << 63) - 1 or type(partial) is not bool):
            raise QuiError('Qui: Suchergebnisse sind unvollständig oder ungültig beschrieben.')
        candidates = []
        for row in rows:
            if not isinstance(row, dict) or _identity(row.get('indexer_id')) not in indexer_ids:
                raise QuiError('Qui: Suchantwort enthält einen nicht ausgewählten Indexer. Ergebnisse wurden verworfen.')
            size, seeders = row.get('size'), row.get('seeders')
            if (type(size) is not int or not 0 <= size <= (1 << 63) - 1
                    or type(seeders) is not int or not 0 <= seeders <= (1 << 31) - 1):
                raise QuiError('Qui: ungültige Größe oder Seeder-Anzahl im Suchergebnis.')
            item = dict(indexer_id=row['indexer_id'], title=self._text(_string(row.get('title'), 2000, empty=False), 500),
                size=size, seeders=seeders, download_url=_string(row.get('download_url', ''), MAX_URL_LENGTH),
                guid=_string(row.get('guid', ''), MAX_URL_LENGTH))
            for key, length in (('infohash_v1', 40), ('infohash_v2', 64)):
                value = row.get(key, '')
                if not isinstance(value, str) or (value and not re.fullmatch(r'[0-9a-fA-F]{' + str(length) + '}', value)):
                    raise QuiError('Qui: ungültige Torrent-Kennung im Suchergebnis.')
                item[key] = value.lower()
            candidates.append(item)
        # Additional error/status metadata must never turn a failed or running
        # search into a complete negative result on another compatible version.
        has_errors = any(response.get(key) for key in (
            'error', 'errors', 'indexer_errors', 'failed_indexers', 'failedIndexers', 'missing_indexer_ids'))
        state = response.get('status')
        terminal = state is None or state in ('complete', 'completed', 'success')
        complete = status == 200 and not partial and not notices and total == len(rows) and not has_errors and terminal
        if notices:
            message = ' '.join(notices)
        elif complete:
            message = 'Suche abgeschlossen. Die Treffer sind noch nicht auf Datei-Kompatibilität geprüft.'
        else:
            message = 'Qui liefert ein Teilergebnis oder mehr Treffer als angezeigt. Fehlende Treffer sind kein sicherer Negativbefund.'
        return dict(candidates=candidates, complete=complete, message=message)

    def _download_url(self, candidate, indexer):
        if (not isinstance(candidate, dict) or not isinstance(indexer, dict)
                or _identity(candidate.get('indexer_id')) != _identity(indexer.get('id'))
                or indexer.get('enabled') is not True):
            raise QuiError('Qui: Treffer und freigegebener Indexer passen nicht zusammen.')
        if indexer.get('has_basic_auth') or indexer.get('basic_username'):
            raise QuiError('Qui: dieser Indexer benötigt zusätzliche HTTP-Zugangsdaten. Die Torrentdatei bitte manuell importieren.')
        backend = indexer.get('backend')
        if backend not in ('prowlarr', 'jackett'):
            raise QuiError('Qui: automatischer Torrentdownload ist nur über den zugeordneten Prowlarr- oder Jackett-Server verfügbar. Torrentdatei manuell importieren.')
        if not candidate.get('download_url'):
            raise QuiError('Qui: Downloadlink fehlt. Der API-Schlüssel benötigt Torrents Write; alternativ die Torrentdatei manuell importieren.')
        wanted_hash = candidate.get('infohash_v1', '')
        if not isinstance(wanted_hash, str) or (wanted_hash and not re.fullmatch(r'[0-9a-fA-F]{40}', wanted_hash)):
            raise QuiError('Qui: die Torrent-Kennung des ausgewählten Treffers ist ungültig.')
        base, origin = _url(indexer.get('base_url'))
        link, link_origin = _url(candidate['download_url'], query=True)
        decoded_link = unquote(unquote(candidate['download_url']))
        if any(secret and secret in decoded_link for secret in
                (getattr(self.config, field, '') for field in ('qui_api_key', 'radarr_api_key', 'sonarr_api_key', 'qbit_password', 'app_password'))):
            raise QuiError('Qui: der Downloadlink enthält Zugangsdaten eines anderen Dienstes und wird nicht verwendet.')
        if origin != link_origin:
            raise QuiError('Qui: Downloadadresse gehört nicht zum zugeordneten Indexer-Server. Torrentdatei manuell importieren.')
        prefix = base.path.rstrip('/')
        external_id = _string(indexer.get('indexer_id', ''), 200)
        if backend == 'prowlarr':
            if not re.fullmatch(r'[1-9][0-9]{0,11}', external_id):
                raise QuiError('Qui: die eindeutige Prowlarr-Indexerkennung fehlt. Zuordnung in Qui prüfen.')
            allowed = {f'{prefix}/{external_id}/download', f'{prefix}/api/v1/indexer/{external_id}/download'}
        else:
            # Qui normally stores the Jackett server root. Accept a full Torznab
            # base URL only when it itself identifies exactly the same indexer.
            match = re.fullmatch(r'(.*)/api/v2\.0/indexers/([A-Za-z0-9_-]+)/results/torznab', prefix)
            if match:
                prefix, embedded = match.groups()
                if external_id and external_id != embedded:
                    raise QuiError('Qui: Jackett-Indexerkennung ist nicht eindeutig.')
                external_id = embedded
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,200}', external_id) or external_id.lower() == 'all':
                raise QuiError('Qui: die eindeutige Jackett-Indexerkennung fehlt. Zuordnung in Qui prüfen.')
            allowed = {f'{prefix}/dl/{external_id}', f'{prefix}/dl/{external_id}/'}
        if link.path not in allowed:
            raise QuiError('Qui: Downloadpfad gehört nicht zum ausgewählten Indexer. Torrentdatei manuell importieren.')
        try:
            query = parse_qs(link.query, max_num_fields=50)
        except ValueError:
            raise QuiError('Qui: ungültiger Torrent-Downloadlink.') from None
        if not any(query.get(key) for key in ('apikey', 'jackett_apikey')):
            raise QuiError('Qui: der Downloadlink enthält keine verwendbare Server-Freigabe. Torrentdatei manuell importieren.')
        return candidate['download_url']

    def can_download(self, candidate, indexer):
        """Whether the existing candidate can use our download route; no I/O."""
        try:
            self._download_url(candidate, indexer)
            return True
        except QuiError:
            return False

    def download(self, candidate, indexer, cancel=None):
        if cancel is not None:
            _check_cancel(cancel)
        url = self._download_url(candidate, indexer)
        self._reset_download_session()
        response = None
        started = time.monotonic()
        try:
            response = self.download_session.request('GET', url, timeout=self.timeout,
                allow_redirects=False, stream=True)
            if 300 <= response.status_code < 400:
                raise QuiError('Qui: der Indexer leitet den Torrentdownload um. Prowlarr/Jackett muss die Datei selbst liefern; alternativ manuell importieren.')
            if response.status_code != 200:
                raise QuiError('Qui: die Torrentdatei konnte beim zugeordneten Indexer-Server nicht geladen werden. Freigabe prüfen oder manuell importieren.')
            raw = _body(response, MAX_TORRENT_BYTES, started + self.timeout, cancel)
            try:
                meta = parse_torrent(raw)
            except ClientError:
                raise QuiError('Qui: die gelieferte Torrentdatei ist ungültig oder wird vom sicheren Import nicht unterstützt.') from None
            wanted_hash = candidate.get('infohash_v1', '')
            if wanted_hash and meta['infohash'] != wanted_hash.lower():
                raise QuiError('Qui: die Torrentdatei gehört nicht zur ausgewählten Torrent-Kennung.')
            return raw
        except requests.RequestException:
            raise QuiError('Qui: Torrentdownload fehlgeschlagen oder Zeitüberschreitung. Es wurde nichts hinzugefügt.') from None
        finally:
            if response is not None:
                response.close()
