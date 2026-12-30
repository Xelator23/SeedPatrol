"""Optional follow-ups run in the same reservation as their scheduled scan."""

from collections import Counter, defaultdict
import logging
import time

from .clients import ClientError
from .history import record_history
from .qui_batch import MAX_ENTRIES
from .qui_search_manager import run_scheduled_search
from .repair_manager import run_scheduled_repairs
from .scheduled_import import ScheduledImports
from .tracker_groups import _hosts, _project_status

logger = logging.getLogger(__name__)
_LINKED = {'linked', 'shared'}


class _InstanceStore:
    """Keep local Arr IDs, snapshots and history bound to the scheduled instance."""

    def __init__(self, store, library, instance, evidence):
        self._store, self.library, self.instance = store, library, instance
        self.repair_evidence = evidence

    def __getattr__(self, key):
        return getattr(self._store, key)

    def active_instance(self, library):
        return self.instance if library == self.library else self._store.active_instance(library)

    def instance_registry(self):
        registry = self._store.instance_registry()
        if registry is not None:
            registry['active_instances'][self.library] = self.instance
        return registry

    def get_history(self, identity):
        return self._store.get_history(identity, scheduled_owner=(self.library, self.instance))

    def snapshot(self, library='radarr'):
        return self._store.snapshot(library, instance_id=self.active_instance(library))

    def set_snapshot(self, snapshot, library='radarr'):
        if library != self.library:
            raise ValueError('Falsche Bibliothek.')
        self._store.set_snapshot(snapshot, library, instance_id=self.instance)

    def append_history(self, event):
        if event.get('library') != self.library:
            raise ValueError('Falsche Bibliothek.')
        return self._store.append_history(event, instance_id=self.instance, scheduled=True)


def _selection(store):
    with store.lock:
        prefs = store.preferences()
        selected = set(prefs.get('selected_trackers') or ())
        groups = {g['id']: _hosts(g) for g in store.list_trackers()
                  if g['id'] in selected and not g.get('ignored')}
    return groups, prefs['missing_mode']


def _targets(snapshot, groups, mode):
    """Evaluate the same tracker groups as the sidebar, once per video file."""
    repairs, searches = [], defaultdict(list)
    rows = snapshot['movies']
    ids = Counter(row.get('id') for row in rows)
    for row in rows:
        identity = row.get('id')
        if type(identity) is not int or identity <= 0 or ids[identity] != 1 or not row.get('path'):
            continue
        raw = row.get('statuses') or {}
        statuses = {key: _project_status(raw, hosts)[0] for key, hosts in groups.items()}
        if mode == 'all' and any(s['status'] in _LINKED for s in statuses.values()):
            continue
        copies = [key for key, s in statuses.items() if s['status'] == 'copy']
        if (len(copies) == 1 and len(statuses[copies[0]].get('torrent_names', [])) == 1
                and all(s.get('status') in ('copy', 'missing', 'candidate') for s in raw.values())):
            repairs.append((identity, copies[0]))
        # A confirmed copy already has a torrent on that tracker.
        missing = tuple(key for key, s in statuses.items() if s['status'] in ('missing', 'candidate'))
        if missing:
            searches[missing].append(identity)
    return repairs, searches


class ScanActions:
    def __init__(self, manager, repairs, imports, search, releases, vault):
        self.manager, self.repairs, self.imports = manager, repairs, imports
        self.search, self.releases, self.vault = search, releases, vault

    def hints(self):
        config = self.manager.config
        groups, _ = _selection(self.manager.store)
        need_tracker = '' if groups else 'Zuerst mindestens einen Tracker auswählen.'
        repair = need_tracker if config.repair_enabled else 'Zuerst die Schreibfunktionen aktivieren.'
        search = need_tracker
        if not config.public()['qui_configured']:
            search = 'Zuerst Qui mit API-Schlüssel und Zielinstanz einrichten.'
        elif groups and not groups.keys() <= self.search._mappings().keys():
            search = 'Allen ausgewählten Trackern einen Qui-Indexer zuordnen.'
        return dict(repair_hint=repair, search_hint=search, import_hint=search or repair)

    def repair_busy(self):
        with self.manager.lock:
            imports = self.imports.public()
            repairs = self.repairs.public()
            return (imports['blocked'] or imports['pending_imports'] or imports['plan']
                    or repairs['blocked'] or repairs['plan'] or self.releases.public()['plan']
                    or self.vault.pending or self.vault.plan and self.vault.plan['expires'] > time.monotonic())

    def prepare(self, config, library, instance, row, enabled):
        if row.get('auto_repair') or row.get('auto_search'):
            return _Followup(self, config, library, instance, row, enabled)


