"""Validate a Sonarr series or season selection independently of episode file IDs."""

from .clients import ClientError


def validate_series_scope(scope):
    if (not isinstance(scope, dict) or set(scope) - {'season'} != {'series_id'}
            or type(scope['series_id']) is not int or not 1 <= scope['series_id'] <= 2147483647
            or 'season' in scope and (type(scope['season']) is not int or not 0 <= scope['season'] <= 9999)):
        raise ClientError('Eine eindeutige Sonarr-Serie und optional eine Staffel auswählen.')
    return dict(scope)


def in_scope(row, scope):
    return row.get('series_id') == scope['series_id'] and (
        'season' not in scope or row.get('season') == scope['season'])


def pack_in_scope(rows, scope):
    """Only matched packs may add specials to a nonempty season selection."""
    return any(in_scope(row, scope) for row in rows) and all(
        in_scope(row, scope) or (row.get('series_id') == scope['series_id'] and row.get('season') == 0)
        for row in rows)


def series_scope_title(row, scope):
    part = f"Staffel {scope['season']}" if 'season' in scope else 'Serie'
    return f"{row.get('series_title') or 'Sonarr'} · {part}"
