"""Validated connection overrides; secrets never enter the public settings shape."""

from dataclasses import replace
from pathlib import Path

from .config import (default_series_root, optional_instance_id, service_url, validate_series_root,
                     validate_torrent_backend)


PUBLIC_FIELDS = ('radarr_url', 'radarr_public_url', 'qbit_url', 'qbit_username',
                 'sonarr_url', 'sonarr_public_url', 'series_root',
                 'data_root', 'movie_root', 'torrent_root', 'repair_enabled',
                 'qui_url', 'qui_instance_id', 'torrent_backend')
SECRET_FIELDS = ('radarr_api_key', 'sonarr_api_key', 'qbit_password', 'qui_api_key')
SETTINGS_FIELDS = PUBLIC_FIELDS + SECRET_FIELDS
SHARED_PROOF_FIELDS = ('data_root', 'torrent_root', 'torrent_backend')
PROOF_FIELDS = ('radarr_url', 'radarr_public_url', 'radarr_api_key', 'movie_root')
SONARR_PROOF_FIELDS = ('sonarr_url', 'sonarr_public_url', 'sonarr_api_key', 'series_root')
BACKEND_PROOF_FIELDS = {'qbit': ('qbit_url', 'qbit_username', 'qbit_password'),
                        'qui': ('qui_url', 'qui_api_key', 'qui_instance_id')}


def settings_values(config):
    return {key: getattr(config, key) for key in SETTINGS_FIELDS}


def public_settings(config):
    return {'settings': {key: getattr(config, key) for key in PUBLIC_FIELDS},
            'secrets': {key + '_configured': bool(getattr(config, key)) for key in SECRET_FIELDS}}


def _absolute_path(value):
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Datenpfade müssen absolut sein und dürfen keine übergeordneten Pfadsegmente enthalten.')
    try:
        return str(path.resolve(strict=False))
    except (OSError, RuntimeError, ValueError):
        raise ValueError('Datenpfad kann nicht sicher aufgelöst werden.') from None


def apply_settings(config, values, *, stored=False):
    """Create a fresh frozen Config, retaining blank draft secrets unless cleared."""
    clear_fields = {'clear_' + key for key in SECRET_FIELDS}
    if not isinstance(values, dict) or set(values) - set(SETTINGS_FIELDS) - clear_fields:
        raise ValueError('Unbekannte oder ungültige Einstellungen.')
    changes = {}
    for key, value in values.items():
        if key == 'torrent_backend':
            changes[key] = validate_torrent_backend(value)
            continue
        if key == 'qui_instance_id':
            changes[key] = optional_instance_id(value)
            continue
        if key == 'repair_enabled' or key in clear_fields:
            if type(value) is not bool:
                raise ValueError('Schalter müssen true oder false sein.')
            if key == 'repair_enabled':
                changes[key] = value
            continue
        if (not isinstance(value, str) or len(value) > 4096
                or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError('Einstellungswerte müssen gültige Texte ohne Steuerzeichen sein.')
        if key in SECRET_FIELDS:
            if values.get('clear_' + key) and value:
                raise ValueError('Zugangsdaten entweder ersetzen oder löschen.')
            if value or stored:
                changes[key] = value
        elif key.endswith('_url'):
            optional = key in ('qui_url', 'qbit_url', 'sonarr_url', 'sonarr_public_url')
            changes[key] = '' if optional and not value.strip() else service_url(value)
        elif key.endswith('_root'):
            changes[key] = '' if key == 'series_root' and not value.strip() else _absolute_path(value.strip())
        else:
            changes[key] = value.strip()
    for key in SECRET_FIELDS:
        if values.get('clear_' + key):
            changes[key] = ''
    # Older saved settings may override DATA_ROOT but predate Sonarr.
    if ('data_root' in changes and 'series_root' not in changes
            and config.series_root == default_series_root(config.data_root)):
        changes['series_root'] = default_series_root(changes['data_root'])
    candidate = replace(config, **changes)
    validate_torrent_backend(candidate.torrent_backend)
    if candidate.torrent_backend == 'qbit' and not candidate.qbit_url:
        raise ValueError('Für die direkte Torrent-Verbindung ist eine qBittorrent-Adresse erforderlich.')
    # Validate the complete root relationship, including unchanged fields. Existing
    # files need not be mounted yet, so the UI can save a new Docker mapping.
    roots = {key: Path(_absolute_path(getattr(candidate, key)))
             for key in ('data_root', 'movie_root', 'torrent_root')}
    if any(not roots[key].is_relative_to(roots['data_root']) for key in ('movie_root', 'torrent_root')):
        raise ValueError('Film- und Torrentpfad müssen innerhalb des Datenpfads liegen.')
    if candidate.series_root:
        series = Path(_absolute_path(candidate.series_root))
        if not series.is_relative_to(roots['data_root']):
            raise ValueError('Der Serienordner muss innerhalb des Datenpfads liegen.')
    if candidate.sonarr_url:
        if not candidate.series_root:
            raise ValueError('Für Sonarr ist ein Serienordner erforderlich.')
        validate_series_root(roots['data_root'], series, roots['movie_root'], roots['torrent_root'])
    return candidate


def _proof_changed(previous, current, library_fields):
    fields = library_fields + SHARED_PROOF_FIELDS + BACKEND_PROOF_FIELDS[validate_torrent_backend(current.torrent_backend)]
    return any(getattr(previous, key) != getattr(current, key) for key in fields)


def proof_changed(previous, current):
    return _proof_changed(previous, current, PROOF_FIELDS)


def sonarr_proof_changed(previous, current):
    return _proof_changed(previous, current, SONARR_PROOF_FIELDS)
