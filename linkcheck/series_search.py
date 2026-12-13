"""One pack search per season. Only verified video files cover a tracker."""

from collections import defaultdict

from .clients import ClientError
from .scanner import _check_cancel


class SeriesSearch:
    def __init__(self, proof):
        selection = proof['selection']
        self.groups = selection['groups']
        self.mappings = selection['mappings']
        self.series_scope = selection['series_scope']
        self.episode_only = selection['episode_only']
        self.indexers = list(proof['indexers'])
        self.by_season = defaultdict(set)
        self.covered = defaultdict(set)
        self.packs = defaultdict(list)
        self.notices = defaultdict(list)
        self.searched = set()
        for planned in proof['movies']:
            row = planned['raw']
            self.by_season[row['series_id'], row['season']].add(row['id'])

    def steps(self, planned_files):
        # A later season can return a multi-season release. Finish the pack
        # pass before asking any tracker for an individual episode.
        if not self.episode_only:
            for index, planned in enumerate(planned_files):
                pack = self.pack_request(planned['raw'])
                if pack:
                    yield index, planned, pack
            # Two overlapping packs cannot both be imported. Apply the same
            # largest-first order as the queue so that gaps get a single lookup.
            for tracker, packs in self.packs.items():
                covered = set()
                for ids in sorted(packs, key=len, reverse=True):
                    if covered.isdisjoint(ids):
                        covered.update(ids)
                self.covered[tracker] = covered
        for index, planned in enumerate(planned_files):
            yield index, planned, None

    def pack_request(self, row):
        key = row['series_id'], row['season']
        if self.episode_only or key in self.searched:
            return None
        self.searched.add(key)
        selected = self.by_season[key]
        missing = {idx for file_id in selected for idx in self.remaining(file_id)}
        if not missing:
            return None
        # A series search may also receive a release spanning several seasons.
        # It must still contain at least one selected file from this season.
        scope = self.series_scope or dict(series_id=key[0], season=key[1])
        return dict(scope=scope, selected=selected, indexers=[i for i in self.indexers if i in missing])

    def record(self, indexer_id, hosts, file_ids):
        for group in self.groups:
            tracker = group['id']
            if indexer_id in self.mappings[tracker] and set(hosts).intersection(group['hosts']):
                self.packs[tracker].append(file_ids)
                self.covered[tracker].update(file_ids)

    def remaining(self, file_id):
        needed = {idx for tracker, ids in self.mappings.items() if file_id not in self.covered[tracker] for idx in ids}
        return [idx for idx in self.indexers if idx in needed]

    @staticmethod
    def query(client, row, indexers, cancel, *, packs):
        show = dict(title=row['series_title'], tvdbId=row.get('tvdb_id'))
        numbers = [None] if packs else list(dict.fromkeys(ep['number'] for ep in row['episodes']))
        candidates, notices, seen = [], [], set()
        for number in numbers:
            _check_cancel(cancel)
            try:
                reply = client.search_tv(show, indexers, row['season'], number)
            except ClientError as error:
                # A failed pack lookup cannot prove an episode is unavailable.
                notices.append(str(error) or 'Seriensuche fehlgeschlagen.')
                continue
            if not reply['complete']:
                notices.append(reply.get('message') or 'Seriensuche unvollständig.')
            for candidate in reply['candidates']:
                if candidate['indexer_id'] not in indexers:
                    raise ClientError('Qui lieferte einen nicht angeforderten Indexer.')
                key = (candidate['indexer_id'], candidate.get('infohash_v1') or candidate.get('guid')
                       or candidate.get('download_url') or (candidate.get('title'), candidate.get('size')))
                if key not in seen:
                    candidates.append(candidate)
                    seen.add(key)
        return dict(candidates=candidates, complete=not notices, message=' '.join(dict.fromkeys(notices)))
