"""Read-only inventory scoped to selected categories and tags. The snapshot is JSON-safe."""

from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
from pathlib import Path, PurePosixPath
import re

from . import seedvault_arr, seedvault_tags
from .clients import ClientError, RadarrClient, create_torrent_client
from .repair_plan import _sample, _STABLE_STATES, _VIDEO
from .scanner import (
    _FileError, _check_cancel, _hash_file, _has_movie_file, _inspect,
    _path_key, _radarr_file, _torrent_path,
)
from .seedvault_artwork import poster_revision
from .seedvault_disc_names import disc_identity
from .seedvault_nfo_hint import movie_hint
from .seedvault_paths import VIDEO_EXTENSIONS
from .seedvault_scan_names import (
    catalog_titles, german_query, localized_titles, movie_title_variants, normalized, release, release_range,
    release_resolution, umlaut_key,
)
from .sonarr import SonarrClient


_DISC_TYPES = ('iso', 'bluray', 'uhd', 'dvd', 'unknown')
_SERVICES = {'radarr': 'Radarr', 'sonarr': 'Sonarr'}


def _id(value):
    return value if type(value) is int and 0 < value <= 2147483647 else None


def _size(value):
    return value if type(value) is int and value > 0 else 0


def _seeder_count(value):
    return value if type(value) is int and 0 <= value <= 2147483647 else None


def _disc(path, label):
    """Return one root per disc tree, never expose any of its descendants as media."""
    if path.suffix.casefold() == '.iso':
        return path, 'iso'
    for index, part in enumerate(path.parts[:-1]):
        if part.casefold() == 'video_ts':
            return Path(*path.parts[:index + 1]), 'dvd'
        if part.casefold() == 'bdmv':
            root = Path(*path.parts[:index + 1])
            hints = f'{root.parent.name} {label}'.casefold().replace('_', ' ')
            if re.search(r'\b(?:uhd|ultra[ .-]?hd|4k|2160p?|bd(?:66|100))\b', hints):
                return root, 'uhd'
            if re.search(r'\b(?:blu[ .-]?ray|1080[pi]?|bd(?:25|50))\b', hints):
                return root, 'bluray'
            return root, 'unknown'
    return None


def _valid_name(value):
    return isinstance(value, str) and bool(value.strip()) and not re.search(r'[\0\ud800-\udfff]', value)


def restore_disc_names(snapshot):
    """Use stored client names for older, single-disc torrents without inspecting local folders."""
    legacy = {(d['category'], d['path']): d for d in snapshot['discs'] if 'torrent_name' not in d}
    if not legacy:
        return
    for torrent in snapshot.get('torrents') or ():
        roots = torrent.get('discs', [])
        if len(roots) != 1 or not _valid_name(torrent.get('name')):
            continue
        path = roots[0]['path']
        disc = legacy.pop((torrent['category'], path), None)
        if disc is not None:
            relative = PurePosixPath(Path(path).name)
            disc.update(torrent_name=torrent['name'], **disc_identity(relative, torrent['name']))


def _torrent_record(torrent):
    """Keep only inventory fields, even when no media files can be inspected."""
    infohash, name = torrent.get('hash'), torrent.get('name')
    if not isinstance(infohash, str) or not re.fullmatch(r'(?i)[a-f0-9]{40}(?:[a-f0-9]{24})?', infohash):
        infohash = ''
    record = dict(
        hash=infohash.lower(), name=name if _valid_name(name) else '',
        category=torrent['category'], seeders=_seeder_count(torrent.get('num_complete')),
        connected_seeders=_seeder_count(torrent.get('num_seeds')),
        status='skipped', reason='Keine MKV, MP4 oder unterstützte Disc-Struktur im Torrent.', discs=[],
    )
    if tags := seedvault_tags.parse(torrent):
        record['tags'] = tags
    return record


