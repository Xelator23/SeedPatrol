"""Review and verify targeted qBittorrent tag changes for a single torrent."""

from .clients import ClientError, MAX_TORRENT_TAG_CHARS, valid_tag_name


def valid_names(value):
    return (isinstance(value, list) and len(value) <= 100
            and all(valid_tag_name(name) for name in value) and len(set(value)) == len(value))


def parse(torrent, *, required=False):
    raw = torrent.get('tags')
    if isinstance(raw, str) and len(raw) <= MAX_TORRENT_TAG_CHARS:
        names = {name.strip() for name in raw.split(',') if name.strip()}
        if all(name.isprintable() for name in names):
            return sorted(names)
    if required:
        raise ClientError('Die aktuellen Torrent-Tags konnten nicht sicher gelesen werden.')
    return []


def _check_size(current, add):
    # Additions are confirmed before removals, so even the intermediate list must be readable.
    if len(', '.join(set(current).union(add))) > MAX_TORRENT_TAG_CHARS:
        raise ClientError('Die Tag-Liste wäre nach der Übernahme zu lang.')


def delta(torrent, add, remove):
    current = parse(torrent, required=bool(add or remove))
    if add:
        _check_size(current, add)
    return dict(original=current, required=sorted(add), add=sorted(set(add).difference(current)),
                remove=sorted(set(remove).intersection(current)))


def guard(torrent, planned):
    if planned and parse(torrent, required=bool(planned['add'] or planned['remove'])) != planned['original']:
        raise ClientError('Die Torrent-Tags haben sich seit der Vorschau geändert. Erneut prüfen.')


def changes(proof):
    planned = proof.get('tag_plan')
    return bool(planned and (planned['add'] or planned['remove']))


def confirmed(torrent, proof):
    if not changes(proof):
        return True
    current = set(parse(torrent, required=True))
    planned = proof['tag_plan']
    return set(planned.get('required', planned['add'])) <= current and not current.intersection(planned['remove'])


def apply(qbit, proof, verify, checkpoint=None):
    """Verify after each delta. A lost reply is resumed by reading the current set."""
    if not changes(proof):
        return
    planned = proof['tag_plan']
    first = not proof.get('tags_pending')
    for action in ('add', 'remove'):
        if not planned[action]:
            continue
        torrent = verify()
        if first:
            guard(torrent, planned)
            first = False
            if checkpoint:
                proof['tags_pending'] = True
                checkpoint(proof)
        current = set(parse(torrent, required=True))
        if action == 'add':
            delta = set(planned['add']) - current
        else:
            if not set(planned.get('required', planned['add'])) <= current:
                raise ClientError('Die neuen Tags sind noch nicht bestätigt.')
            delta = set(planned['remove']) & current
        if not delta:
            continue
        if not delta.issubset(qbit.tags()):
            raise ClientError('Ein ausgewählter Tag ist in qBittorrent nicht mehr verfügbar.')
        if action == 'add':
            _check_size(current, delta)
            qbit.add_tags(proof['infohash'], sorted(delta))
        else:
            qbit.remove_tags(proof['infohash'], sorted(delta))
    if not confirmed(verify(), proof):
        raise ClientError('qBittorrent hat die gewünschten Tags noch nicht bestätigt.')
