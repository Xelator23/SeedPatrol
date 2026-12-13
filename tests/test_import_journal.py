from copy import deepcopy
import errno
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from linkcheck import import_journal as journals
from linkcheck import torrent_import_fs as fs
from linkcheck.clients import ClientError
from linkcheck.repair_fs import _signature
from linkcheck.torrent_meta import parse_torrent
from tests import test_torrent_import_fs as fixtures


class ImportJournalTests(unittest.TestCase):
    setUp = fixtures.TorrentImportFilesystemTests.setUp
    execute = fixtures.TorrentImportFilesystemTests.execute
    journal_paths = fixtures.TorrentImportFilesystemTests.journals
    assert_links = fixtures.TorrentImportFilesystemTests.assert_links
    assert_sources_preserved = fixtures.TorrentImportFilesystemTests.assert_sources_preserved

    def receipt(self):
        value = journals.new_import_journal(self.config, self.plan)
        value.update(state='uncertain', phase='import_recheck', reason='qBittorrent: Prüfzyklus nicht bestätigt.',
                     global_blocked=False)
        value['files'] = [dict(source=row['source'], target=row['target'],
            identity=[Path(row['source']).stat().st_dev, Path(row['source']).stat().st_ino],
            sha256=row['sha256'], length=row['length'], existed=False) for row in self.plan['files']]
        return value

    def write_receipt(self, value):
        directory = self.config_dir / 'imports'
        directory.mkdir(exist_ok=True)
        path = directory / (value['id'] + '.json')
        path.write_text(json.dumps(value), encoding='utf-8')
        return path

    def independent_plan(self):
        plan = deepcopy(self.plan)
        plan.update(movie_id=2, save_path=str(self.torrents / 'independent'))
        contents = []
        for index, row in enumerate(plan['files']):
            source = self.movie_root / 'Second Film' / Path(row['source']).name
            source.parent.mkdir(exist_ok=True)
            data = Path(row['source']).read_bytes() + b'new'
            source.write_bytes(data)
            row.update(source=str(source), target=str(Path(plan['save_path']) / row['relative_path']),
                       length=len(data), source_signature=_signature(source.stat()), sha256=hashlib.sha256(data).hexdigest())
            contents.append(data)
        combined = b''.join(contents)
        info = {b'name': b'Original.Release', b'piece length': 16,
                b'pieces': b''.join(hashlib.sha1(combined[i:i+16]).digest() for i in range(0, len(combined), 16)),
                b'files': [{b'length': row['length'], b'path': [part.encode() for part in row['relative_path'].split('/')[1:]]}
                           for row in plan['files']]}
        plan['torrent_bytes'] = fixtures.bencode({b'announce': b'https://tracker.example/private/passkey', b'info': info})
        plan['infohash'] = parse_torrent(plan['torrent_bytes'])['infohash']
        return plan

    def test_scoped_receipt_roundtrip_contains_no_connection_credentials(self):
        self.config.qbit_url = 'http://private-host.example'
        self.config.qbit_password = 'private-password'
        receipt = self.receipt()
        path = self.write_receipt(receipt)
        with patch.object(fs, '_hash', side_effect=AssertionError('Journal reads must not hash media')):
            pending = journals.read_pending_imports(self.config)
        self.assertEqual(pending, [receipt])
        self.assertNotIn('private-host', path.read_text())
        self.assertNotIn('private-password', path.read_text())
        self.config.qbit_password = 'changed-password'
        self.assertEqual(journals.journal_identity(self.config)['connection_id'], receipt['connection_id'])
        self.config.qbit_url = 'http://different.example'
        self.assertNotEqual(journals.journal_identity(self.config)['connection_id'], receipt['connection_id'])
        self.assertEqual(journals.read_pending_imports(self.config), [receipt])

    def test_legacy_malformed_unsafe_and_root_changed_receipts_block_globally(self):
        baseline = self.receipt()
        for change in ('legacy', 'malformed', 'root', 'traversal', 'identity', 'global', 'active'):
            with self.subTest(change=change):
                value = deepcopy(baseline)
                if change == 'legacy': value['version'] = 1
                if change == 'root': value['roots_id'] = 'f' * 64
                if change == 'traversal': value['files'][0]['target'] = str(self.save / '..' / 'escape.mkv')
                if change == 'identity': value['files'][0]['identity'] = [False, 1]
                if change == 'global': value['global_blocked'] = True
                if change == 'active': value['state'] = 'add_pending'
                path = self.write_receipt(value)
                if change == 'malformed': path.write_text('{')
                with self.assertRaises(journals.JournalError) as caught:
                    journals.read_pending_imports(self.config)
                self.assertTrue(caught.exception.blocked)
                self.assertFalse(caught.exception.safe_to_continue)
                path.unlink()

    def test_oversize_or_incomplete_write_and_unreadable_directory_block(self):
        self.write_receipt(self.receipt())
        with patch.object(journals, 'MAX_JOURNAL_BYTES', 32), self.assertRaises(journals.JournalError):
            journals.read_pending_imports(self.config)
        temporary = self.config_dir / 'imports' / 'unfinished.tmp'
        temporary.write_bytes(b'')
        with self.assertRaises(journals.JournalError):
            journals.read_pending_imports(self.config)
        temporary.unlink()
        with patch.object(journals.os, 'listdir', side_effect=PermissionError('private-password')), \
                self.assertRaises(journals.JournalError) as caught:
            journals.read_pending_imports(self.config)
        self.assertNotIn('private-password', str(caught.exception))

    def test_changed_descriptor_identity_is_rejected(self):
        self.write_receipt(self.receipt())
        actual = journals.os.fstat
        def replaced(fd):
            value = actual(fd)
            return SimpleNamespace(st_dev=value.st_dev, st_ino=value.st_ino+1, st_size=value.st_size)
        with patch.object(journals.os, 'fstat', side_effect=replaced), self.assertRaises(journals.JournalError):
            journals.read_pending_imports(self.config)

    def test_duplicate_json_field_does_not_override_global_failure(self):
        path = self.write_receipt(self.receipt())
        value = path.read_text(encoding='utf-8')
        value = value.replace('"global_blocked": false', '"global_blocked": true, "global_blocked": false')
        path.write_text(value, encoding='utf-8')
        with self.assertRaises(journals.JournalError):
            journals.read_pending_imports(self.config)

    def test_journal_symlink_is_never_followed(self):
        receipt = self.receipt()
        path = self.write_receipt(receipt)
        outside = self.root / 'not-a-journal.txt'
        outside.write_text(json.dumps(receipt), encoding='utf-8')
        path.unlink()
        try:
            os.symlink(outside, path)
        except OSError:
            if os.name == 'nt':
                self.skipTest('Windows process lacks symlink privilege')
            raise
        with self.assertRaises(journals.JournalError):
            journals.read_pending_imports(self.config)
        self.assertEqual(json.loads(outside.read_text(encoding='utf-8')), receipt)

    def test_movie_hash_paths_and_inode_alias_conflict_but_unrelated_plan_does_not(self):
        pending = [self.receipt()]
        other = self.independent_plan()
        self.assertEqual(journals.plan_conflicts(other, pending), [])
        for changed in (dict(other, movie_id=1), dict(other, infohash=self.plan['infohash'])):
            self.assertEqual(journals.plan_conflicts(changed, pending), pending)
        collision = deepcopy(other)
        collision['files'][0]['target'] = self.plan['files'][0]['target']
        self.assertEqual(journals.plan_conflicts(collision, pending), pending)
        alias = Path(other['files'][0]['source'])
        alias.unlink()
        os.link(self.plan['files'][0]['source'], alias)
        other['files'][0]['source_signature'] = _signature(alias.stat())
        self.assertEqual(journals.plan_conflicts(other, pending), pending)

    def test_real_uncertain_import_preserves_links_and_unrelated_movie_still_imports(self):
        self.qbit.bad_add = True
        with self.assertRaises(fs.ImportError) as caught:
            self.execute()
        error = caught.exception
        self.assertTrue(error.uncertain and error.movie_blocked and error.safe_to_continue)
        self.assertFalse(error.blocked)
        self.assert_links()
        self.assert_sources_preserved()
        pending = journals.read_pending_imports(self.config)
        self.assertEqual((pending[0]['version'], pending[0]['state'], pending[0]['phase']), (2, 'uncertain', 'import_add'))
        saved = self.journal_paths()[0].read_bytes()
        other = self.independent_plan()
        client = fixtures.FakeQbit(other)
        with patch.object(fs, 'QbitClient', return_value=client):
            result = fs.execute_import(self.config, other, self.progress.append, self.cancel)
        self.assertTrue(result['verified'] and result['started'])
        self.assertEqual(client.calls.count('add'), 1)
        self.assertEqual(client.calls.count('start'), 1)
        self.assertEqual(self.journal_paths()[0].read_bytes(), saved)
        self.assert_links()
        self.assert_sources_preserved()

    def test_same_movie_is_blocked_before_login_or_repeated_add(self):
        self.qbit.bad_add = True
        with self.assertRaises(fs.ImportError): self.execute()
        previous = list(self.qbit.calls)
        with self.assertRaises(fs.ImportError) as caught: self.execute()
        self.assertTrue(caught.exception.movie_blocked and caught.exception.safe_to_continue)
        self.assertFalse(caught.exception.blocked)
        self.assertEqual(self.qbit.calls, previous + ['close'])
        self.assertEqual(self.qbit.calls.count('add'), 1)

    def test_local_target_conflict_has_no_writes_and_allows_next_film(self):
        verify = fs.verify_import_plan
        target = Path(self.plan['files'][0]['target'])
        def occupied(*args):
            verify(*args)
            target.parent.mkdir(parents=True)
            target.write_bytes(b'foreign data must stay')
        with patch.object(fs, 'verify_import_plan', side_effect=occupied), self.assertRaises(fs.ImportError) as caught:
            self.execute()
        self.assertTrue(caught.exception.safe_to_continue)
        self.assertFalse(caught.exception.blocked or caught.exception.uncertain)
        self.assertEqual(target.read_bytes(), b'foreign data must stay')
        self.assertEqual(self.journal_paths(), [])
        self.assertNotIn('add', self.qbit.calls)
        other = self.independent_plan()
        client = fixtures.FakeQbit(other)
        with patch.object(fs, 'QbitClient', return_value=client):
            self.assertTrue(fs.execute_import(self.config, other, self.progress.append, self.cancel)['verified'])
        self.assertEqual(target.read_bytes(), b'foreign data must stay')

    def test_explicit_local_failure_after_links_requires_complete_rollback_before_continue(self):
        def local_failure(event):
            if event['phase'] == 'import_link' and event['current'] == 1:
                raise fs.ImportError('Ein Torrent-Ziel wurde zwischenzeitlich belegt.')
        with self.assertRaises(fs.ImportError) as caught:
            self.execute(local_failure)
        self.assertTrue(caught.exception.safe_to_continue)
        self.assertFalse(caught.exception.blocked or caught.exception.uncertain)
        self.assertFalse(self.save.exists())
        self.assertEqual(self.journal_paths(), [])
        self.assertNotIn('add', self.qbit.calls)
        self.assert_sources_preserved()

    def test_infrastructure_error_remains_global_and_reason_is_sanitized(self):
        def full():
            raise OSError(errno.ENOSPC, 'password=private-value', '/private/location')
        self.qbit.on_add = full
        with self.assertRaises(fs.ImportError) as caught: self.execute()
        self.assertTrue(caught.exception.blocked and caught.exception.uncertain)
        self.assertFalse(caught.exception.safe_to_continue)
        self.assertNotIn('private', str(caught.exception))
        receipt = json.loads(self.journal_paths()[0].read_text(encoding='utf-8'))
        self.assertTrue(receipt['global_blocked'])
        self.assertIn('ENOSPC', receipt['reason'])
        with self.assertRaises(journals.JournalError): journals.read_pending_imports(self.config)

    def test_recheck_reason_is_retained_and_unknown_client_text_is_not(self):
        self.qbit.recheck_states = []
        with patch.object(fs, '_RECHECK_TIMEOUT', .01), self.assertRaises(fs.ImportError) as caught:
            self.execute()
        self.assertIn('keinen sichtbaren Prüfzustand', str(caught.exception))
        receipt = json.loads(self.journal_paths()[0].read_text(encoding='utf-8'))
        self.assertEqual(receipt['phase'], 'import_recheck')
        self.assertIn('keinen sichtbaren Prüfzustand', receipt['reason'])
        self.assertIn('Wiederaufnahme', receipt['reason'])
        self.assertNotIn('arbitrary-secret', journals.safe_reason(self.config, ClientError('arbitrary-secret')))
        self.config.qui_api_key = 'private-key'
        text = journals.safe_reason(self.config, ClientError('Qui: private-key https://host.example/path?apikey=123'))
        self.assertNotIn('private-key', text)
        self.assertNotIn('host.example', text)

    def test_failed_journal_save_never_grants_scoped_continue(self):
        original_save = fs._save
        def failed(directory, value):
            if value['state'] == 'uncertain':
                raise OSError(errno.ENOSPC, 'full')
            return original_save(directory, value)
        self.qbit.bad_add = True
        with patch.object(fs, '_save', side_effect=failed), self.assertRaises(fs.ImportError) as caught:
            self.execute()
        self.assertTrue(caught.exception.blocked)
        self.assertFalse(caught.exception.safe_to_continue)
        self.assert_links()
        self.assertEqual(len(self.journal_paths()), 1)
        self.assertTrue(json.loads(self.journal_paths()[0].read_text(encoding='utf-8'))['global_blocked'])
        with self.assertRaises(journals.JournalError):
            journals.read_pending_imports(self.config)


if __name__ == '__main__':
    unittest.main()
