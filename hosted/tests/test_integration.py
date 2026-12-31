"""Integration checks against a disposable PocketBase. Set POCKETBASE_BIN to enable."""
from __future__ import annotations

import os
import json
import secrets
import shutil
import socket
import subprocess
import sys
import time
from threading import Thread
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import quote

import httpx
import uvicorn

from mediadock.app import create_app
from pocketbase import accounts

HOSTED = Path(__file__).resolve().parents[1]
ORIGIN = 'https://mediadock.test'
COOKIE = '__Host-md_session'
FILE = bytes.fromhex('000000146674797069736f6d0000000069736f6d')
FIXTURE = """
import json
from pathlib import Path
import sys
if sys.argv[3] == 'True':
    Path('result.json').write_text(json.dumps({'title': '海边的傍晚', 'author': '小林', 'choices': [
        {'format': 'mp4', 'height': 720, 'size': 10240000, 'estimated': True, 'merge': False},
        {'format': 'mp4', 'height': 480, 'size': 5012000, 'estimated': False, 'merge': False},
    ]}), encoding='utf-8')
    raise SystemExit(0)
if sys.argv[1].split('/')[-1] == 'slow':
    import time
    Path('progress.json').write_text(json.dumps({'received': 1024000, 'total': 5012000, 'eta': 12}))
    time.sleep(30)
if sys.argv[1].split('/')[-1] == 'unavailable':
    Path('result.json').write_text(json.dumps({'error': 'network'}))
    raise SystemExit(1)
Path('media.mp4').write_bytes(bytes.fromhex(sys.argv[2]))
Path('result.json').write_text(json.dumps({'title': '测试文件'}), encoding='utf-8')
"""


def fixture(url, quality, output='auto', preview=False, exact=False):
    return [sys.executable, '-c', FIXTURE, url, FILE.hex(), str(preview)]


