"""Radarr/qBittorrent clients. Error messages never contain secrets."""

import re
import time
from urllib.parse import quote, urlsplit

import requests


class ClientError(RuntimeError):
    """An upstream error safe to display in the dashboard."""


MAX_TORRENT_TAG_CHARS = 8192
_CATEGORY_PREFERENCES = ("torrent_changed_tmm_enabled", "save_path", "use_subcategories")


def valid_tag_name(tag):
    """Keep selected names exact when encoding a comma-separated tag list."""
    return (isinstance(tag, str) and 1 <= len(tag) <= 128 and tag.isprintable()
            and tag == tag.strip() and "," not in tag)


def _tag_parameter(tags, service, *, error=ClientError):
    # An empty removeTags parameter tells qBittorrent to remove *all* tags.
    if (not isinstance(tags, list) or not tags or not all(map(valid_tag_name, tags))
            or len(set(tags)) != len(tags)):
        raise error(f"{service}: Ungültige oder leere Tag-Auswahl.")
    return ",".join(tags)


def _category_preferences(values, service):
    """Keep only the path and management settings needed by SeedVault."""
    if (not isinstance(values, dict) or type(values.get("torrent_changed_tmm_enabled")) is not bool
            or "save_path" in values and not isinstance(values["save_path"], str)
            or "use_subcategories" in values and type(values["use_subcategories"]) is not bool):
        raise ClientError(f"{service}: Einstellungen für den Kategoriewechsel fehlen oder sind ungültig.")
    return {key: values[key] for key in _CATEGORY_PREFERENCES if key in values}


def _export_torrent(client, route, *, params=None, error=ClientError):
    """Fetch raw metainfo without relaying the upstream filename, URL or error body."""
    from .torrent_meta import MAX_TORRENT_BYTES

    response = None
    started = time.monotonic()
    try:
        response = client.session.request(
            "GET", client.base_url + "/" + route, params=params, timeout=client.timeout,
            stream=True, allow_redirects=False)
        if response.status_code in (401, 403):
            raise error(f"{client.service}: Berechtigung für den Torrent-Export fehlt.")
        if response.status_code != 200:
            raise error(f"{client.service}: Torrent-Export fehlgeschlagen.")
        mime = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if mime != "application/x-bittorrent":
            raise error(f"{client.service}: Der Export enthält keine Torrent-Datei.")
        length = response.headers.get("Content-Length")
        if length is not None and (not isinstance(length, str) or not re.fullmatch(r"[0-9]{1,20}", length)
                                   or not 0 < int(length) <= MAX_TORRENT_BYTES):
            raise error(f"{client.service}: Ungültige Größe der Torrent-Datei.")
        body = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            if time.monotonic() - started > client.timeout:
                raise error(f"{client.service}: Zeitüberschreitung beim Torrent-Export.")
            if not chunk:
                continue
            if len(body) + len(chunk) > MAX_TORRENT_BYTES:
                raise error(f"{client.service}: Torrent-Datei ist zu groß.")
            body.extend(chunk)
        # requests decodes compressed streams, whose advertised length is the wire size.
        identity = response.headers.get("Content-Encoding", "identity").strip().lower() == "identity"
        if not body or (identity and length is not None and len(body) != int(length)):
            raise error(f"{client.service}: Der Torrent-Export ist leer oder unvollständig.")
        return bytes(body)
    except requests.RequestException:
        raise error(f"{client.service}: Verbindung beim Torrent-Export fehlgeschlagen.") from None
    finally:
        if response is not None:
            response.close()