class _Followup:
    """Freeze the maximum scope at launch. Disabling an action can still narrow it."""

    def __init__(self, actions, config, library, instance, row, enabled):
        self.actions, self.scans = actions, actions.manager
        self.config, self.library = config, library
        self.row, self.enabled = row, enabled
        self.repair_evidence = {} if row.get('auto_repair') else None
        self.store = _InstanceStore(self.scans.store, library, instance, self.repair_evidence)
        self.selection = _selection(self.store)
        self.mappings = actions.search._mappings() if row.get('auto_search') else None

    def _allowed(self, flag):
        return (not self.scans.cancel.is_set() and self.enabled(flag)
                and _selection(self.store) == self.selection)

    def _repair(self, snapshot):
        if self.actions.repair_busy():
            return 'Reparatur wegen offener Vorgänge zurückgestellt.', True
        candidates, _ = _targets(snapshot, *self.selection)
        if not candidates:
            return 'Keine eindeutigen SHA-Kopien für die Reparatur.', False
        self.scans.progress(dict(phase='automation_repair', detail='Hardlinks prüfen', cancellable=True,
                                 current=0, total=len(candidates), bytes_done=0, bytes_total=0))
        counts = run_scheduled_repairs(self.actions.repairs, self.config, self.store, self.library,
                                       candidates, lambda: self._allowed('auto_repair'))
        linked, skipped, failed = counts['repaired'], counts['skipped'], counts['failed']
        links = '1 Hardlink erstellt' if linked == 1 else f'{linked} Hardlinks erstellt'
        return f'{links}, {skipped} übersprungen, {failed} Fehler.', bool(failed or skipped)

    def _search(self, snapshot):
        _, batches = _targets(snapshot, *self.selection)
        if not batches:
            return 'Keine offenen Dateien für die Cross-Seed-Suche.', False
        searched = matches = failed = 0
        pending = (ScheduledImports(self.config, self.store, self.scans, self.actions.imports)
                   if self.row.get('auto_import') else None)
        options = {'pending': pending} if pending is not None else {}
        total = sum(map(len, batches.values()))
        self.scans.progress(dict(phase='automation_search', detail='Cross-Seed-Suche vorbereiten',
                                 current=0, total=total, cancellable=True,
                                 bytes_done=0, bytes_total=0))
        for trackers, ids in batches.items():
            for start in range(0, len(ids), MAX_ENTRIES):
                if not self._allowed('auto_search') or self.actions.search._mappings() != self.mappings:
                    return 'Cross-Seed-Suche wegen geänderter Einstellungen beendet.', True
                counts = run_scheduled_search(self.config, self.store, self.scans, self.library,
                                              ids[start:start + MAX_ENTRIES], list(trackers),
                                              offset=searched, total=total, **options)
                searched += counts['searched']
                matches += counts['matches']
                failed += counts['failed']
        hits = '1 bestätigter Treffer' if matches == 1 else f'{matches} bestätigte Treffer'
        report = f'Cross-Seed-Suche · {searched} geprüft, {hits}, {failed} unvollständig.'
        incomplete = bool(failed or searched != total)
        if pending is None:
            return report, incomplete
        # A match in an early batch must never trigger writes before the last
        # tracker/series has completed successfully.
        if incomplete:
            return report + ' Auto-Import wegen unvollständiger Suche ausgelassen.', True
        if self.actions.repair_busy():
            return report + ' Auto-Import wegen offener Vorgänge ausgelassen.', True

        def allowed():
            return (self._allowed('auto_import') and self.enabled('auto_search')
                    and self.actions.search._mappings() == self.mappings)

        try:
            message, partial = pending.execute(self.row, allowed)
        except Exception as error:
            logger.error('Scheduled import failed (%s)', type(error).__name__)
            reason = str(error) if isinstance(error, ClientError) else 'Importeinstellungen und Verbindung prüfen.'
            message, partial = 'Auto-Import angehalten. ' + pending._safe(reason, 300), True
        if partial:
            record_history(self.store, dict(kind='import', library=self.library, status='error',
                title='Automatik · Cross-Seed-Import', summary=message, details=dict(scope='library')), self.config)
        return report + ' ' + message, partial

    def run(self, snapshot):
        if (snapshot.get('complete') is not True or snapshot.get('requires_rescan')
                or snapshot.get('partial') or snapshot.get('cancelled')):
            return 'Scan unvollständig. Folgeaktionen ausgelassen.', True
        reports = []
        partial = False
        for flag, hint, label, action in (
                ('auto_repair', 'repair_hint', 'Hardlink-Reparatur', self._repair),
                ('auto_search', 'search_hint', 'Cross-Seed-Suche', self._search)):
            if not self.row.get(flag) or self.scans.cancel.is_set():
                continue
            reason = self.actions.hints()[hint]
            if not self._allowed(flag):
                reason = 'Zeitplan oder Auswahl geändert.'
            if reason:
                reports.append(f'{label} ausgelassen. {reason}')
                partial = True
                continue
            try:
                message, warning = action(snapshot)
                reports.append(message)
                partial |= warning
                if flag == 'auto_repair' and self.row.get('auto_search'):
                    snapshot = self.store.snapshot(self.library)
            except Exception as error:
                if not self.scans.cancel.is_set():
                    logger.error('Scheduled %s failed (%s)', flag, type(error).__name__)
                    reports.append(f'{label} fehlgeschlagen. Bitte die History prüfen.')
                    if flag == 'auto_search':
                        record_history(self.store, dict(kind='qui', library=self.library, status='error',
                            title='Automatik · Cross-Seed-Suche',
                            summary='Suche unterbrochen. Bitte Dateien, Qui-Verbindung und Indexer prüfen.',
                            details=dict(stage='scan', scope='library')), self.config)
                partial = True
                break
        if self.scans.cancel.is_set():
            reports.append('Automatik abgebrochen.')
        return ' · '.join(reports), partial