def _item(torrent, row, source, relative):
    torrent_hash = torrent['hash']
    return dict(
        id=sha256(f'{torrent_hash}\0{relative}'.encode()).hexdigest(),
        hash=torrent_hash, torrent=torrent['name'], category=torrent['category'],
        # Both values belong to the torrent, even for multi-file season packs.
        seeders=torrent['seeders'], connected_seeders=torrent['connected_seeders'],
        source=str(source), relative_path=str(relative), size=_size(row.get('size')),
        title=relative.stem, year=None, resolution=release_resolution(relative, torrent['name']), quality='', library='unknown',
        key='', arr_id=None, movie_id=None, external_id=None, folder='', profile_id=None, series_type='',
        season=None, episodes=[], pack=False, status='unknown', ready=False, reason='',
        target='', source_signature='', target_signature='', sha256='',
    )


def _collect(config, categories, warnings, emit, cancel, *, torrent_hashes=None, sources=None):
    items, files, discs, single_videos = {}, {}, {}, {}
    inventory, seen = [], set()
    data_root, roots = Path(config.data_root), (Path(config.torrent_root),)
    mode = (sources or {}).get('source_mode', 'categories')
    emit('connect', 0, 0, 'Torrent-Quellen werden gelesen.')
    with closing(create_torrent_client(config)) as client:
        client.login()
        selected = set(categories) if mode != 'tags' else set()
        if selected:
            missing = selected.difference(client.categories())
            if missing:
                warnings.append('Diese Kategorien sind nicht mehr verfügbar – ' + ', '.join(sorted(missing)))
                selected.difference_update(missing)
        scope = dict(sources or {}, categories=selected)
        torrents = client.torrents() if selected or mode in ('tags', 'any') else []
        if mode != 'categories' and torrents and not any(isinstance(t.get('tags'), str) for t in torrents):
            warnings.append('Der Torrent-Client liefert keine lesbaren Tag-Angaben.')
        torrents = [t for t in torrents if seedvault_tags.matches(scope, t)]
        if torrent_hashes is not None:
            # Inspect the entire selected torrent, including unselected episodes
            # and sidecars, while avoiding unrelated file-list requests.
            torrents = [t for t in torrents if isinstance(t.get('hash'), str)
                        and t['hash'].lower() in torrent_hashes]
        for n, torrent in enumerate(torrents, 1):
            _check_cancel(cancel)
            emit('torrents', n, len(torrents), 'Torrent-Dateien werden gelesen.')
            record = _torrent_record(torrent)
            tags = record.get('tags', [])
            infohash = record['hash']
            if infohash and infohash in seen:
                warnings.append('Doppelte Torrent-Kennungen wurden nur einmal erfasst.')
                continue
            seen.add(infohash)
            inventory.append(record)
            if not infohash or not record['name'] or not _valid_name(torrent.get('save_path')):
                record.update(status='error', reason='Torrent-Kennung, Name oder Speicherpfad ungültig.')
                warnings.append('Ein Torrent hat ungültige Angaben und wurde ausgelassen.')
                continue
            try:
                rows = client.files(torrent['hash'])
            except ClientError:
                rows = []
            if not rows:
                record.update(status='error', reason='Die Dateiliste des Torrents konnte nicht gelesen werden.')
                warnings.append('Die Dateiliste mindestens eines Torrents konnte nicht gelesen werden.')
                continue
            videos, companions, allow_hint = 0, [], True
            disc_roots = set()
            for row in rows:
                _check_cancel(cancel)
                try:
                    if not _valid_name(row.get('name')):
                        raise _FileError()
                    path = _torrent_path(torrent['save_path'], row['name'])
                    if not path.is_absolute():
                        raise _FileError()
                except _FileError:
                    allow_hint = False
                    record.update(status='error', reason='Mindestens ein Dateipfad ist ungültig oder unsicher.')
                    warnings.append('Ein unsicherer Torrent-Pfad wurde ausgelassen.')
                    continue
                disc = _disc(path, torrent['name'])
                if disc:
                    allow_hint = False
                    root, kind = disc
                    path_key = _path_key(root)
                    if path_key not in disc_roots:
                        try:
                            _inspect(path, data_root, roots)
                        except _FileError as exc:
                            record.update(status='error', reason=f'Disc nicht lesbar. {exc}')
                            continue
                        disc_roots.add(path_key)
                        record['discs'].append(dict(path=str(root), kind=kind))
                        # Keep each distinct source until category and tag filters have been applied.
                        unit = (record['category'], path_key, tuple(tags))
                        if unit not in discs:
                            # Only names inside the torrent may contribute to a catalog query.
                            save = Path(torrent['save_path'])
                            parts = root.relative_to(save).parts if root.is_relative_to(save) else ()
                            relative = PurePosixPath(*parts)
                            discs[unit] = dict(category=record['category'], path=str(root), kind=kind,
                                               torrent_name=record['name'],
                                               resolution=release_resolution(relative, record['name']),
                                               **disc_identity(relative, record['name']))
                            if tags:
                                discs[unit]['tags'] = tags
                    continue
                relative = PurePosixPath(str(row['name']).replace('\\', '/'))
                extension = relative.suffix.casefold()
                if _sample(relative):
                    if extension in VIDEO_EXTENSIONS and record['status'] == 'skipped':
                        record['reason'] = 'Nur Video-Samples gefunden. Samples werden ausgelassen.'
                    continue
                if extension in _VIDEO:
                    videos += 1
                elif extension == '.nfo':
                    companions.append((path, row))
                if extension not in VIDEO_EXTENSIONS:
                    continue
                item = _item(record, row, path, relative)
                if tags:
                    item['tags'] = tags
                if item['id'] in items:
                    warnings.append('Doppelte Torrent-Dateien wurden nur einmal erfasst.')
                    continue
                items[item['id']] = item
                try:
                    complete = all(type(r.get('progress')) in (int, float) and r['progress'] == 1
                                   for r in (torrent, row))
                    if (not complete or not isinstance(torrent.get('state'), str)
                            or torrent['state'] not in _STABLE_STATES or row.get('priority') == 0):
                        item['reason'] = 'Die Datei ist unvollständig, abgewählt oder der Torrent wird noch bearbeitet.'
                        continue
                    file = _inspect(path, data_root, roots)
                    if file.st.st_size != item['size'] or not item['size']:
                        raise _FileError('Die Dateigröße stimmt nicht mit dem Torrent überein.')
                    files[item['id']] = file
                    item['source_signature'] = file.signature
                except _FileError as exc:
                    item['reason'] = str(exc)
                    record.update(status='error', reason=str(exc))
            if allow_hint and videos == 1:
                # Count the entire torrent, including unsupported and incomplete videos.
                single_videos[infohash] = companions[0] if len(companions) == 1 else None
    return list(items.values()), files, list(discs.values()), single_videos, inventory


