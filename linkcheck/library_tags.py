"""Instance-specific qBittorrent rules. No native Arr tags or category changes."""

from contextlib import closing
import logging

from . import instances, library_tag_links, torrent_tags
from .clients import ClientError, create_torrent_client, MAX_TORRENT_TAG_CHARS


logger = logging.getLogger(__name__)


def active(scans, library):
    if library not in ('radarr', 'sonarr'):
        raise ClientError('Radarr oder Sonarr auswählen.')
    get_registry = getattr(getattr(scans, 'store', None), 'instance_registry', None)
    registry = get_registry() if callable(get_registry) else None
    if not isinstance(registry, dict):
        return dict(id='default', name='Standard')
    identity = registry['active_instances'][library]
    for row in registry['instances'][library]:
        if row['id'] == identity:
            return row
    raise ClientError('Die aktive Instanz ist nicht mehr verfügbar.')


def rules(scans, library):
    return instances.tag_rules(active(scans, library))


def binding(scans, library):
    row = active(scans, library)
    rule = instances.tag_rules(row)
    return (row['id'], rule['add_tags'], rule['remove_tags']) if any(rule.values()) else None


def notice(scans, library):
    rule = rules(scans, library)
    details = []
    for key, label in [('add_tags', 'Hinzufügen'), ('remove_tags', 'Entfernen')]:
        if rule[key]:
            details.append(label + ' · ' + ', '.join(rule[key]))
    if not details:
        return ''
    return 'qBittorrent-Tags nach vollständiger Verlinkung. ' + ' · '.join(details)


def import_tags(scans, library, selected):
    """Apply instance defaults to new imports. The client's normal preflight validates names."""
    rule = rules(scans, library)
    if not any(rule.values()):
        return selected
    if not torrent_tags.valid_names(selected):
        raise ClientError('Ungültige Tag-Auswahl.')
    merged = [tag for tag in dict.fromkeys(selected + rule['add_tags']) if tag not in rule['remove_tags']]
    if len(merged) > 100 or len(', '.join(merged)) > MAX_TORRENT_TAG_CHARS:
        raise ClientError('Zu viele qBittorrent-Tags für den Import ausgewählt.')
    return merged


def prepare(qbit, rule, rows, blocked):
    """Freeze exact additions and removals. Never accept a client-supplied hash or delta."""
    if not set(rule['add_tags']).issubset(qbit.tags()):
        raise ClientError('Ein hinzuzufügender Tag fehlt in qBittorrent. Bitte die Instanzregeln prüfen.')
    entries, unchanged, skipped = [], 0, 0
    for row in rows:
        if row['hash'] in blocked:
            skipped += 1
            continue
        planned = torrent_tags.delta(row, rule['add_tags'], rule['remove_tags'])
        if planned['add'] or planned['remove']:
            entries.append(dict(row, tag_plan=planned, infohash=row['hash']))
        else:
            unchanged += 1
    return entries, unchanged, skipped


def execute(scans, library, qbit, entries, blocked, progress=None):
    """Failures are isolated per torrent. A later preview sees only remaining changes."""
    applied, errors = 0, []
    for number, entry in enumerate(entries, 1):
        if progress:
            progress(dict(current=number, total=len(entries), detail='qBittorrent-Tags werden geprüft'))
        try:
            if entry['hash'] in blocked:
                raise ClientError('Für diesen Torrent ist ein anderer Vorgang offen.')
            torrent_tags.apply(qbit, entry, lambda: library_tag_links.verify(scans.config, qbit, library, entry))
            applied += 1
        except ClientError as error:
            errors.append(dict(name=entry['name'], message=str(error)))
    return dict(applied=applied, skipped=len(errors), errors=errors)


def apply_linked(scans, library, pairs):
    """A completed repair or replacement remains successful even if tagging failed."""
    try:
        if not pairs or not getattr(scans.config, 'repair_enabled', False):
            return ''
        rule = rules(scans, library)
        if not any(rule.values()):
            return ''
        snapshot = scans.store.snapshot(library)
        with closing(create_torrent_client(scans.config)) as qbit:
            qbit.login()
            rows, skipped = library_tag_links.collect(scans.config, qbit, library, snapshot, pairs=pairs)
            blocked = scans.tag_blocked() if hasattr(scans, 'tag_blocked') else set()
            entries, unchanged, pending = prepare(qbit, rule, rows, blocked)
            result = execute(scans, library, qbit, entries, blocked)
        message = f"qBittorrent-Tags · {result['applied']} geändert, {unchanged} unverändert."
        if skipped or pending:
            message += f" {skipped + pending} wegen offener Vorgänge oder unvollständiger Verlinkung übersprungen."
        if result['errors']:
            message += f" {len(result['errors'])} nicht bestätigt. Bitte „Tags abgleichen“ ausführen."
        return message
    except Exception as error:
        logger.warning('Automatic qBittorrent tag update unconfirmed (%s)', type(error).__name__)
        return 'qBittorrent-Tags nicht bestätigt. Bitte „Tags abgleichen“ ausführen.'
