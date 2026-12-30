"""Bounded, read-only classification of unresolved torrent import journals."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import uuid

from . import linked_inventory
from .clients import ClientError
from .history import _text
from .repair_fs import _Directory, _identity, _path, _signature
from .repair_plan import _SUBTITLE


MAX_JOURNAL_BYTES = 4 * 1024 * 1024
MAX_PENDING_BYTES = 16 * 1024 * 1024
MAX_PENDING = 1000
_STATES = {'prepared', 'add_pending', 'start_pending', 'verified_started', 'uncertain'}
_SECRETS = ('radarr_api_key', 'sonarr_api_key', 'qui_api_key', 'qbit_username', 'qbit_password', 'app_password')


class JournalError(ClientError):
    def __init__(self, message):
        super().__init__(message)
        self.uncertain = self.blocked = True
        self.movie_blocked = self.safe_to_continue = False


class JournalRootMismatch(JournalError):
    """The active Arr root cannot validate this receipt. Another instance may own it."""


def _digest(value):
    return hashlib.sha256(json.dumps(value, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


def _key(path):
    return os.path.normcase(os.path.normpath(str(path)))


def _roots(config, library='radarr'):
    if library not in ('radarr', 'sonarr'):
        raise JournalError('Importjournal: unbekannte Bibliothek.')
    data = _path(config.data_root)
    movie = _path(config.series_root if library == 'sonarr' else config.movie_root, data)
    torrent = _path(config.torrent_root, data)
    if movie == torrent or movie in torrent.parents or torrent in movie.parents:
        raise JournalError('Importjournal: Film- und Torrentordner sind nicht eindeutig getrennt.')
    return data, movie, torrent


def journal_identity(config, library='radarr'):
    roots = _roots(config, library)
    backend = getattr(config, 'torrent_backend', 'qbit')
    if backend not in {'qbit', 'qui'}:
        raise JournalError('Importjournal: Torrent-Verbindung ist ungültig.')
    url = getattr(config, 'qui_url' if backend == 'qui' else 'qbit_url', '')
    instance = getattr(config, 'qui_instance_id', None) if backend == 'qui' else None
    return dict(connection_id=_digest([backend, url.rstrip('/'), instance]),
                roots_id=_digest([_key(path) for path in roots]))


def safe_reason(config, error):
    if isinstance(error, OSError):
        import errno
        return 'Dateisystemzugriff fehlgeschlagen (' + errno.errorcode.get(error.errno, 'OSERROR') + ').'
    if not isinstance(error, ClientError):
        return 'Der Import konnte wegen eines internen Fehlers nicht sicher bestätigt werden.'
    if (type(error).__module__ not in {__name__, 'linkcheck.torrent_import_fs', 'linkcheck.repair_fs'}
            and not str(error).startswith(('qBittorrent:', 'Qui:', 'Radarr:'))):
        return 'Der Import konnte nicht sicher bestätigt werden. Dateien und Verbindung prüfen.'
    return _redact_reason(config, str(error))


def _redact_reason(config, value):
    value = _text(value, 600, [getattr(config, key, '') for key in _SECRETS])
    # API errors should not contain local paths; keep unexpected path-bearing
    # messages private rather than persisting them as a public recovery reason.
    if re.search(r'(?:[A-Za-z]:[\\/]|(?:^|\s)/(?:[^\s]+))', value):
        return 'Der Import konnte nicht sicher bestätigt werden. Dateien und Verbindung prüfen.'
    return value or 'Der Import konnte nicht sicher bestätigt werden.'


def infrastructure_error(error):
    if isinstance(error, (OSError, JournalError)) or not isinstance(error, ClientError):
        return True
    text = str(error).casefold()
    return any(term in text for term in ('anmeldung', 'berechtigung', 'api-schlüssel',
        'http 401', 'http 403', 'einstellungen', 'webapi', 'version', 'deaktiviert',
        'zielinstanz', 'torrent-instanz', 'server-adresse', 'konfiguration'))


def new_import_journal(config, plan):
    library = plan.get('library', 'radarr')
    return dict(version=2, id=uuid.uuid4().hex, state='prepared', phase='import_prepare', reason='',
                created_at=datetime.now(timezone.utc).isoformat(), global_blocked=True,
                movie_id=plan['movie_id'], infohash=plan['infohash'], save_path=plan['save_path'],
                files=[], missing_files=plan.get('missing_files', []), library=library, **journal_identity(config, library))


def _hex(value, size):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{' + str(size) + '}', value) is not None


def _file_identity(value):
    return (isinstance(value, (list, tuple)) and len(value) == 2
            and all(type(part) is int for part in value) and value[0] >= 0 and value[1] > 0)


def _safe_prefix(path, *, file=False):
    """Existing ancestors and files must not redirect a journal's path scope."""
    current = Path(path.anchor)
    for index, part in enumerate(path.parts[1:]):
        current /= part
        try:
            value = current.lstat()
        except FileNotFoundError:
            return
        if (stat.S_ISLNK(value.st_mode) or getattr(value, 'st_file_attributes', 0) & 0x400
                or not (stat.S_ISDIR(value.st_mode) if index < len(path.parts) - 2
                        else stat.S_ISREG(value.st_mode) if file
                        else stat.S_ISDIR(value.st_mode) or stat.S_ISREG(value.st_mode))):
            raise JournalError('Importjournal: Ein gespeicherter Dateipfad ist nicht sicher zugänglich.')