class _Client:
    service = "Dienst"

    def __init__(self, base_url, timeout, session=None):
        parts = urlsplit(str(base_url))
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            raise ClientError(f"{self.service}: ungültige Server-Adresse.")
        if parts.query or parts.fragment:
            raise ClientError(f"{self.service}: Server-Adresse darf keine Parameter enthalten.")
        self.base_url = str(base_url).rstrip("/")
        self.timeout = float(timeout)
        self.session = session or requests.Session()
        # Local integrations must not send keys/passwords to an environment proxy.
        self.session.trust_env = False

    def _request(self, method, path, **kwargs):
        try:
            response = self.session.request(
                method, self.base_url + "/" + path.lstrip("/"),
                timeout=self.timeout, allow_redirects=False, **kwargs,
            )
        except requests.RequestException:
            raise ClientError(f"{self.service}: Verbindung fehlgeschlagen oder Zeitüberschreitung.") from None
        if response.status_code in (401, 403):
            raise ClientError(f"{self.service}: Anmeldung oder Berechtigung fehlgeschlagen.")
        if 300 <= response.status_code < 400:
            raise ClientError(f"{self.service}: Weiterleitung abgelehnt; Server-Adresse prüfen.")
        if response.status_code >= 400:
            raise ClientError(f"{self.service}: Anfrage fehlgeschlagen (HTTP {response.status_code}).")
        return response

    def _list(self, path, **kwargs):
        response = self._request("GET", path, **kwargs)
        try:
            result = response.json()
        except (ValueError, requests.exceptions.JSONDecodeError):
            raise ClientError(f"{self.service}: ungültige API-Antwort.") from None
        if not isinstance(result, list) or not all(isinstance(item, dict) for item in result):
            raise ClientError(f"{self.service}: unerwartete API-Antwort.")
        return result

    def close(self):
        self.session.close()


class RadarrClient(_Client):
    service = "Radarr"

    def __init__(self, config, session=None):
        super().__init__(config.radarr_url, config.request_timeout, session)
        self.session.headers.update({"X-Api-Key": config.radarr_api_key})

    def movies(self):
        return self._list("api/v3/movie")

    def movie(self, movie_id):
        if type(movie_id) is not int or movie_id <= 0:
            raise ClientError("Radarr: ungültige Film-ID.")
        try:
            row = self._request("GET", f"api/v3/movie/{movie_id}").json()
        except ValueError:
            raise ClientError("Radarr: ungültige Filmantwort.") from None
        if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] != movie_id:
            raise ClientError("Radarr: angeforderter Film konnte nicht bestätigt werden.")
        return row

    def poster(self, movie_id):
        try:
            movie_id = int(movie_id)
        except (TypeError, ValueError):
            raise ClientError("Radarr: ungültige Film-ID.") from None
        if movie_id <= 0:
            raise ClientError("Radarr: ungültige Film-ID.")
        # MediaCover is also exposed as a UI route, where form authentication
        # can redirect API clients to HTML. Use the documented authenticated
        # API endpoint and keep the API key in the server-side header.
        response = self._request("GET", f"api/v3/mediacover/{movie_id}/poster.jpg")
        content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
        if content_type not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
            raise ClientError("Radarr: kein unterstütztes Filmcover verfügbar.")
        if len(response.content) > 10 * 1024 * 1024:
            raise ClientError("Radarr: Filmcover ist zu groß.")
        return response.content, content_type


