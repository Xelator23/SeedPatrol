"""Search packs before episodes. Only verified video files cover a tracker."""

from collections import defaultdict
import re

from .clients import ClientError
from .qui_search_client import QuiRateLimitError
from .scanner import _check_cancel


def episode_numbers(row):
    return list(dict.fromkeys(ep['number'] for ep in row['episodes']))


class SeriesSearch:
    def __init__(self, proof):
        selection = proof['selection']
        self.groups = selection['groups']
        self.mappings = selection['mappings']
        self.series_scope = selection['series_scope']
        self.episode_only = selection['episode_only'] or selection.get('retry_episodes_only', False)
        self.packs_only = selection['packs_only']
        self.indexers = list(proof['indexers'])
        self.tvdb_indexers = {i for i, row in proof['indexers'].items() if row.get('tvdb_search')}
        self.title_indexers = {i for i, row in proof['indexers'].items() if row.get('tv_title_search', True)}
        self.by_season = defaultdict(set)
        self.covered = defaultdict(set)
        self.packs = defaultdict(list)
        self.notices = defaultdict(list)
        self.searched = set()
        self.skip_packs = set(selection.get('skip_pack_seasons', ()))
        for planned in proof['movies']:
            row = planned['raw']
            self.by_season[row['series_id'], row['season']].add(row['id'])

    def steps(self, planned_files):
        # A later season can return a multi-season release. Finish the pack
        # pass before asking any tracker for an individual episode.
        if not self.episode_only:
            for index, planned in enumerate(planned_files):
                pack = self.pack_request(planned['raw'])
                # Pack-only jobs finish each file during this pass. A missing
                # request means its season is already accounted for.
                if pack or self.packs_only:
                    yield index, planned, pack
            if self.packs_only:
                return
            self.resolve_coverage()
        # A file is searched once per distinct episode number, even when
        # multiple trackers still need it or we fall back to another title.
        self.episode_counts = {planned['raw']['id']: len(episode_numbers(planned['raw']))
                               for planned in planned_files if self.remaining(planned['raw']['id'])}
        for index, planned in enumerate(planned_files):
            yield index, planned, None

    def resolve_coverage(self):
        # Two overlapping packs cannot both be imported. Apply the same
        # largest-first order as the queue so that gaps get a single lookup.
        for tracker, packs in self.packs.items():
            covered = set()
            for ids in sorted(packs, key=len, reverse=True):
                if covered.isdisjoint(ids):
                    covered.update(ids)
            self.covered[tracker] = covered

    def pack_request(self, row):
        key = row['series_id'], row['season']
        if self.episode_only or key in self.skip_packs or key in self.searched:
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

    def queries(self, row, indexers):
        # A title can be an additional name filter even when the TVDB ID
        # matches. Submit these as separate searches to the relevant indexers.
        tvdb = row.get('tvdb_id')
        if type(tvdb) is int and 1 <= tvdb <= 999999999999:
            yield dict(tvdbId=tvdb), [i for i in indexers if i in self.tvdb_indexers]
            indexers = [i for i in indexers if i in self.title_indexers]
        title = row['series_title']
        translated = row.get('series_title_de') or ''
        if translated and translated.casefold() != title.casefold():
            translated = re.sub(r'\s*\((?:19|20)\d{2}\)$', '', translated)
            translated = ' '.join(re.sub(r'[:–—]', ' ', translated).split())
            if translated and translated.casefold() != title.casefold():
                yield dict(title=translated), indexers
        yield dict(title=title), indexers

    @staticmethod
    def query(client, row, show, indexers, cancel, *, packs):
        numbers = [None] if packs else episode_numbers(row)
        candidates, notices, seen = [], [], set()
        for number in numbers:
            _check_cancel(cancel)
            try:
                reply = client.search_tv(show, indexers, row['season'], number)
            except QuiRateLimitError:
                raise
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
