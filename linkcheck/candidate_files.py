"""Pair release companions without treating a name or byte count as content proof."""

from pathlib import Path, PurePosixPath

from . import candidate_pieces, linked_inventory
from .clients import ClientError
from .nfo_pieces import _stable
from .repair_plan import _SUBTITLE, _VIDEO, _sample
from .scanner import _check_cancel


_LABELS = {'nfo': 'NFO', 'subtitle': 'Untertitel', 'sample': 'Sample', 'other': 'Zusatzdatei'}


def kind_of(relative):
    extension = relative.suffix.casefold()
    if extension in _VIDEO:
        return 'sample' if _sample(relative) else 'video'
    if extension in _SUBTITLE:
        return 'subtitle'
    return 'nfo' if extension == '.nfo' else 'other'


class Evidence:
    """Keep local paths private. Only counts, fixed enums and lengths go to the UI."""
    def __init__(self, metadata):
        self.metadata = metadata
        self.sources = [None] * len(metadata['files'])
        self.rows = [dict(kind=kind_of(PurePosixPath(item['relative_path'])), length=item['length'],
                          verified_bytes=0, status='unchecked', candidates=0, source='none')
                     for item in metadata['files']]
        self.problem = None
        self._independent_failure = False
        self.unread_nfos = []

    def _bad_piece(self, owners):
        # Per-file totals cannot distinguish one shared failure from a bad
        # video-only block plus a separate bad NFO block.
        if not any(self.rows[i]['kind'] == 'nfo' for i in owners):
            self._independent_failure = True

    def nfo_conflict(self, diagnostics):
        """Diagnose only fully examined manifests. Never an import decision."""
        if self._independent_failure:
            return None
        conflict = shared = False
        for row in diagnostics['files']:
            if row['status'] == 'verified':
                continue
            if (row['kind'] == 'nfo' and row['status'] in {'size_mismatch', 'mismatch'}
                    and row['candidates'] == 1 and row['length']):
                conflict = True
            elif (row['kind'] == 'video' and row['status'] in {'partial', 'mismatch'}
                  and row['verified_bytes'] * 100 >= row['length'] * 99):
                # With no other gaps, only a shared NFO boundary is uncertain.
                shared = True
            else:
                return None
        if not conflict:
            return None
        # Size conflicts are excluded from piece reads. The local NFO must
        # still exist, be unchanged, and belong to just one release entry.
        used = {file.identity for file in self.sources if file is not None}
        for file in self.unread_nfos:
            if file.identity in used:
                return None
            used.add(file.identity)
            _stable(file)
        return 'probable' if shared else 'confirmed'

    def single_nfo(self):
        """Return the sole NFO considered, including one rejected for size."""
        indices = [i for i, row in enumerate(self.rows) if row['kind'] == 'nfo']
        if len(indices) != 1:
            return None
        source = self.sources[indices[0]]
        if source is None and len(self.unread_nfos) == 1:
            source = self.unread_nfos[0]
        return source

    def report(self, verified=None, mismatches=()):
        rows = []
        for i, (row, source) in enumerate(zip(self.rows, self.sources)):
            if source is not None:
                count = row['length'] if verified is None else verified[i]
                status = ('mismatch' if i in mismatches else 'verified' if count == row['length']
                          else 'partial' if count else 'unchecked')
                row = dict(row, status=status, verified_bytes=count)
            rows.append(row)
        return dict(total_bytes=self.metadata['total_length'],
                    checked_bytes=sum(row['verified_bytes'] for row in rows), files=rows)

    def partial(self, progress, cancel):
        verified, mismatches = candidate_pieces.partial_proof(self.metadata, self.sources, progress, cancel,
                                                             on_mismatch=self._bad_piece)
        return self.report(verified, mismatches)

    def failed_piece(self, index, progress, cancel):
        # _verify stops at the first mismatch. Credit only earlier, fully
        # verified pieces. A shared failed piece cannot identify the bad file.
        size = self.metadata['piece_length']
        start, stop = index * size, (index + 1) * size
        verified, mismatches, offset = [], set(), 0
        for i, row in enumerate(self.rows):
            length = row['length']
            verified.append(max(0, min(length, start - offset)))
            if length and offset < stop and offset + length > start:
                mismatches.add(i)
            offset += length
        self._bad_piece(mismatches)
        # After an NFO boundary, prove all remaining files, including extras.
        # Do not rescan the prefix or continue after a video-only mismatch.
        later_video = (all(self.rows[i]['kind'] != 'video' for i in mismatches)
                       and any(row['kind'] == 'video' and verified[i] < row['length']
                               for i, row in enumerate(self.rows)))
        if stop < offset and (not self._independent_failure or later_video):
            def continue_after_failure(owners):
                # If an initial NFO shares a piece with an unrelated movie,
                # one independently bad movie piece is enough to rule it out.
                self._bad_piece(owners)
                return not self._independent_failure

            later, bad = candidate_pieces.partial_proof(self.metadata, self.sources, progress, cancel,
                                                        start_piece=index + 1, on_mismatch=continue_after_failure)
            verified = [a + b for a, b in zip(verified, later)]
            mismatches.update(bad)
        return self.report(verified, mismatches)