def _finish_inventory(inventory, by_hash):
    """Each torrent has one outcome. Report issues even in partially recognized packs."""
    for torrent in inventory:
        if torrent['status'] == 'error':
            continue
        rows = by_hash.get(torrent['hash'], ())
        unclear = [item for item in rows if item['status'] == 'unknown']
        if unclear:
            prefix = f'{len(unclear)} von {len(rows)} Videodateien unklar. ' if len(rows) > 1 else ''
            torrent.update(status='unknown', reason=prefix + unclear[0]['reason'])
        elif rows or torrent['discs']:
            torrent.update(status='recognized', reason='')


class _Catalog:
    """Full title inventory, including empty entries. Only stat plausible link targets."""

    def __init__(self, config, library, link_sizes, links):
        self.config = config
        self.movie_lookups = {}
        self.lookup_failures = 0
        self.library = library
        self.db = 'tmdbId' if library == 'radarr' else 'tvdbId'
        self.data_root = Path(config.data_root)
        self.roots = (Path(config.movie_root if library == 'radarr' else config.series_root),)
        self.link_sizes, self.links = link_sizes, links
        self.records, self.episodes = {}, {}
        self.poster_revisions = {}
        self.by_title, self.by_id = defaultdict(set), defaultdict(set)
        self.by_localized_year = defaultdict(set)
        self.available = False

    def _index_file(self, owner, row):
        file, path = _radarr_file(row)
        if (not path or not self.link_sizes
                or (_size(file.get('size')) and file['size'] not in self.link_sizes)):
            return
        try:
            target = _inspect(path, self.data_root, self.roots)
        except _FileError:
            return
        if target.st.st_nlink > 1:
            self.links[target.identity].append((self, owner, row))

    def _index_show(self, owner, files, missing):
        episodes = {}
        for file in files:
            for ep in file['episodes']:
                key = (ep['season'], ep['number'])
                if key in episodes:
                    raise ClientError('Doppelte Folgenkennung.')
                episodes[key] = file
        for ep in missing:
            key = (ep['season'], ep['number'])
            if key in episodes:
                raise ClientError('Doppelte Folgenkennung.')
            episodes[key] = None
        self.episodes[owner['id']] = episodes
        for file in files:
            self._index_file(owner, file)

    def read(self, config, emit, cancel, warnings):
        service = _SERVICES[self.library]
        if not getattr(config, self.library + '_api_key') or not getattr(config, self.library + '_url'):
            warnings.append(f'{service} ist nicht eingerichtet. Der Abgleich ist unvollständig.')
            return
        emit(self.library, 0, 0, f'{service} wird gelesen.')
        movies = self.library == 'radarr'
        try:
            with closing(RadarrClient(config) if movies else SonarrClient(config)) as client:
                rows = client.movies() if movies else client._list('api/v3/series')
                for i, row in enumerate(rows, 1):
                    _check_cancel(cancel)
                    id_ = _id(row.get('id'))
                    if (not id_ or id_ in self.records or not isinstance(row.get('title'), str)
                            or not normalized(row['title'])):
                        raise ClientError('Ungültige Titelliste.')
                    self.records[id_] = row
                    dbid = _id(row.get(self.db))
                    if dbid:
                        self.by_id[dbid].add(id_)
                    if not isinstance(row.get('alternateTitles') or [], list):
                        raise ClientError('Ungültige Liste mit Alternativtiteln.')
                    for title in catalog_titles(row):
                        if isinstance(title, str) and normalized(title):
                            self.by_title[normalized(title)].add(id_)
                    year = _id(row.get('year'))
                    if year and dbid:
                        for title in localized_titles(row):
                            if isinstance(title, str) and (key := umlaut_key(title)):
                                self.by_localized_year[key, year].add(id_)
                    if movies:
                        self._index_file(row, row)
                    else:
                        emit('sonarr', i, len(rows), 'Serien und Folgen werden gelesen.')
                        try:
                            self._index_show(row, *client._episodes(row))
                        except ClientError:
                            warnings.append('Sonarr konnte nicht für alle Serien die Folgen bestätigen.')
        except ClientError:
            warnings.append(f'Die Titelliste von {service} ist nicht vollständig verfügbar.')
            return
        self.available = True

    def resolve_movie_hint(self, item, title, allow_subtitle, nfo_hint):
        """Only reuse live Radarr results within this scan, never the poster cache."""
        key = (normalized(title), allow_subtitle)
        if not self.available or (self.lookup_failures >= 3 and key not in self.movie_lookups):
            raise ClientError('Radarr ist für die automatische Filmzuordnung nicht verfügbar.')
        if key not in self.movie_lookups:
            try:
                with closing(RadarrClient(self.config)) as client:
                    self.movie_lookups[key] = seedvault_arr.lookup_unique_movie(
                        client, title, allow_subtitle=allow_subtitle)
            except ClientError:
                self.lookup_failures += 1
                raise ClientError('Radarr konnte die automatische Filmzuordnung nicht prüfen.') from None
            self.lookup_failures = 0
        match = self.movie_lookups[key]
        if not match:
            reason = 'Dateiname abgekürzt.' if item['year'] else 'Erscheinungsjahr fehlt.'
            raise ClientError(f'{reason} Radarr liefert keinen eindeutigen Treffer mit Jahr und TMDB-ID.')
        row = match.row
        torrent_year = item['year']
        alternate_year = torrent_year and torrent_year != row['year']
        if alternate_year and _id(row.get('secondaryYear')) != torrent_year:
            raise ClientError(f"Im Torrent steht {torrent_year}. Radarr meldet {row['year']} "
                              'und bestätigt das Torrentjahr nicht als alternatives Jahr.')
        # A sidecar can contradict an inferred ID, never supply or select one.
        if nfo_hint and any(row.get(field) and row[field] != value for field, value in nfo_hint.items()):
            raise ClientError('Die Filmkennung in der NFO widerspricht dem Radarr-Treffer.')
        candidate = dict(item, external_id=row['tmdbId'], year=row['year'])
        owner = self.find(candidate)
        localized = self.by_localized_year.get((umlaut_key(match.title), row['year']), set())
        if ((row.get('id') and (not owner or owner['id'] != row['id']))
                or (owner and owner.get('year') != row['year']) or len(self.by_title.get(normalized(title), ())) > 1
                or (localized and (not owner or localized != {owner['id']}))):
            raise ClientError('Radarr-Suche und Bibliothek bestätigen den Film nicht eindeutig.')
        if alternate_year:
            item['torrent_year'] = torrent_year
        if allow_subtitle:
            item['check_subtitles'] = True
        if match.review:
            item['review_movie'] = True
        item.update(external_id=row['tmdbId'], year=row['year'], inferred_movie=title, display_title=match.title)
        item.pop('cover_key')
        return owner

    def find(self, item):
        if not self.available:
            raise ClientError(f"{_SERVICES[self.library]} ist nicht vollständig verfügbar.")
        ext = item['external_id']
        year = item['year']
        titles = self.by_title.get(normalized(item['title']), set())
        matches = self.by_id.get(ext, set()) if ext else titles
        if year and not ext:
            matches = {i for i in matches if _id(self.records[i].get('year')) in (None, year)}
            if not matches:
                matches = self.by_localized_year.get((umlaut_key(item['title']), year), set())
            if not matches and (variants := movie_title_variants(item)):
                hits = Counter(i for title in variants
                               for i in self.by_localized_year.get((umlaut_key(title), year), ()))
                if len(hits) > 1:
                    raise ClientError('Die Titelvarianten passen zu unterschiedlichen Filmen in Radarr.')
                matches = {i for i, count in hits.items() if count >= 2}
        if not matches:
            if ext and titles:
                raise ClientError('Externe Kennung und vorhandener Titel widersprechen einander.')
            return None
        if len(matches) != 1:
            raise ClientError('Mehrere Bibliothekseinträge passen zu diesem Titel.')
        owner = self.records[next(iter(matches))]
        if ext and (titles and owner['id'] not in titles or year and _id(owner.get('year')) not in (None, year)):
            raise ClientError('Titel, Jahr und externe Kennung passen nicht zusammen.')
        return owner

    def target(self, owner, item):
        if self.library == 'radarr':
            file, _ = _radarr_file(owner)
            if owner.get('hasFile') is False and (file or owner.get('movieFileId')):
                raise ClientError('Radarr meldet widersprüchliche Dateiinformationen.')
            return owner if _has_movie_file(owner, file) else None
        episodes = self.episodes.get(owner['id'], {})
        keys = [(item['season'], number) for number in item['episodes']]
        if not keys or not all(k in episodes for k in keys):
            raise ClientError('Sonarr konnte die Staffel oder Folge nicht eindeutig bestätigen.')
        target = episodes[keys[0]]
        if (any(episodes[k] is not target for k in keys) or
                target and sorted(e['number'] for e in target['episodes']) != item['episodes']):
            raise ClientError('Die Aufteilung der Folgen auf die Dateien weicht von Sonarr ab.')
        return target


