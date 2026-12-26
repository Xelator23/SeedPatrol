"""A reviewed transfer is bound to one torrent and one title, never to a category alone."""

from collections import defaultdict
from contextlib import closing
from pathlib import Path, PurePosixPath
import logging
import time

from . import seedvault_arr as arr
from . import seedvault_links as links
from . import seedvault_move as move
from . import seedvault_naming as naming
from . import seedvault_tags as tags
from .clients import ClientError
from .repair_plan import _sample, _STABLE_STATES, _VIDEO
from .scanner import _complete, _check_cancel, _torrent_path
from .seedvault_scan import _disc

logger = logging.getLogger(__name__)


def message(error):
    if isinstance(error, ClientError):
        return str(error)
    logger.warning('SeedVault operation failed (%s)', type(error).__name__)
    return 'Übernahme nicht bestätigt. Verbindung, Speicherpfade und Schreibrechte prüfen.'


def _selection(row):
    return {k: row.get(k) for k in ('profile_id', 'root', 'series_type')}


def group(snapshot, request_items):
    """Join server-owned evidence only. Reject competing versions of the same episode."""
    items = {i['id']: i for i in snapshot['items']}
    groups, choices, overlaps = defaultdict(list), defaultdict(list), defaultdict(set)
    invalid = set()
    for data in request_items:
        item = items.get(data['id'])
        if not item or not item['ready'] or item['status'] not in ('missing', 'unlisted', 'copy'):
            raise ClientError('Die Auswahl ist nicht mehr verfügbar. Erneut abgleichen.')
        key = item['key']
        group_id = (item['hash'], key)
        groups[group_id].append((item, data))
        if not item['arr_id']:
            choices[key].append(_selection(data))
        for ep in item['episodes'] or [None]:
            target = (key, item['season'], ep)
            if overlaps[target]:
                invalid.update(overlaps[target])
                invalid.add(group_id)
            overlaps[target].add(group_id)
    for item in snapshot['items']:
        group_id = (item['hash'], item['key'])
        if group_id in groups and item['status'] == 'linked':
            groups[group_id].append((item, {}))
    for group_id, rows in groups.items():
        settings = choices[group_id[1]]
        issue = ''
        if group_id in invalid:
            issue = 'Mehrere Versionen für denselben Film oder dieselbe Folge gewählt. Eine Version auswählen.'
        elif settings and any(s != settings[0] for s in settings):
            issue = 'Für alle Folgen derselben Serie ein gemeinsames Profil und Ziel auswählen.'
        yield rows, issue


def _torrent(qbit, infohash, categories, save_path=None):
    torrent = qbit.torrent_by_hash(infohash)
    return _validate_torrent(torrent, infohash, categories, save_path)


def _validate_torrent(torrent, infohash, categories, save_path):
    if (not torrent or torrent.get('hash', '').lower() != infohash or torrent.get('category') not in categories
            or not torrent.get('save_path') or save_path and Path(torrent['save_path']) != Path(save_path)
            or torrent.get('state') not in _STABLE_STATES or not _complete(torrent, {'progress': 1})):
        raise ClientError('Torrent, Speicherort, Kategorie oder vollständiger Download nicht bestätigt.')
    return torrent


def _whole(torrent, files, videos):
    expected = {v['source']: v['size'] for v in videos}
    seen = set()
    for f in files:
        relative = PurePosixPath(f['name'].replace('\\', '/'))
        if _disc(relative, torrent.get('name', '')):
            return False
        if relative.suffix.lower() not in _VIDEO or _sample(relative):
            continue
        path = str(_torrent_path(torrent['save_path'], f['name']))
        if (path in seen or expected.get(path) != f.get('size') or f.get('priority') == 0
                or not _complete(torrent, f)):
            return False
        seen.add(path)
    return seen == set(expected)


def _guard(imports, infohash, videos, files):
    active = [f for f in files if f['action'] != 'skip']
    with imports.scans.lock:
        imports._check_enabled(plan=dict(library=videos[0]['library'], infohash=infohash,
                                         movie_id=videos[0].get('movie_id'), files=active,
                                         episode_files=[v.get('movie_id') for v in videos]))