class QbitClient(_Client):
    service = "qBittorrent"

    def __init__(self, config, session=None):
        super().__init__(config.qbit_url, config.request_timeout, session)
        self.username = config.qbit_username
        self.password = config.qbit_password
        self.session.headers.update({"Referer": self.base_url + "/"})

    def login(self):
        # qBittorrent can deliberately bypass WebUI auth on trusted local clients.
        if not self.username and not self.password:
            return
        response = self._request("POST", "api/v2/auth/login", data={
            "username": self.username, "password": self.password,
        })
        if response.status_code != 204 and response.text.strip() != "Ok.":
            raise ClientError("qBittorrent: Anmeldung fehlgeschlagen.")

    def torrents(self):
        # No state/category filter: paused uploads and cross-seeds are relevant too.
        return self._list("api/v2/torrents/info")

    def trackers(self, torrent_hash):
        return self._list("api/v2/torrents/trackers", params={"hash": str(torrent_hash)})

    def files(self, torrent_hash):
        return self._list("api/v2/torrents/files", params={"hash": str(torrent_hash)})

    def export_torrent(self, torrent_hash):
        return _export_torrent(self, "api/v2/torrents/export", params={"hash": self._import_hash(torrent_hash)})

    def _json(self, path):
        try:
            return self._request("GET", path).json()
        except ValueError:
            raise ClientError("qBittorrent: ungültige API-Antwort.") from None

    def _category_data(self):
        values = self._json("api/v2/torrents/categories")
        if not isinstance(values, dict) or not all(isinstance(name, str) and name for name in values):
            raise ClientError("qBittorrent: Kategorien konnten nicht gelesen werden.")
        return values

    def categories(self):
        return sorted(self._category_data())

    def category_target(self, destination):
        from .seedvault_paths import resolve_category_path

        categories = self._category_data()
        preferences = _category_preferences(self._json("api/v2/app/preferences"), self.service)
        return resolve_category_path(categories, preferences, destination)

    def set_category(self, torrent_hash, category):
        self._request("POST", "api/v2/torrents/setCategory",
                      data={"hashes": self._existing_hash(torrent_hash), "category": category})

    def tags(self):
        names = self._json("api/v2/torrents/tags")
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            raise ClientError("qBittorrent: Tags konnten nicht gelesen werden.")
        return sorted(set(names))

    def _change_tags(self, torrent_hash, tags, *, remove):
        action = "removeTags" if remove else "addTags"
        data = {"hashes": self._existing_hash(torrent_hash), "tags": _tag_parameter(tags, self.service)}
        response = self._request("POST", "api/v2/torrents/" + action, data=data)
        # Empty WebAPI responses may use HTTP 204 as of qBittorrent 5.2.
        # The caller checks the torrent again after each change.
        if response.status_code not in (200, 204) or response.text != "":
            raise ClientError("qBittorrent: Tag-Änderung wurde nicht eindeutig bestätigt.")

    def add_tags(self, torrent_hash, tags):
        self._change_tags(torrent_hash, tags, remove=False)

    def remove_tags(self, torrent_hash, tags):
        self._change_tags(torrent_hash, tags, remove=True)

    def import_options(self):
        categories = self._json("api/v2/torrents/categories")
        if (not isinstance(categories, dict) or not all(isinstance(name, str) and isinstance(item, dict)
                and isinstance(item.get("savePath", ""), str) for name, item in categories.items())):
            raise ClientError("qBittorrent: Kategorien konnten nicht gelesen werden.")
        return {"categories": [{"name": name, "save_path": item.get("savePath", "")}
                               for name, item in sorted(categories.items())], "tags": self.tags()}

    def import_preflight(self):
        """Version/settings checks performed before creating any media links."""
        value = self._request("GET", "api/v2/app/webapiVersion").text.strip()
        if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", value):
            raise ClientError("qBittorrent: WebAPI-Version konnte nicht sicher bestimmt werden.")
        version = tuple(int(part) for part in value.split("."))
        version = version + (0,) * (3 - len(version))
        if version[0] != 2 or version < (2, 11, 0):
            raise ClientError("Torrent-Import benötigt qBittorrent 5 mit WebAPI ab 2.11.")
        preferences = self._json("api/v2/app/preferences")
        if not isinstance(preferences, dict) or preferences.get("incomplete_files_ext") is not False:
            raise ClientError("qBittorrent: Für den Import muss das Anhängen von .!qB an unvollständige Dateien deaktiviert sein.")
        if any(preferences.get(key) is not False for key in ("autorun_enabled", "autorun_on_torrent_added_enabled")):
            raise ClientError("qBittorrent: Externe Programme beim Hinzufügen oder Abschluss müssen für diesen Import deaktiviert sein.")
        self._import_api_version = version
        return version

    @staticmethod
    def _import_hash(torrent_hash):
        if not isinstance(torrent_hash, str) or not re.fullmatch(r"[0-9a-f]{40}", torrent_hash):
            raise ClientError("qBittorrent: ungültiger Torrent-Hash.")
        return torrent_hash

    @staticmethod
    def _existing_hash(torrent_hash):
        # Existing v2 torrents can be inspected and recategorized independently of v1 imports.
        if not isinstance(torrent_hash, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", torrent_hash):
            raise ClientError("qBittorrent: ungültiger Torrent-Hash.")
        return torrent_hash

    def torrent_by_hash(self, torrent_hash):
        torrent_hash = self._existing_hash(torrent_hash)
        rows = self._list("api/v2/torrents/info", params={"hashes": torrent_hash})
        if not rows:
            return None
        if len(rows) != 1 or str(rows[0].get("hash", "")).lower() != torrent_hash:
            raise ClientError("qBittorrent: unerwartete Torrent-Zuordnung.")
        return rows[0]

    def add_torrent_stopped(self, torrent_bytes, save_path, category, tags):
        version = getattr(self, "_import_api_version", None) or self.import_preflight()
        if (not isinstance(torrent_bytes, bytes) or not torrent_bytes or not isinstance(save_path, str)
                or not save_path or not isinstance(category, str) or not isinstance(tags, list)
                or not all(isinstance(tag, str) and tag and "," not in tag and "\n" not in tag and "\r" not in tag for tag in tags)):
            raise ClientError("qBittorrent: ungültige Importangaben.")
        data = {"savepath": save_path, "category": category, "tags": ",".join(tags),
                "stopped": "true", "stopCondition": "FilesChecked", "autoTMM": "false",
                "contentLayout": "Original", "useDownloadPath": "false", "forced": "false",
                "sequentialDownload": "false", "firstLastPiecePrio": "false"}
        data["seedMode" if version >= (2, 16, 0) else "skip_checking"] = "false"
        response = self._request("POST", "api/v2/torrents/add", data=data,
                                 files={"torrents": ("import.torrent", torrent_bytes, "application/x-bittorrent")})
        if response.text.strip().lower() in {"fails.", "fail", "false"}:
            raise ClientError("qBittorrent: Torrent konnte nicht bestätigt hinzugefügt werden.")

    def recheck(self, torrent_hash):
        self._request("POST", "api/v2/torrents/recheck", data={"hashes": self._import_hash(torrent_hash)})

    def stop_import(self, torrent_hash):
        """Stop only this import when its safety checks cannot be confirmed."""
        self._request("POST", "api/v2/torrents/stop", data={"hashes": self._import_hash(torrent_hash)})

    def start_import(self, torrent_hash):
        """Request a normal start after the executor has verified this import."""
        torrent_hash = self._import_hash(torrent_hash)
        try:
            response = self._request("POST", "api/v2/torrents/start", data={"hashes": torrent_hash})
        except ClientError as error:
            # A failed response must never cause an automatic repeat of the POST.
            error.uncertain = True
            raise
        # qBittorrent 5 startAction returns HTTP 200 with an empty body. The
        # executor must still confirm the actual torrent state after this ACK.
        if response.status_code != 200 or response.text != "":
            error = ClientError("qBittorrent: Start wurde nicht eindeutig bestätigt. Torrent-Status prüfen.")
            error.uncertain = True
            raise error


def movie_url(config, movie):
    """Radarr's UI uses titleSlug (normally the TMDB ID), not its internal ID."""
    slug = movie.get("titleSlug") or movie.get("tmdbId")
    base = (config.radarr_public_url or config.radarr_url).rstrip("/")
    return base + ("/movie/" + quote(str(slug), safe="") if slug else "/")


def create_torrent_client(config, session=None):
    """Use exactly the configured backend; never fall back to another service."""
    backend = getattr(config, 'torrent_backend', 'qbit')
    options = {} if session is None else {'session': session}
    if backend == 'qui':
        from .qui_torrents import QuiTorrentClient
        return QuiTorrentClient(config, **options)
    if backend == 'qbit':
        return QbitClient(config, **options)
    raise ClientError('Ungültiges Torrent-Backend.')
