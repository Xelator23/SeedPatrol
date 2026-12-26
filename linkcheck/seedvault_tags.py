"""SeedVault source selection and reviewed, per-torrent tag changes."""

from .clients import ClientError
from .torrent_tags import apply, changes, confirmed, delta, guard, parse, valid_names


MODES = ('categories', 'tags', 'any', 'both')
OPTIONS = {'tags', 'source_mode'} | {
    f'{library}_{field}' for library in ('radarr', 'sonarr')
    for field in ('keep_category', 'add_tags', 'remove_tags')
}


def validate(settings):
    mode = settings.get('source_mode', 'categories')
    names = settings.get('tags', [])
    if (mode not in MODES or not valid_names(names) or (mode == 'categories' and names)
            or (mode == 'tags' and settings['categories'])):
        raise ClientError('Quellkategorien, Tags und Auswahlmodus prüfen.')
    for library in ('radarr', 'sonarr'):
        keep = settings.get(library + '_keep_category', False)
        destination = settings[library + '_category']
        add = settings.get(library + '_add_tags', [])
        remove = settings.get(library + '_remove_tags', [])
        if type(keep) is not bool or (keep and destination):
            raise ClientError('Zielkategorie wählen oder die aktuelle Kategorie beibehalten.')
        if not valid_names(add) or not valid_names(remove) or set(add).intersection(remove):
            raise ClientError('Gültige Tags auswählen. Einen Tag nur hinzufügen oder entfernen.')
        if (add or remove) and not (keep or destination):
            raise ClientError('Tag-Änderungen erfordern eine aktivierte Übernahme.')


def ready(settings):
    cats, tags = bool(settings['categories']), bool(settings.get('tags'))
    mode = settings.get('source_mode', 'categories')
    if mode == 'categories':
        return cats
    if mode == 'tags':
        return tags
    return mode in ('any', 'both') and cats and tags


def scope(settings):
    """Only store the effective source rules. Presets and write options are independent."""
    mode = settings.get('source_mode', 'categories')
    if mode == 'categories':
        return None
    return dict(mode=mode, tags=sorted(settings.get('tags', [])),
                excluded=sorted({settings.get(k + '_category') for k in ('radarr', 'sonarr')} - {'', None}))


def matches(settings, torrent):
    category = torrent.get('category')
    if not isinstance(category, str):
        return False
    by_category = category in settings['categories']
    mode = settings.get('source_mode', 'categories')
    if mode == 'categories':
        return by_category
    if category and category in (settings.get('radarr_category'), settings.get('sonarr_category')):
        return False
    by_tag = bool(set(settings.get('tags', [])).intersection(parse(torrent)))
    if mode == 'tags':
        return by_tag
    if mode == 'both':
        return by_category and by_tag
    return mode == 'any' and (by_category or by_tag)


def plan(settings, library, torrent, complete):
    """Never allow a retry to add a tag change that was not in the preview."""
    add = settings.get(library + '_add_tags', []) if complete else []
    remove = settings.get(library + '_remove_tags', []) if complete else []
    if not add and not remove and not scope(settings):
        return None
    return delta(torrent, add, remove)


def check_policy(settings, proof):
    planned = proof.get('tag_plan')
    library = proof['title']['library']
    original = dict(category=proof['category'], tags=', '.join(planned['original']) if planned else '')
    if not matches(settings, original):
        raise ClientError('Der Torrent gehört nicht mehr zur ursprünglichen SeedVault-Auswahl.')
    if planned and (not set(planned['add']).issubset(settings.get(library + '_add_tags', []))
                    or not set(planned['remove']).issubset(settings.get(library + '_remove_tags', []))):
        raise ClientError('Die bestätigten Tag-Änderungen sind nicht mehr eingestellt. Auswahl prüfen.')