def _plan(imports, settings, qbit, client, rows, created, cancel):
    item = rows[0][0]
    config, library = imports.config, item['library']
    category = item['category']
    keep = settings.get(library + '_keep_category', False)
    destination = category if keep else settings[library + '_category']
    available = qbit.categories()
    if not keep and (not destination or destination not in available or destination in settings['categories']):
        raise ClientError('Bitte zuerst eine verfügbare Zielkategorie in Settings → SeedVault auswählen.')
    if category and category not in available:
        raise ClientError('Die Quellkategorie ist nicht mehr verfügbar.')
    torrent = _torrent(qbit, item['hash'], {category})
    if item.get('inferred_movie') and torrent.get('name') != item['torrent']:
        raise ClientError('Der Torrentname hat sich geändert. Erneut abgleichen.')
    if not tags.matches(settings, torrent):
        raise ClientError('Der Torrent passt nicht mehr zur Quellauswahl. Erneut abgleichen.')
    choices = arr.options(client, config, library)
    title, videos, metadata = arr.prepare(client, config, rows, choices, created)
    _check_cancel(cancel)
    files = qbit.files(item['hash'])
    save = torrent['save_path']
    plan = links.plan_links(config, videos, files, save, cancel)
    _guard(imports, item['hash'], videos, plan)
    complete = _whole(torrent, files, videos)
    if item.get('inferred_movie') and not complete:
        raise ClientError('Der Torrent enthält keinen eindeutigen Einzelfilm mehr. Erneut abgleichen.')
    tag_plan = tags.plan(settings, library, torrent, complete)
    if tag_plan and (tag_plan['add'] or tag_plan['remove']):
        if not set(tag_plan['add'] + tag_plan['remove']).issubset(qbit.tags()):
            raise ClientError('Ein ausgewählter Tag ist in qBittorrent nicht mehr verfügbar.')
    auto = torrent.get('auto_tmm')
    category_path, warning = None, ''
    if not complete:
        warning = 'Die Auswahl deckt nicht den ganzen Torrent ab. Kategorie und Tags bleiben erhalten.'
    elif keep:
        warning = 'Kategorie und Speicherort bleiben erhalten.'
    elif auto is True:
        try:
            target = qbit.category_target(destination)
            move.preflight(config, save, target, files)
        except ClientError as error:
            warning = 'Kategoriewechsel bleibt offen. ' + str(error)
        else:
            category_path = target
            warning = ('Automatische Torrentverwaltung bleibt aktiv. '
                       + ('Der Speicherort bleibt gleich.' if Path(save) == Path(target) else
                          f'qBittorrent verschiebt die Torrent-Dateien nach „{target}“.'))
    elif auto is not False:
        warning = 'Torrentverwaltung unbekannt. Der Kategoriewechsel bleibt offen.'
    return dict(infohash=item['hash'], category=category, destination=destination, save_path=save,
                keep_category=keep, tag_plan=tag_plan,
                auto_tmm=auto, category_path=category_path,
                naming=naming.plan_rules(client, title, plan),
                title=title, videos=videos, metadata=metadata, files=plan, complete=complete, warning=warning)


def preview(imports, settings, qbit, rows, issue, cancel):
    item = rows[0][0]
    library = item['library']
    entry = dict(id=item['id'], title=item['title'], source=item['source'], target=item['target'],
                 library=library, category=item['category'], destination=settings[library + '_category'],
                 files=[], error=issue)
    if issue:
        return entry, None
    try:
        with closing(arr.client_for(imports.config, library)) as client:
            plan = _plan(imports, settings, qbit, client, rows, {}, cancel)
        tag_plan = plan['tag_plan'] or {}
        entry.update(plan['title'], target=plan['videos'][0]['target'], warning=plan['warning'],
                     destination=plan['destination'], complete=plan['complete'], keep_category=plan['keep_category'],
                     add_tags=tag_plan.get('add', []), remove_tags=tag_plan.get('remove', []),
                     files=list(naming.preview_files(plan)))
        if item.get('inferred_movie'):
            entry['inferred_movie'] = item.get('display_title') or item['inferred_movie']
            if item.get('torrent_year'):
                entry['torrent_year'] = item['torrent_year']
            if item.get('review_movie'):
                entry['review_movie'] = True
        return entry, (rows, plan)
    except Exception as error:
        _check_cancel(cancel)
        entry['error'] = message(error)
        return entry, None