def _compare(item, catalog, row, source, store, cancel, on_bytes):
    file, path = _radarr_file(row)
    if not path:
        raise _FileError('Der Bibliothekspfad ist unbekannt.')
    quality = file.get('quality')
    quality = quality.get('quality') if isinstance(quality, dict) else None
    item.update(target=path, movie_id=row['id'], quality=quality.get('name', '') if isinstance(quality, dict) else '')
    target = _inspect(path, catalog.data_root, catalog.roots)
    if _size(file.get('size')) and file['size'] != target.st.st_size:
        raise _FileError('Die Bibliothek meldet eine veraltete Dateigröße.')
    item['target_signature'] = target.signature
    if _path_key(path) == _path_key(source.path):
        raise _FileError('Beide Dienste verwenden denselben Pfad. Ein zweiter Link ist nicht belegt.')
    if source.identity == target.identity:
        if min(source.st.st_nlink, target.st.st_nlink) < 2:
            raise _FileError('Der Hardlink konnte nicht bestätigt werden.')
        item.update(status='linked', reason='Hardlink über Dateisystem und Inode bestätigt.')
    elif target.st.st_size != source.st.st_size:
        item.update(status='other', reason='Die Bibliotheksdatei hat eine andere Größe.')
    else:
        digest = _hash_file(source, store, cancel, on_bytes)
        same = digest == _hash_file(target, store, cancel, on_bytes)
        for current in (source, target):
            if _inspect(current.path, current.data_root, current.allowed_roots).signature != current.signature:
                raise _FileError('Die Datei hat sich während des Abgleichs geändert.')
        if same:
            item.update(status='copy', sha256=digest, ready=source.st.st_dev == target.st.st_dev,
                        reason='SHA-256 bestätigt eine separate, inhaltsgleiche Kopie.')
            if target.st.st_nlink != 1:
                item.update(ready=False, reason='Die SHA-identische Bibliotheksdatei hat weitere Hardlinks.')
            elif not item['ready']:
                item['reason'] += ' Verschiedene Dateisysteme verhindern einen Hardlink.'
        else:
            item.update(status='other', reason='Die Dateien sind gleich groß, der Inhalt weicht ab.')


