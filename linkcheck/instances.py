"""Named Arr connections. Only the active pair is projected onto the worker Config."""

from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from .config import validate_series_root
from .torrent_tags import valid_names
from .settings import (PROOF_FIELDS, SONARR_PROOF_FIELDS, apply_settings, proof_changed,
                       sonarr_proof_changed)


FIELDS = {'radarr': PROOF_FIELDS, 'sonarr': SONARR_PROOF_FIELDS}
TAG_FIELDS = ('add_tags', 'remove_tags')


def tag_rules(row, previous=None):
    """Omitted values preserve existing rules, explicit empty lists clear them."""
    result = {k: row.get(k, (previous or {}).get(k, [])) for k in TAG_FIELDS}
    if not all(valid_names(v) for v in result.values()):
        raise ValueError('Bitte höchstens 100 verschiedene, gültige qBittorrent-Tags pro Auswahl angeben.')
    if set(result['add_tags']).intersection(result['remove_tags']):
        raise ValueError('Denselben qBittorrent-Tag nur hinzufügen oder entfernen.')
    return result


def connection(library, row):
    return {field: row[field] for field in FIELDS[library]}


def _row(config, library, identity, name):
    return dict(id=identity, name=name, **{k: getattr(config, k) for k in FIELDS[library]})


def initial(config):
    return dict(instances={k: [_row(config, k, 'default', 'Standard')] for k in FIELDS},
                active_instances={k: 'default' for k in FIELDS}, revision='default')


def resolve(config, registry, targets):
    """Resolve server-owned IDs without changing the libraries selected in the sidebar."""
    if not isinstance(targets, dict) or set(targets) != FIELDS.keys():
        raise ValueError('Bitte für beide Bibliotheken eine Instanz wählen.')
    if targets == registry['active_instances']:
        return config
    fields = {}
    for library, identity in targets.items():
        row = next((r for r in registry['instances'][library] if r['id'] == identity), None)
        if not row:
            raise ValueError('Die gewählte Instanz ist nicht mehr verfügbar.')
        fields.update(connection(library, row))
    return replace(config, **fields)


def public(registry, *, details=False):
    result = {}
    for library, rows in registry['instances'].items():
        key = library + '_api_key'
        result[library] = []
        for row in rows:
            item = dict(id=row['id'], name=row['name'])
            if details:
                item.update(connection(library, row))
                item.update(tag_rules(row))
                item[key + '_configured'] = bool(item.pop(key))
            result[library].append(item)
    return dict(instances=result, active_instances=registry['active_instances'],
                instance_revision=registry['revision'])


def _name(value):
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= 48
            or not value.isprintable()):
        raise ValueError('Jede Instanz benötigt einen Namen mit höchstens 48 Zeichen.')
    return value.strip()


def _edit_library(config, library, rows, registry):
    active = registry['active_instances'][library]
    saved = {row['id']: row for row in registry['instances'][library]}
    if not isinstance(rows, list):
        raise ValueError('Ungültige Instanzliste.')
    result, names, ids = [], set(), set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Ungültige Instanz.')
        identity = row['id'] if 'id' in row else uuid4().hex
        if (not isinstance(identity, str) or ('id' in row and identity not in saved) or identity in ids):
            raise ValueError('Unbekannte oder doppelte Instanz. Bitte Einstellungen neu laden.')
        name = _name(row.get('name'))
        if name.casefold() in names:
            raise ValueError('Instanznamen müssen pro Dienst eindeutig sein.')
        names.add(name.casefold())
        ids.add(identity)
        tags = tag_rules(row, saved.get(identity))
        row = {k: v for k, v in row.items() if k not in TAG_FIELDS}
        if identity == active:
            if set(row) != {'id', 'name'}:
                raise ValueError('Die aktive Instanz über die Verbindungsfelder bearbeiten.')
            result.append(dict(_row(config, library, identity, name), **tags))
            continue
        url, browser, secret, root = FIELDS[library]
        if set(row) - {'id', 'name', url, browser, secret, root} or not {url, browser, root} <= set(row):
            raise ValueError('Die Verbindungsdaten der Instanz sind unvollständig.')
        values = {k: row[k] for k in (url, browser, root)}
        if library == 'radarr' and not values[browser]:
            values[browser] = values[url]
        previous = saved.get(identity)
        key = row.get(secret, '')
        if not previous and not all(isinstance(v, str) and v.strip() for v in (key, values[url], values[root])):
            raise ValueError('Für eine neue Instanz sind API-Adresse, API-Key und Medienordner erforderlich.')
        if previous and key == '':
            key = previous[secret]
        # A blank key must never inherit the other instance's credentials.
        candidate = apply_settings(config, {**values, secret: key}, stored=True)
        if previous and previous[secret] and not row.get(secret) and getattr(candidate, url) != previous[url]:
            raise ValueError('Für eine geänderte API-Adresse den API-Key erneut eingeben.')
        result.append(dict(_row(candidate, library, identity, name), **tags))
    if active not in ids:
        raise ValueError('Vor dem Entfernen bitte eine andere Instanz auswählen.')
    return result


