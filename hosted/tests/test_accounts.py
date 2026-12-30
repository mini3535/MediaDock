"""Terminal retries and resumable first-administrator generation."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pocketbase import accounts


class AccountTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.initial = directory / 'mediadock-initial-admin.json'
        self.setup = directory / 'setup'
        self.enterContext(patch.object(accounts, 'INITIAL', self.initial))
        self.enterContext(patch.object(accounts, 'SETUP', self.setup))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))

    def database(self, count):
        with sqlite3.connect(self.initial.parent / 'data.db') as connection:
            connection.execute('CREATE TABLE _superusers (id TEXT)')
            for index in range(count):
                connection.execute('INSERT INTO _superusers VALUES (?)', (str(index),))

    def test_short_blank_multibyte_and_mismatch_passwords_retry_in_place(self):
        good = 'valid-password-123'
        with patch.object(accounts.getpass, 'getpass', side_effect=[
            'short', ' ' * 12, '密' * 22, good, 'different-password', good, good,
        ]) as prompt:
            self.assertEqual(accounts.password(), good)
        self.assertEqual(prompt.call_count, 7)
        self.assertIn('至少 12 个字符', self.output.getvalue())
        self.assertIn('前面的信息已保留', self.output.getvalue())

    def test_valid_unicode_password_within_byte_limit(self):
        with patch.object(accounts.getpass, 'getpass', side_effect=['密' * 12] * 2):
            self.assertEqual(accounts.password(), '密' * 12)

    def test_member_name_retained_while_password_is_retried(self):
        with patch('builtins.input', side_effect=['kept-name']) as name, \
             patch.object(accounts.getpass, 'getpass', side_effect=['short', 'long-password-123', 'long-password-123']), \
             patch.object(accounts, 'request', return_value={}):
            accounts.create_member('private-token')
        name.assert_called_once()

    def test_bootstrap_generates_and_persists_before_creation(self):
        self.setup.write_text('_/#/pbinstall/test-token')
        def request(path, data=None, token=None):
            if path.endswith('/records'):
                self.assertEqual(json.loads(self.initial.read_text())['password'], data['password'])
                self.assertTrue(data['mediadockSetupRequired'])
            return {}
        with patch.object(accounts, 'request', side_effect=request):
            result = accounts.bootstrap()
        self.assertEqual(result['status'], 'created')
        self.assertRegex(result['email'], r'^admin-[a-f0-9]{12}@mediadock\.invalid$')
        self.assertGreaterEqual(len(result['password']), 24)
        self.assertEqual(self.initial.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.setup.exists())
        self.assertNotIn(result['password'], self.output.getvalue())

    def test_rerun_preserves_pending_account(self):
        credentials = {'email': 'admin@mediadock.invalid', 'password': 'generated-long-secret'}
        self.initial.write_text(json.dumps(credentials))
        with patch.object(accounts, 'authenticate', return_value={'record': {'mediadockSetupRequired': True}}), \
             patch.object(accounts, 'request') as request:
            self.assertEqual(accounts.bootstrap(), {'status': 'pending', **credentials})
        request.assert_not_called()

    def test_failed_create_can_resume_with_same_credentials(self):
        self.setup.write_text('_/#/pbinstall/test-token')
        with patch.object(accounts, 'request', side_effect=[{}, accounts.AccountError('network unavailable')]):
            with self.assertRaises(accounts.AccountError):
                accounts.bootstrap()
        before = self.initial.read_text()
        with patch.object(accounts, 'authenticate', return_value=None), patch.object(accounts, 'request', return_value={}):
            self.assertEqual(accounts.bootstrap()['status'], 'created')
        self.assertEqual(self.initial.read_text(), before)

    def test_existing_administrator_is_never_replaced(self):
        self.database(1)
        with patch.object(accounts, 'request') as request:
            self.assertEqual(accounts.bootstrap(), {'status': 'existing'})
        request.assert_not_called()
        self.assertFalse(self.initial.exists())

    def test_expired_setup_without_administrator_requires_restart(self):
        self.database(0)
        self.setup.write_text('_/#/pbinstall/expired')
        with patch.object(accounts, 'request', side_effect=accounts.AccountError('expired', 401)):
            with self.assertRaisesRegex(accounts.AccountError, 'restart'):
                accounts.bootstrap()

    def test_network_failure_keeps_recovery_credentials(self):
        self.initial.write_text(json.dumps({'email': 'admin@mediadock.invalid', 'password': 'saved-password'}))
        with patch.object(accounts, 'authenticate', side_effect=accounts.AccountError('network unavailable')):
            with self.assertRaises(accounts.AccountError):
                accounts.bootstrap()
        self.assertTrue(self.initial.exists())

    def test_after_profile_change_stale_recovery_file_is_removed(self):
        self.database(1)
        self.initial.write_text(json.dumps({'email': 'admin@mediadock.invalid', 'password': 'obsolete-password'}))
        with patch.object(accounts, 'authenticate', return_value=None):
            self.assertEqual(accounts.bootstrap(), {'status': 'existing'})
        self.assertFalse(self.initial.exists())
