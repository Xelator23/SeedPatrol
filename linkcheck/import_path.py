"""Read-only path suggestions from explicit categories and Qui tracker layout."""

from pathlib import Path
import re


def tracker_folder(name):
    """Qui v1.37.0 pathutil.SanitizePathSegment, without filename guessing."""
    result = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '', name).rstrip('. ')
    if not result:
        return '_'
    base = result.split('.', 1)[0].rstrip(' ').upper()
    if (base in {'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$'}
            or re.fullmatch(r'(?:COM|LPT)[1-9¹²³]', base)):
        return '_' + result
    return result


def _allowed_path(value, root):
    if (not isinstance(value, str) or not value or len(value) > 4096
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        return None
    path, boundary = Path(value), Path(root)
    if (not path.is_absolute() or not boundary.is_absolute() or '..' in path.parts
            or not path.is_relative_to(boundary)):
        return None
    return path


def category_suggestion(config, category, connection_id, options):
    """Return a final category/no-category result, or None for Qui fallback."""
    result = dict(save_path='', source='none', message='', connection_id=connection_id,
                  category=category, tracker_name='')
    if not category:
        return dict(result, message='Keine Kategorie gewählt. Den Zielpfad ausdrücklich angeben.')
    matches = [row for row in options.get('categories', []) if row.get('name') == category]
    if len(matches) != 1:
        return dict(result, message='Die gewählte Kategorie ist nicht mehr eindeutig verfügbar. Optionen neu laden.')
    configured = matches[0].get('save_path')
    if configured == '':
        return None
    path = _allowed_path(configured, config.torrent_root)
    if path is None:
        return dict(result, message='Der Kategoriepfad ist nicht absolut oder liegt außerhalb von TORRENT_ROOT. Zielpfad manuell angeben.')
    return dict(result, save_path=str(path), source='category',
                message='Zielpfad aus der aktuell gemeldeten Kategorie übernommen.')


def tracker_suggestion(config, category, connection_id, layout, *, groups=None, hosts=None):
    result = dict(save_path='', source='none', message='', connection_id=connection_id,
                  category=category, tracker_name='')
    def unavailable(message):
        return dict(result, message=message)
    if getattr(config, 'torrent_backend', 'qbit') != 'qui':
        return unavailable('Die Kategorie meldet keinen Zielpfad. Einen Zielpfad ausdrücklich angeben.')
    if (not isinstance(layout, dict) or layout.get('instance_id') != config.qui_instance_id
            or layout.get('enabled') is not True or layout.get('dir_preset') != 'by-tracker'):
        return unavailable('Für die gewählte Qui-Instanz ist kein aktives Tracker-Linkverzeichnis bestätigt. Zielpfad manuell angeben.')
    roots = layout.get('base_dirs')
    if not isinstance(roots, list) or len(roots) != 1:
        return unavailable('Qui meldet keinen eindeutigen Link-Basisordner. Zielpfad manuell angeben.')
    root = _allowed_path(roots[0], config.torrent_root)
    if root is None:
        return unavailable('Der Qui-Link-Basisordner liegt nicht sicher innerhalb von TORRENT_ROOT. Zielpfad manuell angeben.')
    catalog = layout.get('customizations')
    if not isinstance(catalog, list):
        return unavailable('Die Qui-Tracker-Zuordnung ist nicht verfügbar. Zielpfad manuell angeben.')
    if groups is not None:
        if not isinstance(groups, list) or len(groups) != 1:
            return unavailable('Der Suchtreffer ist mehreren Trackern oder keinem eindeutigen Tracker zugeordnet. Zielpfad manuell angeben.')
        group = groups[0]
        matches = [row for row in catalog if group.get('id') == f"qui:{row.get('id')}"
                   and set(group.get('hosts', [])) == set(row.get('hosts', []))]
    else:
        domains = set(hosts or [])
        matches = [row for row in catalog if domains and domains.issubset(set(row.get('hosts', [])))]
    if len(matches) != 1:
        return unavailable('Die Torrent-Tracker passen nicht eindeutig zu einer aktuellen Qui-Tracker-Zusammenfassung. Zielpfad manuell angeben.')
    selected = matches[0]
    name = selected.get('name')
    if not isinstance(name, str) or not name or len(name) > 255:
        return unavailable('Qui meldet keinen verwendbaren Tracker-Anzeigenamen. Zielpfad manuell angeben.')
    segment = tracker_folder(name)
    # Distinct Qui customizations must not silently collapse into one directory.
    if any(row is not selected and isinstance(row.get('name'), str)
           and tracker_folder(row['name']).casefold() == segment.casefold() for row in catalog):
        return unavailable('Mehrere Qui-Tracker ergeben denselben Ordnernamen. Zielpfad manuell angeben.')
    path = _allowed_path(str(root / segment), config.torrent_root)
    if path is None or path == root:
        return unavailable('Der abgeleitete Trackerpfad ist nicht sicher verwendbar. Zielpfad manuell angeben.')
    return dict(result, save_path=str(path), source='qui_tracker', tracker_name=name,
                message='Zielpfad aus Qui-Link-Basisordner und bestätigtem Tracker abgeleitet. Die Importprüfung kontrolliert den Pfad erneut.')