class Choices:
    """File names narrow candidates. Equal-length alternatives need piece evidence."""
    def __init__(self, relative, length, names):
        self.relative, self.length = relative, length
        self.names = {name.casefold() for name in names}
        self.kind = kind_of(relative)
        self.preferred, self.renamed = {}, {}
        self.wrong_size = {}
        self.allowed_videos = None

    def add(self, source, anchor=None, *, sample=False, strict_nfo=False):
        path = source.path
        if path.suffix.casefold() != self.relative.suffix.casefold():
            return
        named = path.name.casefold() in self.names
        if self.kind == 'other':
            if not named or self.allowed_videos is not None and path.suffix.casefold() not in linked_inventory._OTHER:
                return
        if self.kind == 'sample' and not sample:
            return
        if source.st.st_size != self.length:
            if named or strict_nfo and self.kind == 'nfo':
                self.wrong_size.setdefault(source.identity, source)
            return
        # Multiple paths to the same inode are not competing file contents.
        bucket = self.preferred if named else self.renamed
        bucket.setdefault(source.identity, (source, anchor))

    def candidates(self):
        # A conflicting name must not hide a different, piece-confirmed source.
        return {**self.renamed, **self.preferred}

    def problem(self, row):
        label = _LABELS[self.kind]
        size = f'{self.length:,}'.replace(',', '.') + ' Byte'
        if row['status'] == 'ambiguous':
            return f"{label} nicht eindeutig. {row['candidates']} mögliche Dateien mit je {size}."
        if row['status'] == 'size_mismatch':
            return f"{label} hat eine abweichende Größe. Erwartet werden {size}."
        return f'{label} fehlt ({size}).'