def _classify(item, source, catalogs, links, store, cancel, on_bytes, *, single_video, nfo):
    linked = links.get(source.identity, [])
    if len(linked) > 1:
        raise ClientError('Mehrere Bibliotheksdateien verweisen auf diese Torrent-Datei.')
    if linked:
        catalog, owner, target = linked[0]
        if not catalog.available:
            raise ClientError('Die Titelliste ist nicht vollständig verfügbar.')
        item['library'] = catalog.library
        if catalog.library == 'sonarr':
            item.update(season=target['season'], episodes=sorted(e['number'] for e in target['episodes']))
    else:
        lookup = release(item, single_video=single_video)
        catalog = catalogs[item['library']]
        if lookup:
            if nfo:
                item['cover_hint'] = movie_hint(source, *nfo)
            owner = catalog.resolve_movie_hint(item, *lookup, item.get('cover_hint'))
            item.pop('cover_hint', None)
        else:
            owner = catalog.find(item)
    if owner is None:
        token = f"id:{item['external_id']}" if item['external_id'] else f"{normalized(item['title'])}:{item['year']}"
        item.update(key=f"{catalog.library}:new:{sha256(token.encode()).hexdigest()}",
                    status='unlisted', ready=True, reason='Der Titel ist in der Bibliothek nicht gelistet.')
        return
    if not linked:
        # All episodes of a listed series use the same MediaCover.
        if owner['id'] not in catalog.poster_revisions:
            catalog.poster_revisions[owner['id']] = poster_revision(owner)
        item['poster_revision'] = catalog.poster_revisions[owner['id']]
    item.update(arr_id=owner['id'],
                title=owner['title'], year=_id(owner.get('year')), external_id=_id(owner.get(catalog.db)),
                folder=owner.get('path') or '', series_type=owner.get('seriesType') or '',
                profile_id=_id(owner.get('qualityProfileId')))
    row = catalog.target(owner, item)
    item['key'] = f"{catalog.library}:{owner['id']}"
    if row is None:
        item.update(status='missing', movie_id=owner['id'] if item['library'] == 'radarr' else None,
                    ready=True, reason='Der Eintrag hat noch keine Mediendatei.')
    else:
        _compare(item, catalog, row, source, store, cancel, on_bytes)