def apply(imports, settings, qbit, prepared, created, cancel):
    rows, reviewed = prepared
    key, library = rows[0][0]['key'], rows[0][0]['library']
    with closing(arr.client_for(imports.config, library)) as client:
        plan = _plan(imports, settings, qbit, client, rows, created, cancel)
        title, videos = plan['title'], plan['videos']
        # A previous pack in this batch may have just registered the same series.
        expected = dict(reviewed['title'], arr_id=created[key]['arr_id']) if key in created else reviewed['title']
        if title != expected or any(plan[k] != reviewed[k] for k in
                ('infohash', 'category', 'destination', 'save_path', 'auto_tmm', 'category_path',
                 'files', 'complete', 'warning', 'naming', 'tag_plan', 'keep_category')):
            raise ClientError('Der Plan hat sich geändert. Bitte eine neue Vorschau erstellen.')
        if plan['tag_plan']:
            tags.guard(_torrent(qbit, plan['infohash'], {plan['category']}, plan['save_path']), plan['tag_plan'])
        if not title['arr_id']:
            title = arr.create(client, title, plan['metadata'])
            created[key] = title
            arr.confirm(client, title, videos, wait=True)
        current = _torrent(qbit, plan['infohash'], {plan['category']}, plan['save_path'])
        tags.guard(current, plan['tag_plan'])
        rule = plan['naming'] if plan['naming'] and plan['naming']['enabled'] else None
        initial = naming.initial_files(plan['files']) if rule else plan['files']
        links.apply_links(imports.config, initial, cancel)
        if not plan['complete'] and not rule:
            arr.rescan(client, title)
            arr.confirm(client, title, videos, verified=True, wait=True)
            links.verify_links(imports.config, plan['files'])
            return None
        # A retry resumes at naming or category confirmation, never at title creation.
        return dict(infohash=plan['infohash'], save_path=plan['save_path'], category=plan['category'],
                    keep_category=plan['keep_category'], tag_plan=plan['tag_plan'],
                    auto_tmm=plan['auto_tmm'], category_path=plan['category_path'],
                    complete=plan['complete'], naming=rule,
                    destination=plan['destination'], title=title, files=plan['files'],
                    videos=[{k: v.get(k) for k in ('library', 'movie_id', 'source', 'size', 'target',
                                                   'season', 'episodes')} for v in videos])


def pending_movie(proof):
    return (proof['title']['library'] == 'radarr' and bool(proof.get('naming'))
            and proof.get('complete', True) and len(proof['videos']) == 1)


def _check_files(torrent, files, targets):
    with links._errors():
        catalog = links._catalog(files, Path(torrent['save_path']))
    for item in targets:
        if item['action'] == 'skip':
            continue
        row = catalog.get(Path(item['source']))
        if (not row or row.get('size') != item['size'] or row.get('priority') == 0
                or not _complete(torrent, row)):
            raise ClientError('Die Torrent-Dateien sind am aktuellen Speicherort nicht vollständig bestätigt.')


def _check_destination(settings, proof):
    library = proof['title']['library']
    keep = settings.get(library + '_keep_category', False)
    destination = proof['destination']
    if (keep != proof.get('keep_category', False)
            or (keep and destination != proof['category'])
            or (not keep and (not destination or destination in settings['categories']
                              or destination != settings[library + '_category']))):
        raise ClientError('Die Kategorien haben sich geändert. Ursprüngliche Auswahl prüfen.')
    tags.check_policy(settings, proof)


