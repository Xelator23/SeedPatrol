"""Read-only Qui tracker metadata, kept separate from manually managed qBit groups."""

import base64
import hashlib
from urllib.parse import quote

from .clients import ClientError


def sync_qui_trackers(client, store):
    groups = client.tracker_customizations()
    # Icons are cosmetic. Keep the last validated cache if that optional request
    # fails; a missing icon must not prevent a complete filesystem scan.
    try:
        icons = client.tracker_icons()
    except ClientError:
        icons = None
    store.set_qui_tracker_catalog(groups, icons)


class QuiTrackerStore:
    """Store mixin. All callers hold the Store's reentrant lock when reading DB."""

    def configure_torrent_backend(self, config):
        with self.lock:
            self._qui_scope = None
            if getattr(config, 'torrent_backend', 'qbit') == 'qui':
                identity = f'{config.qui_url.rstrip("/")}\n{config.qui_instance_id}'
                self._qui_scope = hashlib.sha256(identity.encode()).hexdigest()

    def _prefs_key(self):
        scope = getattr(self, '_qui_scope', None)
        return f'qui_preferences:{scope}' if scope else 'preferences'

    def _qui_catalog_key(self):
        return f'qui_tracker_catalog:{self._qui_scope}'

    def _qui_catalog(self):
        return self._get(self._qui_catalog_key(), {
            'groups': [], 'discovered': [], 'icons': {}, 'ignored_hosts': [],
        })

    def _qui_groups(self, catalog=None):
        catalog = self._qui_catalog() if catalog is None else catalog
        ignored = set(catalog['ignored_hosts'])
        groups, assigned = [], set()
        for item in catalog['groups']:
            hosts = item['hosts']
            assigned.update(hosts)
            groups.append(dict(id=f"qui:{item['id']}", name=item['name'], hosts=hosts))
        for host in sorted(set(catalog['discovered']) - assigned):
            groups.append(dict(id=host, name=host, hosts=[host]))
        for group in groups:
            group['ignored'] = bool(ignored.intersection(group['hosts']))
            group['managed_by'] = 'qui'
            encoded = catalog['icons'].get(group['hosts'][0])
            if encoded:
                digest = hashlib.sha256(encoded.encode()).hexdigest()[:16]
                group['icon_url'] = (f"/api/tracker-icons/{quote(group['id'], safe='')}"
                                     f'?v={self._qui_scope[:16]}-{digest}')
        return sorted(groups, key=lambda group: (group['name'].casefold(), group['id']))

    def _default_qui_selection(self):
        prefs = self._get(self._prefs_key(), {'selected_trackers': None, 'missing_mode': 'any'})
        groups = [item for item in self._qui_groups() if not item['ignored']]
        if prefs['selected_trackers'] is None and groups:
            preferred = next((item for item in groups if any('rocket' in host for host in item['hosts'])), groups[0])
            prefs['selected_trackers'] = [preferred['id']]
            self._put(self._prefs_key(), prefs)

    def set_qui_tracker_catalog(self, groups, icons=None):
        """Called only with the client's validated hostname groups and PNG cache."""
        with self.lock, self.db:
            if not getattr(self, '_qui_scope', None):
                raise ValueError('Qui ist nicht als Verbindung ausgewählt.')
            catalog = self._qui_catalog()
            previous = self._qui_groups(catalog)
            prefs = self._get(self._prefs_key(), {'selected_trackers': None, 'missing_mode': 'any'})
            selected = prefs['selected_trackers']
            selected_hosts = {host for group in previous if selected and group['id'] in selected
                              for host in group['hosts']}
            # Retain known domains when an inactive tracker disappears from Qui.
            # Ignored host identities persist even across Qui merges/splits.
            catalog['discovered'] = sorted(set(catalog['discovered']) |
                                           {host for group in previous for host in group['hosts']})
            catalog['groups'] = groups
            if icons is not None:
                catalog['icons'] = icons
            self._put(self._qui_catalog_key(), catalog)
            if selected is not None:
                prefs['selected_trackers'] = [group['id'] for group in self._qui_groups(catalog)
                                             if not group['ignored'] and selected_hosts.intersection(group['hosts'])]
                self._put(self._prefs_key(), prefs)
            self._default_qui_selection()

    def _register_qui_trackers(self, domains):
        catalog = self._qui_catalog()
        catalog['discovered'] = sorted(set(catalog['discovered']) | set(domains))
        self._put(self._qui_catalog_key(), catalog)
        self._default_qui_selection()

    def _update_qui_tracker(self, tracker_id, ignored=None, name=None):
        if name is not None:
            raise ValueError('Namen und Gruppen werden in Qui verwaltet.')
        group = next((item for item in self._qui_groups() if item['id'] == tracker_id), None)
        if group is None:
            raise KeyError(tracker_id)
        if ignored is not None:
            catalog = self._qui_catalog()
            hosts = set(catalog['ignored_hosts'])
            hosts.update(group['hosts']) if ignored else hosts.difference_update(group['hosts'])
            catalog['ignored_hosts'] = sorted(hosts)
            self._put(self._qui_catalog_key(), catalog)
            prefs = self.preferences()
            if ignored and prefs['selected_trackers'] is not None:
                prefs['selected_trackers'] = [item for item in prefs['selected_trackers'] if item != tracker_id]
                self._put(self._prefs_key(), prefs)

    def tracker_icon(self, tracker_id):
        with self.lock:
            if not getattr(self, '_qui_scope', None):
                return None
            catalog = self._qui_catalog()
            group = next((item for item in self._qui_groups(catalog) if item['id'] == tracker_id), None)
            value = catalog['icons'].get(group['hosts'][0]) if group else None
            if not isinstance(value, str) or not value.startswith('data:image/png;base64,'):
                return None
            try:
                decoded = base64.b64decode(value.split(',', 1)[1], validate=True)
            except ValueError:
                return None
            return decoded if decoded.startswith(b'\x89PNG\r\n\x1a\n') else None