def scan(config, store, categories, progress, cancel, *, torrent_hashes=None, sources=None):
    if (not isinstance(categories, (list, tuple)) or not all(isinstance(c, str) and c.strip() for c in categories)
            or not seedvault_tags.ready(dict(sources or {}, categories=categories))):
        raise ClientError('Zuerst die Quellkategorien oder Tags für SeedVault wählen.')

    def emit(phase, current, total, detail):
        _check_cancel(cancel)
        progress(dict(phase=phase, current=current, total=total, detail=detail))

    warnings = []
    items, files, discs, single_videos, inventory = _collect(
        config, categories, warnings, emit, cancel, torrent_hashes=torrent_hashes, sources=sources)
    links = defaultdict(list)
    sizes = {f.st.st_size for f in files.values() if f.st.st_nlink > 1}
    catalogs = {}
    if files:
        for name in _SERVICES:
            catalogs[name] = _Catalog(config, name, sizes, links)
            catalogs[name].read(config, emit, cancel, warnings)
    by_hash = defaultdict(list)
    for item in items:
        by_hash[item['hash']].append(item)
    for n, item in enumerate(items, 1):
        emit('compare', n, len(items), 'Torrent und Bibliothek werden verglichen.')
        source = files.get(item['id'])
        if not source:
            continue
        nfo = single_videos.get(item['hash'])
        try:
            if _inspect(source.path, source.data_root, source.allowed_roots).signature != source.signature:
                raise _FileError('Die Torrent-Datei hat sich während des Abgleichs geändert.')
            _classify(item, source, catalogs, links, store, cancel, lambda done, total:
                      emit('sha', n, len(items), f'SHA-256 wird geprüft ({done * 100 // total} %).'),
                      single_video=item['hash'] in single_videos, nfo=nfo)
        except (ClientError, _FileError) as exc:
            item.update(status='unknown', ready=False, reason=str(exc))
        if (nfo and 'cover_hint' not in item and item['library'] == 'radarr' and not item['external_id']
                and (item['status'] == 'unlisted' or item.get('cover_key'))):
            if hint := movie_hint(source, *nfo):
                item['cover_hint'] = hint
        item['pack'] = item['library'] == 'sonarr' and len(by_hash[item['hash']]) > 1
    _finish_inventory(inventory, by_hash)
    _check_cancel(cancel)
    return dict(items=items, discs=discs, torrents=inventory, warnings=list(dict.fromkeys(warnings)))


