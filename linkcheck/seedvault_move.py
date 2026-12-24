"""Check qBittorrent's category relocation without moving any files ourselves."""

from pathlib import Path

from . import seedvault_links as links
from .clients import ClientError
from .repair_fs import _Directory, _check_dirs, _path
from .scanner import _torrent_path


def _parent(path, root):
    """Check all existing ancestors even if qBittorrent must create subfolders."""
    while True:
        try:
            return path, _check_dirs(path).st_dev
        except FileNotFoundError:
            if path == root:
                raise ClientError('Der freigegebene Torrent-Ordner fehlt.') from None
            path = path.parent


def preflight(config, save, target, files):
    root, old, new = _path(config.torrent_root), _path(save), _path(target)
    if not old.is_relative_to(root) or not new.is_relative_to(root):
        raise ClientError('Der Kategorieordner liegt außerhalb des freigegebenen Torrent-Ordners.')
    if old == new:
        return
    with links._errors():
        device = _check_dirs(old).st_dev
        seen = set()
        # The client moves the entire torrent, including samples and extras
        # that were not selected for the media library.
        for row in files:
            path = _torrent_path(new, row['name'])
            if path == new or path in seen:
                raise ClientError('Kein eindeutiger Zielpfad für alle Torrent-Dateien.')
            seen.add(path)
            source = old / path.relative_to(new)
            source_parent, source_device = _parent(source.parent, root)
            parent, target_device = _parent(path.parent, root)
            if device != source_device or device != target_device:
                raise ClientError('Der Kategoriewechsel würde eine Dateisystemgrenze überschreiten.')
            if source_parent == source.parent:
                with _Directory(source_parent) as directory:
                    directory.stat(source.name)  # Reject symlinks even for unlinked extras.
            if parent == path.parent:
                with _Directory(parent) as directory:
                    if directory.stat(path.name) is not None:
                        raise ClientError('Im Kategorieordner ist ein Dateiziel bereits belegt. '
                                          'qBittorrent wurde nicht zum Verschieben aufgefordert.')


def file_layout(files):
    # Peer availability can change between consecutive qBittorrent requests.
    return {f['name']: (f.get('size'), f.get('progress'), f.get('priority')) for f in files}


def check_shared(qbit, infohash, save, target, files):
    """A second torrent may seed the exact same path without a separate hardlink."""
    if Path(save) == Path(target):
        return
    with links._errors():
        paths = {_torrent_path(base, row['name']) for base in (save, target) for row in files}
        possible = paths | {parent for path in paths for parent in path.parents}
        for other in qbit.torrents():
            if other['hash'].lower() == infohash:
                continue
            content = other.get('content_path') or other.get('save_path')
            if not content or Path(content) not in possible:
                continue
            if any(_torrent_path(other['save_path'], f['name']) in paths for f in qbit.files(other['hash'])):
                raise ClientError('Ein anderer Torrent verwendet denselben Dateipfad. '
                                  'Verschieben würde diesen Torrent beeinträchtigen.')


def relocated(proof, target):
    """Keep the original inode stamps and library paths for post-move verification."""
    old, new = _path(proof['save_path']), _path(target)

    def mapped(item):
        relative = _path(item['source'], old).relative_to(old)
        return dict(item, source=str(new / relative))

    return ([mapped(v) for v in proof['videos']],
            [mapped(f) for f in proof['files'] if f['action'] != 'skip'])
