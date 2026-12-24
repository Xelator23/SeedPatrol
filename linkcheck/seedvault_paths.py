"""SeedVault media paths and qBittorrent AutoTMM destinations."""

from pathlib import Path
import re

from .clients import ClientError


VIDEO_EXTENSIONS = frozenset({'.mkv', '.mp4'})
_INVALID = 'Der Speicherpfad der Zielkategorie ist nicht eindeutig. In qBittorrent einen absoluten Pfad angeben.'


def _valid_part(part):
    # Reject anything that might be sanitized differently by the client.
    return (part and part == part.strip() and not part.endswith('.')
            and not re.search(r'[\\:*?"<>|\x00-\x1f\x7f\ud800-\udfff]', part)
            and len(part.encode('utf-8')) <= 255)


def _path(value):
    if not isinstance(value, str) or not value or len(value) > 4096 or value.startswith(('//', '\\')):
        raise ClientError(_INVALID)
    path = Path(value)
    parts = path.parts[1:] if path.anchor else path.parts
    if (path.anchor and not path.is_absolute()) or not path.parts or not all(map(_valid_part, parts)):
        raise ClientError(_INVALID)
    return path


def resolve_category_path(categories, preferences, destination):
    """Match SessionImpl::categorySavePath. Containment and filesystem checks belong to the caller."""
    move = preferences.get('torrent_changed_tmm_enabled') if isinstance(preferences, dict) else None
    if move is False:
        raise ClientError('Damit die automatische Verwaltung aktiv bleibt, in qBittorrent unter '
                          '„Wenn die Torrent-Kategorie geändert wird“ die Option „Torrent verschieben“ wählen.')
    if move is not True:
        raise ClientError('qBittorrent meldet keine eindeutige AutoTMM-Einstellung für den Kategoriewechsel.')
    if not isinstance(categories, dict) or not isinstance(destination, str) or destination not in categories:
        raise ClientError('Die Zielkategorie ist in qBittorrent nicht verfügbar.')
    parts = destination.split('/')
    if len(destination) > 255 or not all(map(_valid_part, parts)):
        raise ClientError(_INVALID)

    # In 5.1 use_subcategories can disable inheritance. Since 5.2 inheritance
    # is unconditional and the preference is absent. Only empty paths inherit.
    inherit = preferences.get('use_subcategories', True)
    for count in range(len(parts), 0, -1):
        name = '/'.join(parts[:count])
        if name not in categories:  # implicit parent with default options
            continue
        row = categories[name]
        if (not isinstance(row, dict) or row.get('name', name) != name
                or not isinstance(row.get('savePath'), str)):
            raise ClientError(_INVALID)
        if row['savePath']:
            path = _path(row['savePath']).joinpath(*parts[count:])
            if path.is_absolute():
                return str(path)
            # Even for a nested category, an explicit relative path starts
            # at the global save path, not at the configured parent.
            parts = path.parts
            break
        if count > 1 and type(inherit) is not bool:
            raise ClientError(_INVALID)
        if not inherit:
            break

    base = _path(preferences.get('save_path'))
    if not base.is_absolute():
        raise ClientError(_INVALID)
    return str(base.joinpath(*parts))
