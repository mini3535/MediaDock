"""Run only against a freshly installed, disposable Compose deployment."""
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import tarfile
import tempfile
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPCookieProcessor, ProxyHandler, Request

HOSTED = Path(__file__).resolve().parents[1]


def main():
    if os.environ.get('MEDIADOCK_DISPOSABLE_TEST') != '1':
        raise SystemExit('Set MEDIADOCK_DISPOSABLE_TEST=1 only on a fresh disposable deployment.')
    config = dict(line.split('=', 1) for line in (HOSTED / '.env').read_text().splitlines()
                  if line and not line.startswith('#'))
    origin = config['MEDIADOCK_ORIGIN']
    assert origin == 'http://127.0.0.1:' + config['MEDIADOCK_HTTP_PORT'], 'Use SSH/local mode for this test.'
    admin_url = 'http://127.0.0.1:' + config['MEDIADOCK_ADMIN_PORT']
    environment = os.environ.copy()
    for name in ('MEDIADOCK_ORIGIN', 'MEDIADOCK_HTTP_PORT', 'MEDIADOCK_ADMIN_PORT'):
        environment.pop(name, None)
    compose_command = ['docker', 'compose', '--project-name', 'mediadock-hosted',
                       '--project-directory', str(HOSTED), '--env-file', str(HOSTED / '.env'),
                       '--file', str(HOSTED / 'compose.yaml')]

    def compose(*args):
        return subprocess.check_output([*compose_command, *args], env=environment, text=True)

    def manage(action):
        subprocess.run(['sh', str(HOSTED / 'manage.sh'), action], check=True,
                       stdout=subprocess.DEVNULL, env=environment)

    browser = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(url, body=None, headers=None):
        payload = json.dumps(body).encode() if body is not None else None
        request_headers = {'Content-Type': 'application/json', **(headers or {})}
        with browser.open(Request(url, payload, request_headers), timeout=5) as response:
            return json.load(response), response.headers

    # Consume the real first-run flow instead of creating an admin from CLI arguments.
    setup = compose('exec', '-T', 'pocketbase', 'cat', '/tmp/mediadock-pb-setup').strip()
    assert setup.startswith('_/#/pbinstall/'), 'A fresh PocketBase setup link is required.'
    temporary_token = setup.rsplit('/', 1)[1]
    password, admin_password = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    email = 'compose-test@example.invalid'
    request(admin_url + '/api/collections/_superusers/records',
            {'email': email, 'password': admin_password, 'passwordConfirm': admin_password},
            {'Authorization': temporary_token})
    login, _ = request(admin_url + '/api/collections/_superusers/auth-with-password',
                       {'identity': email, 'password': admin_password})
    request(admin_url + '/api/collections/members/records',
            {'username': 'compose-test', 'enabled': True, 'password': password, 'passwordConfirm': password},
            {'Authorization': login['token']})

    def member_login():
        result, headers = request(origin + '/api/login', {'username': 'compose-test', 'password': password},
                                  {'Origin': origin})
        assert result == {'name': 'compose-test'}
        assert 'HttpOnly' in headers['Set-Cookie']
        result, _ = request(origin + '/api/me')
        assert result == {'name': 'compose-test'}

    member_login()
    try:
        request(origin + '/api/collections/members/records')
        raise AssertionError('PocketBase must not be proxied by the app.')
    except HTTPError as error:
        assert error.code == 404
    for service in ('pocketbase', 'mediadock'):
        container = compose('ps', '-q', service).strip()
        details = json.loads(subprocess.check_output(['docker', 'inspect', container], text=True))[0]
        assert details['Config']['User'] == '10001:10001'
        for bindings in details['NetworkSettings']['Ports'].values():
            for binding in bindings or []:
                assert binding['HostIp'] == '127.0.0.1'

    manage('restart')
    member_login()
    result, _ = request(admin_url + '/api/collections/_superusers/auth-with-password',
                       {'identity': email, 'password': admin_password})
    assert result.get('token')
    manage('backup')
    # Ensure both services have recovered before testing the member account again.
    compose('up', '-d', '--wait', '--wait-timeout', '120')
    member_login()
    archive = max((HOSTED.parent / 'backups').glob('pocketbase-*.tar.gz'), key=lambda file: file.stat().st_mtime)
    with tarfile.open(archive) as backup, tempfile.TemporaryDirectory() as directory:
        database = Path(directory) / 'data.db'
        database.write_bytes(backup.extractfile('./data.db').read())
        with sqlite3.connect(database) as connection:
            assert connection.execute('SELECT username FROM members WHERE username = ?',
                                      ('compose-test',)).fetchone() == ('compose-test',)
    logs = compose('logs', '--no-color')
    for secret in (temporary_token, password, admin_password, '/#/pbinstall/'):
        assert secret not in logs, 'Credentials appeared in container logs.'
    print('Compose smoke test passed: first admin, member login, private ports, restart and account backup.')


if __name__ == '__main__':
    main()
