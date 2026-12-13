import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from linkcheck.config import Config
from linkcheck.settings import apply_settings, proof_changed, public_settings, settings_values


class TorrentBackendSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = Config('http://radarr.example', 'http://radarr.example', 'radarr-secret',
                             'http://qbit.example', 'qbit-user', 'qbit-secret', str(self.root),
                             str(self.root / 'movies'), str(self.root / 'torrents'), str(self.root))
        Path(self.config.movie_root).mkdir()
        Path(self.config.torrent_root).mkdir()

    def test_environment_defaults_to_qbit_and_accepts_explicit_qui_without_qbit_url(self):
        with patch.dict(os.environ, {'CONFIG_DIR': str(self.root)}, clear=True):
            self.assertEqual(Config.from_env().torrent_backend, 'qbit')
        env = dict(CONFIG_DIR=str(self.root), TORRENT_BACKEND='qui', QBIT_URL='',
                   QUI_URL='https://qui.example/base/', QUI_API_KEY='qui-secret', QUI_INSTANCE_ID='7')
        with patch.dict(os.environ, env, clear=True):
            config = Config.from_env()
        self.assertEqual(config.torrent_backend, 'qui')
        self.assertEqual(config.qbit_url, '')
        self.assertEqual(config.qui_url, 'https://qui.example/base')
        self.assertEqual(config.qui_instance_id, 7)

    def test_invalid_environment_backend_and_active_blank_qbit_url_are_rejected(self):
        for values in ({'TORRENT_BACKEND': ''}, {'TORRENT_BACKEND': 'other'},
                       {'TORRENT_BACKEND': 'qbit', 'QBIT_URL': ''}):
            with self.subTest(values=values), patch.dict(os.environ, dict(values, CONFIG_DIR=str(self.root)), clear=True):
                with self.assertRaises(ValueError):
                    Config.from_env()

    def test_public_readiness_requires_only_the_selected_torrent_connection(self):
        public = self.config.public()
        self.assertTrue(public['configured'])
        self.assertEqual(public['torrent_backend'], 'qbit')
        self.assertTrue(public['manual_import_supported'])
        config = replace(self.config, torrent_backend='qui', qbit_url='')
        public = config.public()
        self.assertEqual(public['missing'], ['QUI_URL', 'QUI_API_KEY', 'QUI_INSTANCE_ID'])
        self.assertFalse(public['configured'])
        self.assertTrue(public['manual_import_supported'])
        config = replace(config, qui_url='http://qui.example', qui_api_key='qui-secret', qui_instance_id=3)
        self.assertTrue(config.public()['configured'])
        for secret in ('radarr-secret', 'qbit-secret', 'qui-secret'):
            self.assertNotIn(secret, json.dumps(config.public()))

    def test_partial_settings_and_roundtrip_keep_backend_and_secrets(self):
        config = apply_settings(self.config, {'torrent_backend': 'qui', 'qbit_url': '',
            'qui_url': 'https://qui.example/', 'qui_api_key': 'qui-secret', 'qui_instance_id': 3})
        self.assertEqual(config.qbit_url, '')
        self.assertEqual(config.qui_url, 'https://qui.example')
        config = apply_settings(config, {'qui_api_key': '', 'qbit_username': 'unused'})
        self.assertEqual(config.torrent_backend, 'qui')
        self.assertEqual(config.qui_api_key, 'qui-secret')
        restored = apply_settings(self.config, settings_values(config), stored=True)
        for key, value in settings_values(config).items():
            actual = getattr(restored, key)
            self.assertEqual(Path(actual) if key.endswith('_root') else actual,
                             Path(value) if key.endswith('_root') else value)
        public = public_settings(restored)
        self.assertEqual(public['settings']['torrent_backend'], 'qui')
        self.assertTrue(public['secrets']['qui_api_key_configured'])
        self.assertNotIn('qui-secret', json.dumps(public))
        self.assertEqual(apply_settings(restored, {'clear_qui_api_key': True}).qui_api_key, '')

    def test_blank_qbit_url_requires_qui_even_when_mode_changes_in_same_request(self):
        with self.assertRaises(ValueError):
            apply_settings(self.config, {'qbit_url': ''})
        qui = apply_settings(self.config, {'qbit_url': '  ', 'torrent_backend': 'qui'})
        self.assertEqual(qui.qbit_url, '')
        with self.assertRaises(ValueError):
            apply_settings(qui, {'torrent_backend': 'qbit'})
        qbit = apply_settings(qui, {'torrent_backend': 'qbit', 'qbit_url': 'http://qbit-new.example/'})
        self.assertEqual(qbit.qbit_url, 'http://qbit-new.example')

    def test_settings_validate_enum_and_nonempty_inactive_urls(self):
        for value in (None, True, 1, [], {}, '', 'other', 'QBIT', ' qbit '):
            with self.subTest(value=value), self.assertRaises(ValueError):
                apply_settings(self.config, {'torrent_backend': value})
        for url in ('file:///tmp/qbit', 'http://user:secret@qbit.example', 'http://qbit.example/?key=x'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                apply_settings(self.config, {'torrent_backend': 'qui', 'qbit_url': url})

    def test_active_backend_credentials_invalidate_proof_and_inactive_ones_do_not(self):
        backend_changes = {
            'qbit': ({'qbit_url': 'http://other.example'}, {'qbit_username': 'other'}, {'qbit_password': 'other'}),
            'qui': ({'qui_url': 'http://other.example'}, {'qui_api_key': 'other'}, {'qui_instance_id': 7}),
        }
        for mode in ('qbit', 'qui'):
            config = replace(self.config, torrent_backend=mode, qui_url='http://qui.example',
                             qui_api_key='qui-secret', qui_instance_id=3)
            for group, updates in backend_changes.items():
                for values in updates:
                    with self.subTest(mode=mode, values=values):
                        self.assertEqual(proof_changed(config, apply_settings(config, values)), group == mode)
            self.assertFalse(proof_changed(config, apply_settings(config, {'repair_enabled': True})))

    def test_switching_backend_and_shared_connection_changes_always_invalidate(self):
        for mode in ('qbit', 'qui'):
            config = replace(self.config, torrent_backend=mode)
            updates = ({'torrent_backend': 'qui' if mode == 'qbit' else 'qbit'},
                       {'radarr_url': 'http://other.example'}, {'radarr_public_url': 'http://public.example'},
                       {'radarr_api_key': 'new-key'}, {'movie_root': str(self.root / 'new-movies')},
                       {'torrent_root': str(self.root / 'new-torrents')}, {'data_root': str(self.root.parent)})
            for values in updates:
                with self.subTest(mode=mode, values=values):
                    self.assertTrue(proof_changed(config, apply_settings(config, values)))


if __name__ == '__main__':
    unittest.main()