def assemble(paths, metadata, videos, choices_for, cancel):
    """Use one resolution for search, manual preview and automatic import."""
    evidence = paths.evidence or Evidence(metadata)
    rows, sources = evidence.rows, evidence.sources
    used = {video.identity for video in videos.values()}
    choices, anchors = {}, {}
    isolated = set()
    offset = 0
    for i, item in enumerate(metadata['files']):
        _check_cancel(cancel)
        end = offset + item['length']
        if (offset % metadata['piece_length'] == 0 and item['length']
                and (end == metadata['total_length'] or end % metadata['piece_length'] == 0)):
            isolated.add(i)
        offset = end
        relative = PurePosixPath(item['relative_path'])
        if relative in videos:
            sources[i] = videos[relative]
            rows[i].update(candidates=1, source='library')
        else:
            choices[i] = choices_for(relative, item['length'])

    def select(index, source, anchor):
        sources[index] = source
        if anchor:
            anchors[index] = anchor
        else:
            anchors.pop(index, None)
        name = choices[index].relative.name
        rows[index]['source'] = ('torrent' if anchor else 'library'
                                 if source.path.name.casefold() == name.casefold() else 'renamed')

    def resolve(indices, *, probe_local=False):
        retry = set()
        # Provisional choices let adjacent files contribute to shared pieces.
        # Neither the resulting choice nor the probe authorizes a link.
        for i in indices:
            entry = choices[i]
            candidates = entry.candidates()
            rows[i].update(candidates=len(candidates), source='none')
            sources[i] = None
            anchors.pop(i, None)
            best = entry.preferred or candidates
            if len(best) == 1:
                select(i, *next(iter(best.values())))
        for i in indices:
            _check_cancel(cancel)
            entry = choices[i]
            candidates = entry.candidates()
            unrelated_sub = (entry.kind == 'subtitle' and i in isolated and not entry.preferred
                             and not entry.wrong_size and len(candidates) == 1)
            if not candidates or (len(candidates) == 1 and not unrelated_sub
                                  and not (probe_local and entry.kind in ('nfo', 'subtitle'))):
                continue
            chosen = candidate_pieces.choose_source(metadata, sources, i,
                                                    [file for file, _ in candidates.values()], cancel)
            if chosen is not None:
                select(i, *candidates[chosen.identity])
            elif unrelated_sub:
                # A nonmatching, differently named subtitle with its own pieces
                # is unrelated. Do not lose the isolated missing-file exception.
                sources[i] = None
                anchors.pop(i, None)
                rows[i].update(candidates=0, source='none')
                entry.renamed.clear()
            elif probe_local:
                # A local NFO may have been regenerated by the media manager.
                # Keep the original for full verification if no alternative exists.
                retry.add(i)
        return retry

    linked_video = any(video.st.st_nlink > 1 for video in videos.values())
    retry = resolve(choices, probe_local=linked_video)
    unresolved = [i for i in choices if sources[i] is None or i in retry]
    if unresolved and linked_video:
        companions = linked_inventory.lookup(paths.config, list(videos.values()), cancel)
        for file, anchor in companions:
            _check_cancel(cancel)
            linked = Path(anchor)
            try:
                stat = linked.stat(follow_symlinks=False)
            except OSError:
                continue
            for i in unresolved:
                allowed = choices[i].allowed_videos
                if allowed is not None and (stat.st_dev, stat.st_ino) not in allowed:
                    continue
                choices[i].add(file, anchor, sample=_sample(file.path.relative_to(linked.parent)))
        if companions:
            resolve(unresolved)

    files, missing = [], []
    for i, item in enumerate(metadata['files']):
        source, row = sources[i], rows[i]
        kind = row['kind']
        if kind != 'video':
            entry = choices[i]
            if source is not None and source.identity in used:
                evidence.problem = evidence.problem or 'Eine Begleitdatei würde mehrfach verwendet.'
                sources[i] = None
                row.update(status='ambiguous', source='none')
                continue
            if source is None:
                if row['candidates']:
                    row['status'] = 'ambiguous'
                elif entry.wrong_size:
                    row.update(status='size_mismatch', candidates=len(entry.wrong_size))
                    if kind == 'nfo' and len(entry.wrong_size) == 1:
                        evidence.unread_nfos.extend(entry.wrong_size.values())
                else:
                    row['status'] = 'missing'
                if row['status'] != 'missing' or kind not in ('nfo', 'subtitle'):
                    evidence.problem = evidence.problem or entry.problem(row)
                else:
                    missing.append(dict(item, kind=kind))
                continue
            used.add(source.identity)
        # The import format treats samples as extras, never as main videos.
        record = dict(item, source=str(source.path), kind='other' if kind == 'sample' else kind,
                      source_signature=source.signature, sha256='')
        if i in anchors:
            record['torrent_anchor'] = anchors[i]
        files.append(record)
    if evidence.problem and paths.evidence is None:
        raise ClientError(evidence.problem)
    return files, missing
