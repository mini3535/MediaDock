"""Full installation on a fresh disposable Linux Docker host only."""
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import ssl
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import build_opener, HTTPCookieProcessor, HTTPSHandler, ProxyHandler, Request

HOSTED = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOSTED))
from deployment.cli import Deployment


def main():
    if os.environ.get('MEDIADOCK_DISPOSABLE_TEST') != '1' or (HOSTED / '.env').exists():
        raise SystemExit('Use a fresh disposable checkout with MEDIADOCK_DISPOSABLE_TEST=1.')
    deployment = Deployment()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(('1.1.1.1', 80))
        address = probe.getsockname()[0]
    secrets_used = []

    def manage(action, text=None):
        result = subprocess.run(['sh', str(HOSTED / 'manage.sh'), action], input=text,
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode:
            output = result.stdout + result.stderr
            for secret in secrets_used:
                output = output.replace(secret, '[redacted]')
            raise AssertionError(output)
        return result.stdout

    print('Testing public IP + HTTP installation.', flush=True)
    manage('install', f'1\n{address}\n18115\n8090\n')
    deployment.load()
    site = deployment.values['MEDIADOCK_ORIGIN']
    setup = deployment.compose('exec', '-T', 'pocketbase', 'cat', '/tmp/mediadock-pb-setup', capture=True).stdout.strip()
    secrets_used.append(setup.rsplit('/', 1)[1])
    password, admin_password = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    secrets_used += [password, admin_password]
    email = 'compose-test@example.invalid'
    manage('users', f'{email}\n{admin_password}\n{admin_password}\ncompose-test\n{password}\n{password}\n')
    assert 'compose-test' in manage('users', f'{email}\n{admin_password}\n5\n')
    browser = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(url, body=None, headers=None, client=None):
        data = json.dumps(body).encode() if body is not None else None
        with (client or browser).open(Request(url, data, {'Content-Type': 'application/json', **(headers or {})}), timeout=8) as response:
            return json.load(response), response.headers

    def login(origin, client=None, secure=False):
        result, headers = request(origin + '/api/login', {'username': 'compose-test', 'password': password},
                                  {'Origin': origin}, client)
        assert result == {'name': 'compose-test'}
        assert 'HttpOnly' in headers['Set-Cookie']
        assert ('Secure' in headers['Set-Cookie']) == secure
        assert request(origin + '/api/me', client=client)[0] == {'name': 'compose-test'}

    login(site)
    for service, binding in (('pocketbase', '127.0.0.1'), ('mediadock', '0.0.0.0')):
        container = deployment.compose('ps', '-q', service, capture=True).stdout.strip()
        details = json.loads(subprocess.check_output(['docker', 'inspect', container], text=True))[0]
        for bindings in details['NetworkSettings']['Ports'].values():
            assert all(item['HostIp'] == binding for item in bindings or [])
    app_image = 'ghcr.io/mini3535/mediadock-app:v0.2.0'
    code = f"from urllib.request import ProxyHandler, build_opener; assert build_opener(ProxyHandler({{}})).open('{site}', timeout=8).status == 200"
    subprocess.run(['docker', 'run', '--rm', '--entrypoint', 'python', app_image, '-c', code], check=True)
    manage('restart')
    login(site)
    manage('backup')
    deployment.compose('up', '-d', '--no-build', '--wait', '--wait-timeout', '150')
    login(site)
    archive = max((HOSTED.parent / 'backups').glob('pocketbase-*.tar.gz'), key=lambda file: file.stat().st_mtime)
    with tarfile.open(archive) as backup, tempfile.TemporaryDirectory() as directory:
        database = Path(directory) / 'data.db'
        database.write_bytes(backup.extractfile('./data.db').read())
        with sqlite3.connect(database) as connection:
            assert connection.execute('SELECT username FROM members WHERE username = ?', ('compose-test',)).fetchone() == ('compose-test',)

    print('Testing occupied 80/443, changed HTTP port and independent HTTPS.', flush=True)
    fixture = 'mediadock-occupied-ports-test'
    subprocess.run(['docker', 'run', '-d', '--name', fixture, '-p', '80:8000', '-p', '443:8000',
                    '--entrypoint', 'python', app_image, '-m', 'http.server', '8000'], check=True, stdout=subprocess.DEVNULL)
    try:
        manage('configure', f'1\n{address}\n19115\n9090\n')
        deployment.load()
        site = deployment.values['MEDIADOCK_ORIGIN']
        login(site)
        with tempfile.TemporaryDirectory() as directory:
            certificate, key = (Path(directory) / name for name in ('cert.pem', 'key.pem'))
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                            '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1',
                            '-keyout', str(key), '-out', str(certificate)], check=True, capture_output=True)
            manage('configure', f'3\n127.0.0.1\n19115\n9090\n18443\n{certificate}\n{key}\n')
            deployment.load()
            tls_site = deployment.values['MEDIADOCK_ORIGIN']
            assert tls_site == 'https://127.0.0.1:18443'
            context = ssl.create_default_context(cafile=str(certificate))
            tls_browser = build_opener(ProxyHandler({}), HTTPSHandler(context=context), HTTPCookieProcessor(http.cookiejar.CookieJar()))
            login(tls_site, tls_browser, secure=True)
            manage('restart')
            login(tls_site, tls_browser, secure=True)
            assert subprocess.check_output(['docker', 'inspect', '-f', '{{.State.Running}}', fixture], text=True).strip() == 'true'
        manage('configure', f'1\n{address}\n19115\n9090\n')
        deployment.load()
        login(deployment.values['MEDIADOCK_ORIGIN'])
        assert not deployment.compose('--profile', 'tls', 'ps', '-q', 'tls', capture=True).stdout.strip()
    finally:
        subprocess.run(['docker', 'rm', '-f', fixture], check=False, stdout=subprocess.DEVNULL)

    logs = deployment.compose('logs', '--no-color', capture=True).stdout
    for secret in (*secrets_used, '/#/pbinstall/'):
        assert secret not in logs, 'Credentials appeared in container logs.'
    print('Passed public HTTP, CLI accounts, private admin, port changes, custom HTTPS with occupied 80/443, restart and backup.', flush=True)


if __name__ == '__main__':
    main()