def _validate(config, value, name):
    if (not isinstance(value, dict) or type(value.get('version')) is not int or value['version'] != 2
            or not _hex(value.get('id'), 32) or value['id'] + '.json' != name
            or value.get('state') not in _STATES
            or type(value.get('movie_id')) is not int or value['movie_id'] <= 0
            or not _hex(value.get('infohash'), 40) or not _hex(value.get('connection_id'), 64)
            or not _hex(value.get('roots_id'), 64) or type(value.get('global_blocked')) is not bool
            or not isinstance(value.get('phase'), str) or not re.fullmatch('[a-z_]{1,64}', value['phase'])
            or not isinstance(value.get('reason'), str) or len(value['reason']) > 600):
        raise JournalError('Ein altes oder ungültiges Importjournal benötigt manuelle Prüfung; weitere Importe bleiben gesperrt.')
    if value['state'] != 'uncertain' and value['global_blocked'] is not True:
        raise JournalError('Ein aktives Importjournal wurde nicht abschließend eingeordnet; weitere Importe bleiben gesperrt.')
    library = value.get('library', 'radarr')
    if ((library == 'sonarr' and not config.series_root)
            or value['roots_id'] != journal_identity(config, library)['roots_id']):
        if not value['global_blocked']:
            raise JournalRootMismatch('Offenes Importjournal für einen anderen Medienordner. '
                                      f'Zur passenden {library.capitalize()}-Instanz wechseln und den Import prüfen.')
        raise JournalError('Die freigegebenen Ordner stimmen nicht mit einem offenen Importjournal überein.')
    _, movie_root, torrent_root = _roots(config, library)
    save = _path(value.get('save_path'))
    if save != torrent_root:
        _path(str(save), torrent_root)
    _safe_prefix(save)
    files, missing = value.get('files'), value.get('missing_files')
    if (not isinstance(files, list) or not 1 <= len(files) <= 10000
            or not isinstance(missing, list) or len(missing) > 256):
        raise JournalError('Ein Importjournal enthält keine eindeutige vollständige Dateiliste.')
    seen = set()
    for row in files:
        if (not isinstance(row, dict) or not _file_identity(row.get('identity'))
                or not _hex(row.get('sha256'), 64) or type(row.get('existed')) is not bool
                or type(row.get('length')) is not int or row['length'] < 0):
            raise JournalError('Ein Importjournal enthält ungültige Dateinachweise.')
        if 'torrent_anchor' in row:
            _safe_prefix(_path(row['torrent_anchor'], torrent_root), file=True)
        source = _path(row.get('source'), torrent_root if 'torrent_anchor' in row else movie_root)
        target = _path(row.get('target'), save)
        if _key(target) in seen:
            raise JournalError('Ein Importjournal enthält überlappende Dateiziele.')
        seen.add(_key(target))
        _safe_prefix(source, file=True)
        _safe_prefix(target, file=True)
    try:
        linked_inventory.validate_rows(config, files, movie_root, save)
    except ClientError:
        raise JournalError('Importjournal: Begleitdateien aus dem Quelltorrent sind nicht sicher zugeordnet.') from None
    for row in missing:
        relative = row.get('relative_path') if isinstance(row, dict) else None
        if (not isinstance(relative, str) or not relative or '\\' in relative or ':' in relative
                or PurePosixPath(relative).is_absolute() or any(part in {'', '.', '..'} for part in relative.split('/'))
                or not (row.get('kind') == 'nfo' and PurePosixPath(relative).suffix.casefold() == '.nfo'
                        or row.get('kind') == 'subtitle' and PurePosixPath(relative).suffix.casefold() in _SUBTITLE)
                or type(row.get('length')) is not int or row['length'] <= 0):
            raise JournalError('Ein Importjournal enthält ungültige fehlende Begleitdateien.')
        target = save.joinpath(*relative.split('/'))
        if _key(target) in seen:
            raise JournalError('Ein Importjournal enthält überlappende Begleitdateien.')
        seen.add(_key(target))
        _safe_prefix(target, file=True)
    if sum(row['length'] for row in missing) * 100 > sum(row['length'] for row in files + missing):
        raise JournalError('Ein Importjournal enthält einen unzulässigen Umfang fehlender Begleitdateien.')
    value['reason'] = _redact_reason(config, value['reason']) if value['reason'] else ''
    if value['global_blocked']:
        raise JournalError(value['reason'] or 'Ein Importjournal meldet einen ungelösten Infrastrukturfehler.')
    return value


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate journal field')
        result[key] = value
    return result