def draft(config, registry, data):
    if not isinstance(data, dict):
        raise ValueError('Ungültige Einstellungen.')
    values = data.copy()
    supplied = values.pop('instances', {})
    if not isinstance(supplied, dict) or set(supplied) - FIELDS.keys():
        raise ValueError('Ungültige Instanzliste.')
    updated = apply_settings(config, values)
    instances = {}
    for library in FIELDS:
        active = registry['active_instances'][library]
        url, _, key, _ = FIELDS[library]
        if ((library in supplied or len(registry['instances'][library]) > 1)
                and getattr(updated, url) and getattr(config, url) != getattr(updated, url)
                and getattr(updated, key) and not values.get(key)):
            raise ValueError('Für eine geänderte API-Adresse den API-Key erneut eingeben.')
        rows = supplied.get(library)
        if library not in supplied:
            rows = [dict(id=r['id'], name=r['name']) if r['id'] == active else r
                    for r in registry['instances'][library]]
        instances[library] = _edit_library(updated, library, rows, registry)
        # The editor renders the active connection first. Preserve sidebar order
        # across edits, and append new rows in the order they were entered.
        order = {row['id']: index for index, row in enumerate(registry['instances'][library])}
        instances[library].sort(key=lambda row: order.get(row['id'], len(order)))
    # A switch of either library must be possible independently, including
    # combinations of two connections that are currently both inactive.
    for movie in instances['radarr']:
        for series in instances['sonarr']:
            if series['sonarr_url']:
                validate_series_root(Path(updated.data_root), Path(series['series_root']),
                                     Path(movie['movie_root']), Path(updated.torrent_root))
    return updated, dict(registry, instances=instances, revision=uuid4().hex)


def switch(config, registry, data):
    if (not isinstance(data, dict) or set(data) != {'library', 'id'}
            or data['library'] not in ('radarr', 'sonarr')):
        raise ValueError('Bibliothek und Instanz auswählen.')
    library = data['library']
    row = next((r for r in registry['instances'][library] if r['id'] == data['id']), None)
    if not row:
        raise ValueError('Diese Instanz ist nicht mehr verfügbar.')
    selected = {**registry['active_instances'], library: row['id']}
    updated = resolve(config, registry, selected)
    return updated, dict(registry, active_instances=selected, revision=uuid4().hex)


def discarded(config, updated, before, after):
    """Invalidate changed proofs, including inactive ones when shared settings change."""
    for library, changed in [('radarr', proof_changed), ('sonarr', sonarr_proof_changed)]:
        rows = {r['id']: r for r in after['instances'][library]}
        for row in before['instances'][library]:
            identity = row['id']
            if (identity not in rows or
                    changed(replace(config, **connection(library, row)),
                            replace(updated, **connection(library, rows[identity])))):
                yield library, identity