def open_entry_count(snapshot):
    """Match the unfiltered open covers, including unidentified source groups."""
    if not snapshot or not snapshot.get('scanned_at'):
        return None
    # The UI groups files by title, torrent and season, then merges known titles.
    return len({item['key'] or (item['hash'], item.get('season'))
                for item in snapshot['items'] if item['status'] != 'linked'})


def summarize(snapshot, category=None, tag=None):
    """A linked version counts once, but never hides the other sources."""
    def selected(row):
        if category is not None and row['category'] != category:
            return False
        if tag is None:
            return True
        tags = row.get('tags', ())
        return tag in tags if tag else not tags

    items = [item.copy() for item in snapshot['items'] if selected(item)]
    movies, seasons, discs = {}, defaultdict(dict), defaultdict(list)
    for item in items:
        # Older scans may have used the pack resolution for all episodes.
        item['resolution'] = release_resolution(item['relative_path'], item['torrent'])
        key = item['key']
        if not key:
            continue
        item['dynamic_range'] = release_range(item)
        linked = item['status'] == 'linked'
        if item['library'] == 'radarr':
            movies[key] = movies.get(key, False) or linked
        elif item['library'] == 'sonarr' and item['episodes']:
            episodes = seasons[key, item['season']]
            for number in item['episodes']:
                episodes[number] = episodes.get(number, False) or linked
    for disc in snapshot['discs']:
        if not selected(disc):
            continue
        discs[_path_key(disc['path'])].append(disc)
    # Keep read-only disc roots out of the media items used for transfers.
    disc_rows = []
    for _, sources in sorted(discs.items()):
        formats = {d['kind'] for d in sources}
        row = dict(path=sources[0]['path'], kind=formats.pop() if len(formats) == 1 else 'unknown',
                   categories=sorted({d['category'] for d in sources}))
        if tags := sorted({name for d in sources for name in d.get('tags', ())}):
            row['tags'] = tags
        resolutions = {d['resolution'] if 'resolution' in d else release_resolution(
            Path(d['path']).name, d.get('torrent_name', '')) for d in sources}
        if len(resolutions) == 1 and (resolution := resolutions.pop()):
            row['resolution'] = resolution
        # A disc can have a release group even if it has no usable cover identity.
        names = {d.get('torrent_name') for d in sources}
        if len(names) == 1 and (name := names.pop()):
            row['torrent_name'] = name
        # If two sources disagree about the same disc, don't guess a cover.
        named = {d['cover_key']: d for d in sources if d.get('cover_key')}
        if len(named) == 1:
            source = next(iter(named.values()))
            row.update({field: source[field] for field in (
                'title', 'year', 'library', 'season', 'disc_number', 'cover_key') if field in source})
        disc_rows.append(row)
    # MAMA releases put the German title first. Keep the full title for identity
    # and search, even if the catalog is unavailable or has no German alias.
    for row in (*items, *disc_rows):
        label = row.get('torrent') or row.get('torrent_name') or ''
        if re.search(r'-MAMA(?:\.(?:mkv|mp4|iso))?$', label, re.I) and (variants := movie_title_variants(row)):
            row['display_title'] = german_query(variants[0])
    by_type = Counter(row['kind'] for row in disc_rows)
    full = sum(all(episodes.values()) for episodes in seasons.values())
    partial = sum(any(episodes.values()) for episodes in seasons.values()) - full
    # Older snapshots lack skipped or unreadable torrents. Never infer a partial total.
    torrents = torrent_stats = None
    if snapshot.get('torrents') is not None:
        torrents = [t for t in snapshot['torrents'] if selected(t)]
        counts = Counter(t['status'] for t in torrents)
        torrent_stats = dict(total=len(torrents), recognized=counts['recognized'], unknown=counts['unknown'],
                             skipped=counts['skipped'], error=counts['error'])
    stats = dict(
        torrents=torrent_stats,
        movies=dict(total=len(movies), linked=sum(movies.values())),
        series=dict(total=len({show for show, _ in seasons})),
        episodes=dict(total=sum(map(len, seasons.values())),
                      linked=sum(sum(episodes.values()) for episodes in seasons.values())),
        seasons=dict(total=len(seasons), linked=full, partial=partial),
        discs={kind: by_type[kind] for kind in _DISC_TYPES},
    )
    return dict(stats=stats, items=items, discs=disc_rows, torrents=torrents, warnings=snapshot.get('warnings', []))