def _read_pending(config, directory):
    names = os.listdir(directory.fd if directory.fd is not None else directory.path)
    if any(name.endswith('.tmp') for name in names):
        raise JournalError('Ein Importjournal wurde nicht vollständig gespeichert. Weitere Importe bleiben gesperrt.')
    names = sorted(name for name in names if name.endswith('.json'))
    if len(names) > MAX_PENDING:
        raise JournalError('Zu viele offene Importjournale; manuelle Prüfung erforderlich.')
    result, total = [], 0
    for name in names:
        if not re.fullmatch(r'[0-9a-f]{32}\.json', name):
            raise JournalError('Ein Importjournal hat einen ungültigen Dateinamen.')
        before = directory.stat(name)
        if (before is None or before.st_size > MAX_JOURNAL_BYTES or before.st_nlink != 1
                or getattr(before, 'st_file_attributes', 0) & 0x400):
            raise JournalError('Ein Importjournal ist nicht sicher lesbar oder überschreitet die erlaubte Größe.')
        total += before.st_size
        if total > MAX_PENDING_BYTES:
            raise JournalError('Offene Importjournale überschreiten die erlaubte Gesamtgröße.')
        fd = directory.open(name, os.O_RDONLY)
        try:
            opened = os.fstat(fd)
            if _identity(opened) != _identity(before) or opened.st_size != before.st_size:
                raise JournalError('Ein Importjournal wurde beim Öffnen verändert.')
            with os.fdopen(fd, 'rb', closefd=False) as handle:
                raw = handle.read(MAX_JOURNAL_BYTES + 1)
            after = directory.stat(name)
            if (after is None or _signature(after) != _signature(before)
                    or _signature(os.fstat(fd)) != _signature(opened) or len(raw) != before.st_size):
                raise JournalError('Ein Importjournal wurde während des Lesens verändert.')
            value = json.loads(raw, object_pairs_hook=_unique_object)
        finally:
            os.close(fd)
        result.append(_validate(config, value, name))
    return result


def read_pending_imports(config, *, directory=None):
    """Return scoped v2 receipts; any uncertain journal infrastructure blocks all."""
    try:
        if directory is not None:
            return _read_pending(config, directory)
        root = _path(config.config_dir)
        with _Directory(root) as config_dir:
            try:
                (root / 'imports').lstat()
            except FileNotFoundError:
                return []
            with _Directory(root / 'imports') as journals:
                return _read_pending(config, journals)
    except JournalError:
        raise
    except Exception:
        raise JournalError('Ein Importjournal ist unlesbar, unsicher oder ungültig. Weitere Importe bleiben gesperrt.') from None


def plan_conflicts(plan, pending):
    """Keep movie/hash, path and inode overlaps isolated from unrelated imports."""
    if not isinstance(plan, dict):
        raise JournalError('Importkonflikte können ohne gültigen Plan nicht sicher geprüft werden.')
    paths, identities = set(), set()
    try:
        for row in plan.get('files', []):
            for field in ('source', 'target', 'torrent_anchor'):
                if field == 'torrent_anchor' and field not in row:
                    continue
                path = _path(row.get(field))
                _safe_prefix(path, file=True)
                paths.add(_key(path))
                try:
                    value = path.lstat()
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(value.st_mode):
                    raise JournalError('Ein Importpfad bezeichnet keine reguläre Datei.')
                identities.add(tuple(_identity(value)))
            signature = row.get('source_signature')
            if isinstance(signature, str) and signature.startswith('sha256:'):
                value = json.loads(signature[7:])
                if not isinstance(value, list) or len(value) != 5 or not _file_identity(value[:2]):
                    raise ValueError()
                identities.add(tuple(value[:2]))
        for row in plan.get('missing_files', []):
            path = _path(plan['save_path']).joinpath(*row['relative_path'].split('/'))
            _safe_prefix(path, file=True)
            paths.add(_key(path))
        result = []
        for journal in pending:
            other_paths = {_key(row[field]) for row in journal['files']
                           for field in ('source', 'target', 'torrent_anchor') if field in row}
            other_paths.update(_key(Path(journal['save_path']).joinpath(*row['relative_path'].split('/')))
                               for row in journal['missing_files'])
            overlaps = (bool(paths & other_paths)
                        or any(_key(parent) in other_paths for path in paths for parent in Path(path).parents)
                        or any(_key(parent) in paths for path in other_paths for parent in Path(path).parents))
            other_identities = {tuple(row['identity']) for row in journal['files']}
            for other_path in other_paths:
                try:
                    value = Path(other_path).lstat()
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(value.st_mode):
                    other_identities.add(tuple(_identity(value)))
            same_file = (plan.get('library', 'radarr') == journal.get('library', 'radarr')
                         and plan.get('movie_id') == journal['movie_id'])
            if (same_file or plan.get('infohash') == journal['infohash']
                    or overlaps or identities & other_identities):
                result.append(journal)
        return result
    except JournalError:
        raise
    except Exception:
        raise JournalError('Importkonflikte konnten nicht sicher geprüft werden.') from None