def completed_movie(config, settings, qbit, proof):
    """A later run may have completed this torrent under a different retry ID."""
    source, destination = proof['category'], proof['destination']
    keep = proof.get('keep_category')
    if keep and not tags.changes(proof):
        return None
    _check_destination(settings, proof)
    infohash = proof['infohash']
    torrent = _torrent(qbit, infohash, {source, destination})
    if keep:
        if Path(torrent['save_path']) != Path(proof['save_path']) or not tags.confirmed(torrent, proof):
            return None
    elif torrent['category'] == source:
        return None
    save = torrent['save_path']
    videos, linked = move.relocated(proof, save)
    files = qbit.files(infohash)
    _check_files(torrent, files, linked)
    if not _whole(torrent, files, videos):
        raise ClientError('Die Dateien in der Zielkategorie sind noch nicht vollständig bestätigt.')
    with closing(arr.client_for(config, 'radarr')) as client:
        name = naming.completed_movie(client, config, proof, videos[0], linked)
    if not tags.confirmed(_torrent(qbit, infohash, {destination}, save), proof):
        return None
    return name


def finish(imports, settings, qbit, proof, *, wait, checkpoint, allow_move=False, restore_link=False):
    """Idempotent recovery also covers a lost reply after a successful category change."""
    title = proof['title']
    library = title['library']
    infohash, save = proof['infohash'], proof['save_path']
    source, destination = proof['category'], proof['destination']
    _check_destination(settings, proof)
    if not wait and pending_movie(proof):
        name = completed_movie(imports.config, settings, qbit, proof)
        if name:
            proof['names'] = [name]
            return
    _guard(imports, infohash, proof['videos'], proof['files'])
    if proof.get('tag_plan') and not proof.get('tags_pending'):
        live = _torrent(qbit, infohash, {source, destination})
        if live['category'] == source:
            tags.guard(live, proof['tag_plan'])

    def guard_targets(targets):
        _guard(imports, infohash, proof['videos'], targets)
        torrent = _torrent(qbit, infohash, {source}, save)
        tags.guard(torrent, proof.get('tag_plan'))
        _check_files(torrent, qbit.files(infohash), targets)

    with closing(arr.client_for(imports.config, library)) as client:
        if library == 'radarr' and (proof.get('naming') or wait):
            arr.wait_movie_scan(client, title)
        if proof.get('naming'):
            naming.finish(client, imports.config, proof, checkpoint, guard_targets, restore_link=restore_link)
        else:
            if wait:
                arr.rescan(client, title)
            arr.confirm(client, title, proof['videos'], verified=True, wait=wait)
    if not proof.get('complete', True):
        return
    if not proof.get('keep_category') and not proof.get('tags_pending'):
        _change_category(imports, qbit, proof, checkpoint, allow_move)

    def verified_target():
        target = proof.get('category_path') or save
        current = _torrent(qbit, infohash, {destination}, target)
        videos, linked = move.relocated(proof, target)
        _guard(imports, infohash, videos, linked)
        files = qbit.files(infohash)
        if not _whole(current, files, videos):
            raise ClientError('Die Torrent-Dateien sind nicht vollständig bestätigt.')
        _check_files(current, files, linked)
        links.verify_links(imports.config, linked)
        return _torrent(qbit, infohash, {destination}, target)

    if proof.get('keep_category') and not tags.changes(proof):
        verified_target()
    tags.apply(qbit, proof, verified_target, checkpoint)