@unittest.skipUnless(os.getenv('POCKETBASE_BIN'), 'set POCKETBASE_BIN to run integration checks')
class PocketBaseIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        cls.directory = Path(stack.enter_context(TemporaryDirectory()))
        pb = str(Path(os.environ['POCKETBASE_BIN']).expanduser().resolve())
        flags = [f'--dir={cls.directory / "pb_data"}', f'--hooksDir={HOSTED / "pocketbase/hooks"}',
                 f'--migrationsDir={HOSTED / "pocketbase/migrations"}']
        # CLI passwords must not begin with '-' and be parsed as an option.
        email, root_password = 'test@example.invalid', 'A_' + secrets.token_urlsafe(24)
        legacy = cls.directory / 'legacy-migrations'
        legacy.mkdir()
        shutil.copyfile(HOSTED / 'pocketbase/migrations/1760000000_create_members.js', legacy / '1760000000_create_members.js')
        # Create real member records before the new fields exist, using a test-only migration.
        cls.legacy_password = secrets.token_urlsafe(24)
        (legacy / '1760000001_seed_test_members.js').write_text("""
migrate((app) => {
  const members = app.findCollectionByNameOrId('members');
  for (const enabled of [true, false]) {
    const record = new Record(members);
    record.set('username', enabled ? 'legacy.active' : 'legacy.disabled');
    record.set('enabled', enabled);
    record.setPassword(PASSWORD);
    app.save(record);
  }
});
""".replace('PASSWORD', json.dumps(cls.legacy_password)))
        old_flags = [item for item in flags if not item.startswith('--migrationsDir=')] + [f'--migrationsDir={legacy}']
        subprocess.run([pb, 'migrate', 'up', *old_flags], check=True, capture_output=True, timeout=15)
        subprocess.run([pb, 'superuser', 'create', email, root_password, *old_flags],
                       check=True, capture_output=True, timeout=15)
        cls.legacy_admin = email, root_password
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        cls.address = f'http://127.0.0.1:{port}'
        logfile = stack.enter_context((cls.directory / 'pocketbase.log').open('w+'))
        pb_process = subprocess.Popen([pb, 'serve', f'--http=127.0.0.1:{port}', '--hooksWatch=false', *flags],
                                      stdout=logfile, stderr=subprocess.STDOUT)

        def stop():
            if pb_process.poll() is None:
                pb_process.terminate()
                try:
                    pb_process.wait(5)
                except subprocess.TimeoutExpired:
                    pb_process.kill()
                    pb_process.wait()

        stack.callback(stop)
        cls.pb = stack.enter_context(httpx.Client(base_url=cls.address, timeout=3, trust_env=False))
        for _ in range(100):
            try:
                if cls.pb.get('/api/health').is_success:
                    break
            except httpx.ConnectError:
                pass
            if pb_process.poll() is not None:
                break
            time.sleep(.05)
        else:
            raise RuntimeError('PocketBase did not start')
        if pb_process.poll() is not None:
            logfile.seek(0)
            raise RuntimeError(logfile.read())
        result = cls.pb.post('/api/collections/_superusers/auth-with-password',
                             json={'identity': email, 'password': root_password})
        result.raise_for_status()
        cls.admin = {'Authorization': result.json()['token']}
        app = create_app(address=cls.address, origin=ORIGIN, data=cls.directory / 'app', command=fixture)
        key, cert = (str(cls.directory / name) for name in ('key.pem', 'cert.pem'))
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=mediadock.test', '-keyout', key, '-out', cert],
                       check=True, capture_output=True, timeout=15)
        listener = stack.enter_context(socket.socket())
        listener.bind(('127.0.0.1', 0))
        address = f'https://127.0.0.1:{listener.getsockname()[1]}'
        config = uvicorn.Config(app, lifespan='on', log_level='error', ssl_certfile=cert, ssl_keyfile=key)
        server = uvicorn.Server(config)
        thread = Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
        thread.start()

        def stop_app():
            server.should_exit = True
            thread.join(10)
            if thread.is_alive():
                raise RuntimeError('Uvicorn did not stop')

        stack.callback(stop_app)
        for _ in range(100):
            if server.started:
                break
            if not thread.is_alive():
                raise RuntimeError('Uvicorn failed to start')
            time.sleep(.05)
        else:
            raise RuntimeError('Uvicorn did not start')

        def browser():
            # The temporary certificate is self-signed and this address is local only.
            return stack.enter_context(httpx.Client(base_url=address, timeout=5, trust_env=False,
                                                    verify=False, headers={'Origin': ORIGIN, 'Host': 'mediadock.test'}))

        cls.a, cls.b, cls.other = browser(), browser(), browser()
        cls.url = '/api/collections/members/records'

    def create_member(self, name, password, enabled=True):
        response = self.pb.post(self.url, headers=self.admin, json={
            'username': name, 'password': password, 'passwordConfirm': password, 'enabled': enabled,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['id']

    def set_enabled(self, member, enabled):
        response = self.pb.patch(f'{self.url}/{member}', headers=self.admin, json={'enabled': enabled})
        self.assertEqual(response.status_code, 200, response.text)

    def test_local_admin_recovery_preserves_accounts_and_revokes_old_sessions(self):
        old, new, member_password = (secrets.token_urlsafe(24) for _ in range(3))
        email = 'forgotten-admin@example.invalid'
        created = self.pb.post('/api/collections/_superusers/records', headers=self.admin, json={
            'email': email, 'password': old, 'passwordConfirm': old, 'mediadockSetupRequired': False,
        })
        self.assertEqual(created.status_code, 200, created.text)
        record = {'id': created.json()['id'], 'email': email}
        self.create_member('recovery.member', member_password)
        self.assertEqual(self.login(self.a, email, old).status_code, 200)
        self.assertEqual(self.login(self.other, 'recovery.member', member_password).status_code, 200)
        old_token = self.pb.post('/api/collections/_superusers/auth-with-password',
                                 json={'identity': email, 'password': old}).json()['token']
        members_before = self.pb.get(self.url, headers=self.admin).json()
        initial = self.directory / 'pb_data/mediadock-initial-admin.json'
        initial.write_text(json.dumps({'email': email, 'password': old}))
        with patch.object(accounts, 'INITIAL', initial), \
             patch.object(accounts, 'BINARY', str(Path(os.environ['POCKETBASE_BIN']).resolve())), \
             patch.object(accounts, 'HOOKS', HOSTED / 'pocketbase/hooks'), \
             patch.object(accounts, 'MIGRATIONS', HOSTED / 'pocketbase/migrations'):
            accounts.reset_administrator(record, new)
            self.assertFalse(initial.exists())
            self.assertEqual(self.a.get('/api/me').status_code, 401)
            self.assertEqual(self.pb.post('/api/collections/_superusers/auth-refresh',
                                         headers={'Authorization': old_token}).status_code, 401)
            self.assertEqual(self.login(self.a, email, old).status_code, 401)
            self.assertEqual(self.login(self.a, email, new).status_code, 200)
            # Resetting to the same password still revokes the current login.
            accounts.reset_administrator(record, new)
            self.assertEqual(self.a.get('/api/me').status_code, 401)
            for invalid in ({**record, 'email': 'changed@example.invalid'}, {**record, 'id': 'missing-admin'}):
                with self.assertRaises(accounts.AccountError):
                    accounts.reset_administrator(invalid, old)
            with self.assertRaises(accounts.AccountError):
                accounts.reset_administrator(record, 'too-short')
        self.assertEqual(self.login(self.a, email, new).status_code, 200)
        self.assertEqual(self.a.get('/api/me').json()['name'], email)
        self.assertEqual(self.other.get('/api/me').status_code, 200)
        self.assertEqual(self.pb.get(self.url, headers=self.admin).json(), members_before)
        self.assertEqual(self.pb.get('/api/collections/_superusers/records/' + record['id'],
                                     headers=self.admin).json()['email'], email)
        self.assertEqual(self.pb.post('/api/mediadock/reset-admin', json={}).status_code, 404)

    @staticmethod
    def login(client, name, password):
        return client.post('/api/login', json={'username': name, 'password': password})

    def wait_status(self, client, job_id, status):
        for _ in range(100):
            response = client.get('/api/jobs')
            self.assertEqual(response.status_code, 200, response.text)
            job = next(job for job in response.json()['jobs'] if job['id'] == job_id)
            if job['status'] != 'running':
                self.assertEqual(job['status'], status, job)
                return job
            time.sleep(.04)
        self.fail('Timed out waiting for the job')

    def test_account_and_download_flow(self):
        first, second, new = (secrets.token_urlsafe(24) for _ in range(3))
        member = self.create_member('first.user', first)
        self.create_member('second-user', second)

        self.assertIn(self.pb.post(self.url, json={'username': 'self-signup', 'password': first,
                                                  'passwordConfirm': first, 'enabled': True}).status_code, (401, 403, 404))
        home = self.a.get('/')
        self.assertEqual(home.status_code, 200)
        self.assertIn('MediaDock', home.text)
        self.assertIn("script-src 'self'", home.headers['Content-Security-Policy'])
        for asset in ('app.js', 'app.css'):
            self.assertEqual(self.a.get(f'/assets/{asset}').status_code, 200)
        self.assertEqual(self.a.get('/api/me').status_code, 401)
        self.assertEqual(self.a.get('/api/jobs').status_code, 401)
        self.assertEqual(self.a.get('/', headers={'Host': 'wrong.test'}).status_code, 400)
        self.assertEqual(self.a.post('/api/login', headers={'Origin': 'https://another.test'}, json={}).status_code, 403)
        self.assertEqual(self.login(self.a, 'first.user', second).status_code, 401)
        bad = self.login(self.a, 'first.user', 'secret')
        self.assertEqual(bad.status_code, 422)
        self.assertNotIn('secret', bad.text)
        result = self.login(self.a, 'FIRST.USER', first)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json(), {'name': 'first.user'})
        cookie = result.headers['set-cookie']
        for flag in (COOKIE + '=', 'HttpOnly', 'Secure', 'Path=/', 'SameSite=strict'):
            self.assertIn(flag, cookie)
        self.assertNotIn('Domain=', cookie)
        self.assertEqual(self.login(self.b, 'second-user', second).status_code, 200)
        self.assertEqual(self.login(self.other, 'first.user', first).status_code, 200)
        self.assertEqual(self.a.get('/api/me').json(), {'name': 'first.user'})
        self.assertEqual(self.a.post('/api/register', json={}).status_code, 404)
        self.assertEqual(self.a.post('/api/jobs', json={'url': 'https://example.invalid/video'}).status_code, 400)
        self.assertEqual(self.a.post('/api/jobs', json={'url': 'https://youtu.be/test', 'quality': 'bad'}).status_code, 400)

        result = self.a.post('/api/jobs', json={'url': 'https://youtu.be/test', 'quality': '720'})
        self.assertEqual(result.status_code, 202, result.text)
        key = result.json()['id']
        job = self.wait_status(self.a, key, 'ready')
        self.assertEqual(job['size'], len(FILE))
        self.assertEqual(job['title'], '测试文件')
        path = f'/api/jobs/{key}/file'
        self.assertEqual(self.b.get('/api/jobs').json(), {'jobs': []})
        self.assertEqual(self.b.get(path).status_code, 404)
        self.assertEqual(self.b.get(path, headers={'Range': 'bytes=0-7'}).status_code, 404)
        self.assertEqual(self.a.get(path, headers={'Range': 'bytes=1048576-'}).status_code, 416)
        self.assertEqual(self.a.get(path, headers={'Range': 'bytes=0-7,10-11'}).status_code, 400)
        self.assertEqual(self.a.head(path).headers['Content-Length'], str(len(FILE)))
        result = self.a.get(path)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.content, FILE)
        self.assertIn(quote('测试文件.mp4'), result.headers['Content-Disposition'])
        self.assertEqual(result.headers['Content-Type'], 'video/mp4')
        self.assertIn('no-store', result.headers['Cache-Control'])
        result = self.a.get(path, headers={'Range': 'bytes=0-7'})
        self.assertEqual(result.status_code, 206)
        self.assertEqual(result.content, FILE[:8])
        result = self.b.post('/api/jobs', json={'url': 'https://youtu.be/unavailable'})
        self.assertEqual(result.status_code, 202)
        failed = self.wait_status(self.b, result.json()['id'], 'failed')
        self.assertFalse((self.directory / 'app/downloads' / failed['id']).exists())
        self.assertEqual(self.b.get(f'/api/jobs/{failed["id"]}/file').status_code, 409)

        auth_path = '/api/collections/members/auth-with-password'
        token = self.pb.post(auth_path, json={'identity': 'first.user', 'password': first}).json()['token']
        self.assertIn(self.pb.patch(f'{self.url}/{member}', headers={'Authorization': token},
                                    json={'enabled': False}).status_code, (401, 403, 404))
        self.assertEqual(self.a.post('/api/password', json={'current': second, 'new': new}).status_code, 400)
        result = self.a.post('/api/password', json={'current': first, 'new': new})
        self.assertEqual(result.status_code, 200, result.text)
        refresh_path = '/api/collections/members/auth-refresh'
        self.assertEqual(self.pb.post(refresh_path, headers={'Authorization': token}).status_code, 401)
        self.assertEqual(self.other.get('/api/me').status_code, 401)
        self.assertEqual(self.a.get(path).status_code, 401)
        self.assertEqual(self.login(self.a, 'first.user', first).status_code, 401)
        self.assertEqual(self.login(self.a, 'first.user', new).status_code, 200)
        self.assertEqual(self.login(self.other, 'first.user', new).status_code, 200)
        self.set_enabled(member, False)
        self.assertEqual(self.a.get(path).status_code, 401)
        self.assertEqual(self.login(self.a, 'first.user', new).status_code, 401)
        self.set_enabled(member, True)
        self.assertEqual(self.other.get('/api/me').status_code, 401)
        self.assertEqual(self.login(self.a, 'first.user', new).status_code, 200)
        self.assertEqual(self.a.get(path).status_code, 200)
        active = self.a.cookies[COOKIE]
        self.assertEqual(self.a.post('/api/logout', json={}).status_code, 200)
        self.assertEqual(self.a.get(path, headers={'Cookie': f'{COOKIE}={active}'}).status_code, 401)
        self.assertEqual(self.b.get('/api/me').status_code, 200)

    def test_admin_onboarding_profile_and_member_management(self):
        initial, changed, member_password, reset = (secrets.token_urlsafe(24) for _ in range(4))
        email, own_email = 'generated-admin@mediadock.invalid', 'owner@example.invalid'
        result = self.pb.post('/api/collections/_superusers/records', headers=self.admin, json={
            'email': email, 'password': initial, 'passwordConfirm': initial, 'mediadockSetupRequired': True,
        })
        self.assertEqual(result.status_code, 200, result.text)
        credentials = self.directory / 'pb_data/mediadock-initial-admin.json'
        credentials.write_text(json.dumps({'email': email, 'password': initial}))
        self.assertEqual(self.login(self.a, email, initial).json(), {'name': email, 'role': 'admin', 'setup_required': True})
        self.assertEqual(self.login(self.other, email, initial).status_code, 200)
        self.assertEqual(self.a.get('/api/me').json()['setup_required'], True)
        self.assertEqual(self.a.get('/api/admin/members').status_code, 403)
        self.assertEqual(self.a.get('/api/jobs').status_code, 403)
        self.assertEqual(self.a.post('/api/admin/profile', json={'email': own_email, 'current': initial, 'new': 'short'}).status_code, 422)
        self.assertEqual(self.a.post('/api/admin/profile', json={'email': own_email, 'current': changed, 'new': changed}).status_code, 400)
        self.assertEqual(self.a.post('/api/admin/profile', json={'email': email, 'current': initial, 'new': changed}).status_code, 400)
        self.assertEqual(self.a.post('/api/admin/profile', json={
            'email': own_email, 'current': secrets.token_urlsafe(24), 'new': changed,
        }).status_code, 400)
        self.assertEqual(self.a.post('/api/admin/profile', json={
            'email': self.legacy_admin[0], 'current': initial, 'new': changed,
        }).status_code, 400)
        self.assertEqual(self.a.get('/api/me').json()['name'], email)
        self.assertTrue(credentials.exists())
        result = self.a.post('/api/admin/profile', json={'email': own_email, 'current': initial, 'new': changed})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertFalse(credentials.exists())
        self.assertEqual(self.other.get('/api/me').status_code, 401)
        self.assertEqual(self.a.get('/api/me').status_code, 401)
        self.assertEqual(self.login(self.a, email, initial).status_code, 401)
        result = self.login(self.a, own_email, changed)
        self.assertEqual(result.json(), {'name': own_email, 'role': 'admin', 'setup_required': False})
        self.assertNotIn('token', result.text)
        self.assertEqual(self.a.get('/api/admin/members').status_code, 200)
        self.assertEqual(self.a.get('/api/admin/members?page=0').status_code, 422)
        self.assertEqual(self.a.post('/api/admin/members', json={
            'action': 'create', 'username': 'web-member', 'password': 'short',
        }).status_code, 400)
        result = self.a.post('/api/admin/members', json={
            'action': 'create', 'username': 'web-member', 'password': member_password,
        })
        self.assertEqual(result.status_code, 200, result.text)
        members = self.a.get('/api/admin/members').json()['members']
        member = next(item for item in members if item['username'] == 'web-member')
        self.assertTrue(member['setup_required'])
        self.assertNotIn('password', member)
        self.assertEqual(self.login(self.b, 'web-member', member_password).status_code, 200)
        self.assertEqual(self.b.get('/api/admin/members').status_code, 403)
        self.assertEqual(self.b.post('/api/admin/profile', json={'email': own_email, 'current': member_password, 'new': reset}).status_code, 403)
        for action, login_status in (('disable', 401), ('enable', 200)):
            self.assertEqual(self.a.post('/api/admin/members', json={'action': action, 'record': member['id']}).status_code, 200)
            self.assertEqual(self.b.get('/api/me').status_code, 401)
            self.assertEqual(self.login(self.b, 'web-member', member_password).status_code, login_status)
        self.assertEqual(self.a.post('/api/admin/members', json={'action': 'password', 'record': member['id'], 'password': reset}).status_code, 200)
        self.assertEqual(self.b.get('/api/me').status_code, 401)
        self.assertEqual(self.login(self.b, 'web-member', reset).status_code, 200)
        self.assertEqual(self.a.post('/api/admin/members', json={'action': 'enable', 'record': member['id'], 'role': 'admin'}).status_code, 422)
        self.assertEqual(self.a.get('/api/collections/_superusers/records').status_code, 403)

    def test_existing_administrator_can_sign_in_after_migration(self):
        email, password = self.legacy_admin
        result = self.login(self.a, email, password)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json(), {'name': email, 'role': 'admin', 'setup_required': False})
        self.assertEqual(self.a.get('/api/admin/members').status_code, 200)

    def test_migration_preserves_active_and_disabled_members(self):
        result = self.login(self.a, 'legacy.active', self.legacy_password)
        self.assertEqual(result.json(), {'name': 'legacy.active'})
        self.assertEqual(self.a.get('/api/jobs').status_code, 200)
        self.assertEqual(self.login(self.b, 'legacy.disabled', self.legacy_password).status_code, 401)
        self.assertEqual(self.login(self.other, *self.legacy_admin).status_code, 200)
        records = self.other.get('/api/admin/members?q=legacy.').json()['members']
        self.assertEqual([member['enabled'] for member in records], [True, False])
        for member in records:
            self.assertFalse(member['setup_required'])
            self.assertEqual((member['daily_limit'], member['used_today'], member['expires_on']), (0, 0, ''))

    def test_new_member_password_usage_expiry_and_admin_dashboard(self):
        admin, member = self.a, self.b
        self.assertEqual(self.login(admin, *self.legacy_admin).status_code, 200)
        self.assertIn('free', admin.get('/api/admin/status').json())
        result = admin.post('/api/admin/members', json={'action': 'create', 'username': 'my-new-member', 'daily_limit': 1})
        self.assertEqual(result.status_code, 200, result.text)
        initial = result.json()['initial_password']
        found = admin.get('/api/admin/members?q=new-member')
        self.assertNotIn(initial, found.text)
        self.assertEqual(found.json()['total'], 1)
        record = found.json()['members'][0]['id']
        self.assertEqual(self.login(member, 'my-new-member', initial).json()['setup_required'], True)
        self.assertEqual(member.get('/api/jobs').status_code, 403)
        self.assertEqual(member.get('/api/admin/status').status_code, 403)
        new = secrets.token_urlsafe(20)
        result = member.post('/api/password', json={'current': initial, 'new': new})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.login(member, 'my-new-member', initial).status_code, 401)
        self.assertEqual(self.login(member, 'my-new-member', new).json()['used_today'], 0)
        for source, expected in (('unavailable', 'failed'), ('success', 'ready')):
            result = member.post('/api/jobs', json={'url': 'https://youtu.be/' + source})
            self.assertEqual(result.status_code, 202, result.text)
            self.wait_status(member, result.json()['id'], expected)
        self.assertEqual(member.get('/api/me').json()['used_today'], 1)
        self.assertEqual(member.post('/api/jobs', json={'url': 'https://youtu.be/another'}).status_code, 429)
        self.assertEqual(admin.post('/api/admin/members', json={'action': 'limits', 'record': record, 'expires_on': '2001-01-01'}).status_code, 200)
        self.assertEqual(member.get('/api/jobs').status_code, 401)
        self.assertEqual(self.login(member, 'my-new-member', new).status_code, 403)
        self.assertEqual(admin.post('/api/admin/members', json={'action': 'limits', 'record': record}).status_code, 200)
        self.assertEqual(self.login(member, 'my-new-member', new).status_code, 200)
        password = admin.post('/api/admin/members', json={'action': 'password', 'record': record}).json()['initial_password']
        self.assertEqual(member.get('/api/me').status_code, 401)
        self.assertTrue(self.login(member, 'my-new-member', password).json()['setup_required'])

    def test_share_preview_cancel_retry_and_cross_member_isolation(self):
        first, second = secrets.token_urlsafe(20), secrets.token_urlsafe(20)
        self.create_member('sender', first)
        self.create_member('receiver', second)
        self.assertEqual(self.login(self.a, 'sender', first).status_code, 200)
        self.assertEqual(self.login(self.b, 'receiver', second).status_code, 200)
        text = '快来看看 https://youtu.be/demo 。还有 https://v.kuaishou.com/test/，复制打开'
        links = self.a.post('/api/links', json={'text': text}).json()['links']
        self.assertEqual([i['platform'] for i in links], ['YouTube', '快手'])
        self.assertEqual(self.a.post('/api/jobs', json={'url': text}).status_code, 400)
        preview = self.a.post('/api/jobs', json={'url': '看看 https://youtu.be/example', 'preview': True}).json()['id']
        job = self.wait_status(self.a, preview, 'preview')
        self.assertEqual(job['author'], '小林')
        self.assertEqual(job['choices'][0]['height'], 720)
        self.assertNotIn('url', job)
        self.assertEqual(self.b.post('/api/jobs', json={'source': preview}).status_code, 404)
        self.assertEqual(self.b.get(f'/api/jobs/{preview}/cover').status_code, 404)
        self.assertEqual(self.a.post('/api/jobs', json={'source': preview, 'quality': '1080', 'output': 'mp4'}).status_code, 400)
        self.assertEqual(self.a.post('/api/jobs', json={'source': preview, 'quality': '720', 'output': 'webm'}).status_code, 400)
        job = self.a.post('/api/jobs', json={'source': preview, 'quality': '720', 'output': 'mp4'}).json()
        self.wait_status(self.a, job['id'], 'ready')
        slow = self.a.post('/api/jobs', json={'url': 'https://youtu.be/slow'}).json()['id']
        self.assertEqual(self.b.post(f'/api/jobs/{slow}/cancel', json={}).status_code, 404)
        for _ in range(30):
            task = self.a.get('/api/jobs').json()['jobs'][0]
            if 'eta' in task:
                break
            time.sleep(.04)
        self.assertEqual(task['eta'], 12)
        self.assertEqual(self.a.post(f'/api/jobs/{slow}/cancel', json={}).status_code, 200)
        self.wait_status(self.a, slow, 'cancelled')
        fail = self.a.post('/api/jobs', json={'url': 'https://youtu.be/unavailable'}).json()['id']
        self.assertIn('连接视频平台失败', self.wait_status(self.a, fail, 'failed')['error'])
        retry = self.a.post('/api/jobs', json={'source': fail}).json()['id']
        self.assertNotEqual(retry, fail)
        self.wait_status(self.a, retry, 'failed')
