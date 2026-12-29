"""Verify a single replacement alongside the original movie NFO before committing it."""

from contextlib import contextmanager
import hashlib

from . import srrdb
from .candidate_files import Evidence
from .clients import ClientError
from .scanner import _check_cancel
from .srrdb_stage import stage_nfo
from .torrent_import_plan import _ContentMismatch, _Sources, _match_sources, _reader, _verify


@contextmanager
def verified_replacement(config, data, metadata, movie, library, video_path, signature, selection,
                         progress, cancel):
    """Only yield a committable file after a fresh, complete source-only piece proof."""
    evidence = Evidence(metadata)
    paths = _Sources(config, evidence=evidence)
    paths.separate_torrent_root()
    files, missing = _match_sources(paths, metadata, movie, library, video_path, cancel)
    old = evidence.single_nfo()
    video = paths.source(video_path)
    if old is None or old.path.parent != video.path.parent:
        raise ClientError('Keine eindeutig zugeordnete NFO neben dem Film. Bitte erneut suchen.')
    if old.st.st_nlink != 1:
        raise ClientError('Die bisherige NFO hat weitere Hardlinks oder die Linkzahl ist unklar. Sie bleibt erhalten.')
    if old.signature != signature:
        raise ClientError('Die bisherige NFO wurde seit der Suche geändert. Bitte erneut suchen.')
    index = next(i for i, row in enumerate(evidence.rows) if row['kind'] == 'nfo')
    item = metadata['files'][index]
    others = {row['relative_path']: row for row in files if row['kind'] != 'nfo'}
    if missing or len(others) + 1 != len(metadata['files']) or item['length'] != selection['size']:
        raise ClientError('Der Torrent ist mit dieser NFO nicht vollständig prüfbar.')
    _check_cancel(cancel)
    payload = srrdb.download_nfo(selection['release'], selection['filename'], selection['size'], selection['crc'])
    _check_cancel(cancel)
    with stage_nfo(video, payload) as staged:
        if staged.old.path != old.path or staged.old.signature != signature:
            raise ClientError('Die bisherige NFO wurde während des Downloads geändert.')
        substitute = dict(item, kind='nfo', source=str(staged.source.path), source_signature=staged.source.signature)
        # Keep the original file order, especially for pieces spanning NFO and video.
        ordered = [substitute if i == index else others[row['relative_path']]
                   for i, row in enumerate(metadata['files'])]
        proof = dict(torrent_bytes=data, infohash=metadata['infohash'], torrent_name=metadata['name'],
                     tracker_domains=metadata['tracker_domains'], files=ordered, missing_files=[], library='radarr')
        try:
            _verify(config, proof, progress, cancel, preparing=True, source_only=True)
        except _ContentMismatch:
            raise ClientError('Die neue NFO und die Filmdateien stimmen zusammen nicht mit dem Torrent überein.') from None
        if substitute['sha256'] != hashlib.sha256(payload).hexdigest():
            raise ClientError('Die geprüfte NFO stimmt nicht mehr mit dem Download überein.')
        evidence.sources[index] = staged.source
        original_name = item['relative_path'].rsplit('/', 1)[-1]
        same_name = selection['filename'].casefold() == original_name.casefold()
        evidence.rows[index].update(candidates=1, source='library' if same_name else 'renamed')
        read = _reader(paths, ordered)

        def commit():
            _check_cancel(cancel)
            if any(read(row).signature != row['source_signature'] for row in ordered):
                raise ClientError('Eine Quelldatei wurde nach der Prüfung geändert. Bitte erneut suchen.')
            return staged.commit(selection['filename'])

        yield evidence.report(), commit
