import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


def service_url(value):
    value = value.strip().rstrip('/')
    if not value or any(ord(char) < 33 or ord(char) == 127 for char in value):
        raise ValueError('Dienstadressen müssen vollständige HTTP(S)-URLs sein.')
    try:
        parsed = urlsplit(value)
    except ValueError:
        raise ValueError('Dienstadressen müssen gültige HTTP(S)-URLs sein.') from None
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError('Dienstadressen müssen vollständige HTTP(S)-URLs sein.')
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('Dienstadressen dürfen keine Zugangsdaten, Query oder Fragmente enthalten.')
    try:
        parsed.port
    except ValueError:
        raise ValueError('Dienstadresse enthält einen ungültigen Port.') from None
    return value


def default_config_dir():
    """Native installs use a writable user directory; Docker supplies CONFIG_DIR."""
    if os.name == 'nt':
        return str(Path(os.getenv('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local') / 'Xelavie Link Check')
    return str(Path(os.getenv('XDG_CONFIG_HOME') or Path.home() / '.config') / 'xelavie-link-check')


def optional_instance_id(value):
    if value is not None and (type(value) is not int or not 1 <= value <= 2147483647):
        raise ValueError('Qui-Instanz muss eine positive ganzzahlige ID oder null sein.')
    return value


def validate_torrent_backend(value):
    if not isinstance(value, str) or value not in ('qbit', 'qui'):
        raise ValueError('Torrent-Verbindung muss qbit oder qui sein.')
    return value


def default_series_root(data_root):
    if str(data_root).startswith('/'):
        return str(data_root).rstrip('/') + '/media/series'
    return str(Path(data_root) / 'media' / 'series')


def validate_series_root(data, series, movies, torrents):
    if not series.is_absolute() or '..' in series.parts or not series.is_relative_to(data):
        raise ValueError('Der Serienordner muss innerhalb des Datenpfads liegen.')
    if any(series.is_relative_to(other) or other.is_relative_to(series) for other in (movies, torrents)):
        raise ValueError('Serien-, Film- und Torrentordner müssen voneinander getrennt sein.')


@dataclass(frozen=True)
class Config:
    radarr_url: str
    radarr_public_url: str
    radarr_api_key: str
    qbit_url: str
    qbit_username: str
    qbit_password: str
    data_root: str
    movie_root: str
    torrent_root: str
    config_dir: str
    request_timeout: float = 30
    app_username: str = 'linkcheck'
    app_password: str = ''
    port: int = 8090
    repair_enabled: bool = False
    qui_url: str = ''
    qui_api_key: str = ''
    qui_instance_id: int | None = None
    torrent_backend: str = 'qbit'
    sonarr_url: str = ''
    sonarr_public_url: str = ''
    sonarr_api_key: str = ''
    series_root: str = ''

    @classmethod
    def from_env(cls):
        radarr = service_url(os.getenv('RADARR_URL', 'http://radarr.example:7878'))
        sonarr = os.getenv('SONARR_URL', '').strip()
        sonarr_public = os.getenv('SONARR_PUBLIC_URL', '').strip()
        data_root = os.getenv('DATA_ROOT', '/data')
        backend = validate_torrent_backend(os.getenv('TORRENT_BACKEND', 'qbit').strip())
        qbit = os.getenv('QBIT_URL', 'http://qbit.example:8080').strip()
        qui = os.getenv('QUI_URL', '').strip()
        selected = os.getenv('QUI_INSTANCE_ID', '').strip()
        try:
            selected = optional_instance_id(int(selected) if selected else None)
        except ValueError:
            raise ValueError('QUI_INSTANCE_ID muss eine positive ganzzahlige ID enthalten.') from None
        return cls(
            radarr_url=radarr,
            radarr_public_url=service_url(os.getenv('RADARR_PUBLIC_URL') or radarr),
            radarr_api_key=os.getenv('RADARR_API_KEY', ''),
            qbit_url=service_url(qbit) if qbit or backend == 'qbit' else '',
            qbit_username=os.getenv('QBIT_USERNAME', ''),
            qbit_password=os.getenv('QBIT_PASSWORD', ''),
            data_root=data_root,
            movie_root=os.getenv('MOVIE_ROOT', '/data/media/movies'),
            series_root=os.getenv('SERIES_ROOT') or default_series_root(data_root),
            sonarr_url=service_url(sonarr) if sonarr else '',
            sonarr_public_url=service_url(sonarr_public) if sonarr_public else '',
            sonarr_api_key=os.getenv('SONARR_API_KEY', ''),
            torrent_root=os.getenv('TORRENT_ROOT', '/data/torrents'),
            config_dir=os.getenv('CONFIG_DIR') or default_config_dir(),
            request_timeout=max(1, min(300, float(os.getenv('REQUEST_TIMEOUT', '30')))),
            app_username=os.getenv('APP_USERNAME', 'linkcheck'),
            app_password=os.getenv('APP_PASSWORD', ''),
            port=int(os.getenv('PORT', '8090')),
            repair_enabled=os.getenv('REPAIR_ENABLED', 'false').strip().lower() in {'true', '1', 'yes'},
            qui_url=service_url(qui) if qui else '',
            qui_api_key=os.getenv('QUI_API_KEY', ''),
            qui_instance_id=selected,
            torrent_backend=backend,
        )

    def public(self):
        shared = []
        if self.torrent_backend == 'qui':
            for name, value in (('QUI_URL', self.qui_url), ('QUI_API_KEY', self.qui_api_key),
                                ('QUI_INSTANCE_ID', self.qui_instance_id)):
                if not value:
                    shared.append(name)
        elif not self.qbit_url:
            shared.append('QBIT_URL')
        for key, path in [('DATA_ROOT', self.data_root), ('TORRENT_ROOT', self.torrent_root)]:
            if not Path(path).is_dir():
                shared.append(key + ' (Pfad nicht erreichbar)')
        missing = ([] if self.radarr_api_key else ['RADARR_API_KEY']) + shared
        if not Path(self.movie_root).is_dir():
            missing.append('MOVIE_ROOT (Pfad nicht erreichbar)')
        sonarr_missing = [name for name, value in (('SONARR_URL', self.sonarr_url),
                                                   ('SONARR_API_KEY', self.sonarr_api_key)) if not value]
        sonarr_missing.extend(shared)
        if self.sonarr_url:
            try:
                validate_series_root(Path(self.data_root), Path(self.series_root),
                                     Path(self.movie_root), Path(self.torrent_root))
            except ValueError as exc:
                sonarr_missing.append('SERIES_ROOT (' + str(exc) + ')')
            else:
                if not Path(self.series_root).is_dir():
                    sonarr_missing.append('SERIES_ROOT (Pfad nicht erreichbar)')
        return dict(radarr_url=self.radarr_url, radarr_public_url=self.radarr_public_url,
                    sonarr_url=self.sonarr_url, sonarr_public_url=self.sonarr_public_url or self.sonarr_url,
                    series_root=self.series_root, sonarr_configured=not sonarr_missing, sonarr_missing=sonarr_missing,
                    qbit_url=self.qbit_url, data_root=self.data_root, movie_root=self.movie_root,
                    torrent_root=self.torrent_root, configured=not missing, missing=missing,
                    repair_enabled=self.repair_enabled,
                    torrent_backend=self.torrent_backend,
                    manual_import_supported=self.torrent_backend in ('qbit', 'qui'),
                    qui_url=self.qui_url,
                    qui_configured=bool(self.qui_url and self.qui_api_key and self.qui_instance_id),
                    qui_instance_id=self.qui_instance_id)