def _change_category(imports, qbit, proof, checkpoint, allow_move):
    infohash, save = proof['infohash'], proof['save_path']
    source, destination = proof['category'], proof['destination']
    available = qbit.categories()
    if destination not in available:
        raise ClientError('Die Zielkategorie ist nicht mehr verfügbar.')
    torrent = _torrent(qbit, infohash, {source, destination})
    auto = torrent.get('auto_tmm')
    if type(auto) is not bool:
        raise ClientError('qBittorrent meldet für diesen Torrent keinen eindeutigen Verwaltungsmodus.')
    target = proof.get('category_path')
    if target and not auto:
        raise ClientError('Die automatische Torrentverwaltung ist für diesen Torrent nicht mehr aktiv.')

    if torrent['category'] == source:
        if (source and source not in available) or Path(torrent['save_path']) != Path(save):
            raise ClientError('Quellkategorie oder ursprünglicher Speicherort nicht mehr bestätigt.')
        files = qbit.files(infohash)
        if not _whole(torrent, files, proof['videos']):
            raise ClientError('Die Dateien des Torrents sind nicht vollständig zugeordnet.')
        links.verify_links(imports.config, proof['files'])
        if auto:
            proof['auto_tmm'] = True
            # Legacy transfers have valid links but never approved a move.
            if not target:
                target = qbit.category_target(destination)
                move.preflight(imports.config, save, target, files)
                if not allow_move:
                    raise ClientError('Verschieben durch qBittorrent beim Wiederholen bestätigen.')
            move.check_shared(qbit, infohash, save, target, files)
            _guard(imports, infohash, *move.relocated(proof, target))
            # The inventory read may take time. Recheck the settings and
            # every destination immediately before requesting the switch.
            if qbit.category_target(destination) != target:
                raise ClientError('Der Kategorieordner hat sich seit der Vorschau geändert. '
                                  f'Erwartet wird „{target}“.')
            latest_files = qbit.files(infohash)
            if move.file_layout(latest_files) != move.file_layout(files):
                raise ClientError('Die Torrent-Dateiliste hat sich vor dem Wechsel geändert. Erneut prüfen.')
            move.preflight(imports.config, save, target, latest_files)
            if not proof.get('category_path'):
                proof['category_path'] = target
                checkpoint(proof)
        latest = _torrent(qbit, infohash, {source}, save)
        tags.guard(latest, proof.get('tag_plan'))
        if latest.get('auto_tmm') is not auto:
            raise ClientError('Die Torrentverwaltung hat sich vor dem Wechsel geändert. Erneut prüfen.')
        qbit.set_category(infohash, destination)
    elif auto and not target and Path(torrent['save_path']) != Path(save):
        # A category changed outside SeedVault while a legacy retry was pending.
        target = qbit.category_target(destination)
        _guard(imports, infohash, *move.relocated(proof, target))
    # A previous request may have succeeded despite a lost reply. In that case
    # only verify the destination. Never re-add a title or repeat the move.
    target = target or save
    result = _await_category(qbit, infohash, source, destination, auto, target)
    videos, linked = move.relocated(proof, target)
    if result.get('auto_tmm') is not auto or not _whole(result, qbit.files(infohash), videos):
        raise ClientError('Torrentverwaltung oder Dateien am Ziel noch nicht bestätigt.')
    links.verify_links(imports.config, linked)
    if auto and not proof.get('category_path'):
        proof['category_path'] = target


def _await_category(qbit, infohash, source, destination, auto, target):
    # Qui can still report the old category, and qBittorrent can report the
    # new save path before storage has finished moving.
    for attempt in range(60 if auto else 6):
        if attempt:
            time.sleep(.5)
        row = qbit.torrent_by_hash(infohash)
        if (not row or row.get('hash', '').lower() != infohash
                or row.get('category') not in {source, destination}):
            raise ClientError('Torrent oder Kategorie nach dem Wechsel nicht mehr eindeutig.')
        if row.get('state') in ('error', 'missingFiles'):
            raise ClientError('qBittorrent meldet nach dem Wechsel einen Dateifehler. Speicherort prüfen.')
        if (row['category'] == destination and row.get('state') in _STABLE_STATES
                and row.get('save_path') and Path(row['save_path']) == Path(target)):
            return _validate_torrent(row, infohash, {destination}, target)
    raise ClientError('qBittorrent hat Zielkategorie und Speicherort noch nicht bestätigt. '
                      'Nach Abschluss der Verschiebung erneut prüfen.')
