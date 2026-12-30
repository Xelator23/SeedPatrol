"""Short-lived, instance-bound import queue for one complete scheduled search."""

import json
import time

from . import library_tags
from .clients import ClientError
from .qui_search_manager import MAX_JOB_BYTES, MAX_JOB_CANDIDATES, MAX_REF_BYTES, QuiSearchManager


class ScheduledImports(QuiSearchManager):
    """Keep only verified references across search batches. Never re-arm them after restart."""

    def _load(self):
        self._stop = self.worker.cancel
        self._job = None
        self._bytes = self._ref_bytes = 0
        self.problem = ''

    def _save(self):
        # The scheduler claimed this slot on disk before the scan. Each import
        # uses the normal file journal and History, never the manual search key.
        pass

    @staticmethod
    def _eligible(candidate):
        return QuiSearchManager._eligible(candidate) and candidate['verification'].get('complete') is True

    def collect(self, proof, job, refs):
        if self.problem:
            return
        selection = proof['selection']
        if self._job is None:
            self._active_proof = dict(movies=[], indexers={}, selection=dict(
                library=self.store.library, episode_only=False, packs_only=False, series_scope=None,
                groups=[], tracker_ids=[], mappings={}))
            self._job = self._new_job(self._active_proof)
        combined = self._active_proof
        scope = combined['selection']
        if (job['status'] != 'completed' or not all(movie['complete'] for movie in job['movies'])
                or selection['library'] != scope['library'] or job['_binding'] != self._job['_binding']):
            self.problem = 'Suchauftrag unvollständig oder Verbindung geändert.'
            return
        for group in selection['groups']:
            key = group['id']
            if key not in scope['mappings']:
                scope['tracker_ids'].append(key)
                scope['groups'].append(group)
                scope['mappings'][key] = selection['mappings'][key]
            elif group not in scope['groups'] or scope['mappings'][key] != selection['mappings'][key]:
                self.problem = 'Tracker-Zuordnung während der Suche geändert.'
                return
        for identity, indexer in proof['indexers'].items():
            if combined['indexers'].setdefault(identity, indexer) != indexer:
                self.problem = 'Qui-Indexer während der Suche geändert.'
                return
        for movie in job['movies']:
            hits = [c for c in movie['candidates'] if self._eligible(c)]
            if not hits:
                continue
            # Keep the original result row intact for the History update. Do
            # not retain entire Arr snapshots, earlier batches or unverified URLs.
            self._bytes += len(json.dumps(movie, ensure_ascii=False).encode())
            for candidate in hits:
                token = candidate['id']
                ref = refs.get(token)
                if (not ref or ref['proof'] is not proof or ref['job_id'] != job['job_id']
                        or ref['movie_id'] != movie['movie_id'] or not ref.get('verified_hash')
                        or token in self._refs):
                    self.problem = 'Eine bestätigte Torrent-Freigabe fehlt oder ist nicht eindeutig.'
                    return
                self._ref_bytes += ref['bytes']
                if (self._bytes > MAX_JOB_BYTES or self._ref_bytes > MAX_REF_BYTES
                        or len(self._refs) >= MAX_JOB_CANDIDATES):
                    self.problem = 'Zu viele Treffer für einen automatischen Import. Auswahl einschränken.'
                    return
                self._refs[token] = dict(ref, job_id=self._job['job_id'], proof=combined)
            self._job['movies'].append(movie)

    def _assert_auto(self, job_id, proof):
        super()._assert_auto(job_id, proof)
        if not self.allowed():
            raise ClientError('Auto-Import deaktiviert oder Einstellungen geändert.')

    def _worker_state(self):
        auto = self._job['auto_import']
        self.worker.progress(dict(phase='qui_auto_import', detail=auto['reason'],
                                  current=auto['current'], total=auto['total'],
                                  bytes_done=auto.get('bytes_done', 0), bytes_total=auto.get('bytes_total', 0),
                                  cancellable=auto.get('cancellable', True)))

    def execute(self, row, allowed):
        if self.problem:
            return 'Auto-Import ausgelassen. ' + self.problem, True
        if not self._refs:
            return 'Auto-Import · Keine vollständig bestätigten Treffer.', False
        if not allowed() or any(ref['expires'] <= time.monotonic() for ref in self._refs.values()):
            return 'Auto-Import ausgelassen. Einstellungen geändert oder Freigabe abgelaufen.', True
        self.allowed = allowed
        self.worker.progress(dict(phase='qui_auto_import', detail='Importziele prüfen', current=0,
                                  total=len(self._refs), cancellable=True, bytes_done=0, bytes_total=0))
        with self.imports.scheduled(self.config, self.store) as scoped:
            self.imports = scoped
            binding = scoped._binding()
            tags = library_tags.import_tags(self, self.store.library, row['import_tags'])
            requested = dict(category=row['import_category'], tags=tags, connection_id=row['import_connection'])
            rules = self._auto_rules(self._active_proof, **requested)
            if not allowed() or binding != scoped._binding():
                return 'Auto-Import ausgelassen. Einstellungen geändert.', True
            self._arm_imports(requested, rules, binding)
            self._job['status'] = 'completed'
            self._run_auto_only(self._active_proof)
        auto = self._job['auto_import']
        summary = (f"Auto-Import · {auto['added']} hinzugefügt, {auto['already_exists']} vorhanden, "
                   f"{auto['skipped']} übersprungen, {auto['needs_review']} zu prüfen, {auto['failed']} Fehler.")
        if auto['status'] != 'completed':
            return summary + ' ' + auto['reason'], True
        if auto['unresolved_trackers']:
            return summary + ' Zielpfad nicht für alle Tracker eindeutig.', True
        return summary, bool(auto['failed'] or auto['needs_review'])
