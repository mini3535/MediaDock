"""Full installation on a fresh disposable Linux Docker host only."""
from contextlib import contextmanager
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
import time
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPCookieProcessor, HTTPSHandler, ProxyHandler, Request

HOSTED = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOSTED))
from deployment.cli import Deployment


def occupied_web_port_numbers(image):
    # The runner user cannot bind ports below 1024. Probe inside a disposable
    # root container on the host network without changing the host's settings.
    code = '''import errno, json, socket
occupied = []
for number in (80, 443):
    with socket.socket() as probe:
        try:
            probe.bind(('0.0.0.0', number))
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise
            occupied.append(number)
print(json.dumps(occupied))
'''
    result = subprocess.run(['docker', 'run', '--rm', '--read-only', '--user', '0:0',
                             '--cap-drop', 'ALL', '--cap-add', 'NET_BIND_SERVICE',
                             '--security-opt', 'no-new-privileges:true', '--network', 'host',
                             '--entrypoint', 'python', image, '-c', code],
                            check=True, stdout=subprocess.PIPE, text=True)
    return set(json.loads(result.stdout))


@contextmanager
def occupied_web_ports(image):
    """Keep existing listeners and occupy only free standard web ports."""
    fixture = 'mediadock-occupied-ports-test'
    bindings = []
    occupied = occupied_web_port_numbers(image)
    for number in (80, 443):
        if number in occupied:
            print(f'Port {number} is already occupied. Keeping its existing listener.', flush=True)
        else:
            bindings += ['-p', f'{number}:8000']
    try:
        if bindings:
            subprocess.run(['docker', 'run', '-d', '--name', fixture, *bindings,
                            '--entrypoint', 'python', image, '-m', 'http.server', '8000'],
                           check=True, stdout=subprocess.DEVNULL)
        yield fixture if bindings else None
    finally:
        if bindings:
            subprocess.run(['docker', 'rm', '-f', fixture], check=False, stdout=subprocess.DEVNULL)


def assert_web_ports_occupied(image):
    assert occupied_web_port_numbers(image) == {80, 443}, 'Both standard web ports must remain occupied.'


def main():
    if os.environ.get('MEDIADOCK_DISPOSABLE_TEST') != '1' or (HOSTED / '.env').exists():
        raise SystemExit('Use a fresh disposable checkout with MEDIADOCK_DISPOSABLE_TEST=1.')
    deployment = Deployment()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(('1.1.1.1', 80))
        address = probe.getsockname()[0]
    secrets_used = []

    def manage(action, text=None):
        command = (['sh', str(HOSTED / 'install.sh'), str(HOSTED.parent)] if action == 'install'
                   else ['sh', str(HOSTED / 'install.sh')] if action == 'resume'
                   else ['sh', str(HOSTED / 'manage.sh'), action])
        result = subprocess.run(command, input=text,
                                cwd=tempfile.gettempdir() if action == 'resume' else None,
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode:
            output = result.stdout + result.stderr
            for secret in secrets_used:
                output = output.replace(secret, '[redacted]')
            raise AssertionError(output)
        return result.stdout

    print('Testing public IP + HTTP installation.', flush=True)
    installation = manage('install', f'1\n3\n{address}\n\nHTTP\n')
    if os.environ.get('MEDIADOCK_TEST_PUBLISHED') == '1':
        assert '将尝试使用宿主机网络从源码构建' not in installation
    deployment.load()
    site = deployment.values['MEDIADOCK_ORIGIN']
    initial = json.loads(deployment.compose('exec', '-T', 'pocketbase', 'cat', '/data/mediadock-initial-admin.json', capture=True).stdout)
    secrets_used.append(initial['password'])
    assert initial['password'] in installation
    assert initial['password'] in manage('users', '')
    password, admin_password = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    secrets_used += [password, admin_password]
    email = 'compose-test@example.invalid'
    browser = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))
    admin_browser = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(url, body=None, headers=None, client=None):
        data = json.dumps(body).encode() if body is not None else None
        with (client or browser).open(Request(url, data, {'Content-Type': 'application/json', **(headers or {})}), timeout=8) as response:
            return json.load(response), response.headers

    print('Testing generated administrator, mandatory browser setup and web member creation.', flush=True)
    result, _ = request(site + '/api/login', {'username': initial['email'], 'password': initial['password']},
                        {'Origin': site}, admin_browser)
    assert result == {'name': initial['email'], 'role': 'admin', 'setup_required': True}
    try:
        request(site + '/api/admin/members', client=admin_browser)
        raise AssertionError('Initial administrator bypassed profile setup.')
    except HTTPError as error:
        assert error.code == 403
    request(site + '/api/admin/profile', {'email': email, 'current': initial['password'], 'new': admin_password},
            {'Origin': site}, admin_browser)
    result, _ = request(site + '/api/login', {'username': email, 'password': admin_password}, {'Origin': site}, admin_browser)
    assert result == {'name': email, 'role': 'admin', 'setup_required': False}
    assert deployment.compose('exec', '-T', 'pocketbase', 'test', '!', '-e', '/data/mediadock-initial-admin.json', check=False).returncode == 0
    new_member, _ = request(site + '/api/admin/members', {'action': 'create', 'username': 'compose-test'},
                            {'Origin': site}, admin_browser)
    member_initial = new_member['initial_password']
    secrets_used.append(member_initial)
    assert 'free' in request(site + '/api/admin/status', client=admin_browser)[0]

    def first_login(current, changed):
        info, _ = request(site + '/api/login', {'username': 'compose-test', 'password': current}, {'Origin': site})
        assert info['setup_required']
        try:
            request(site + '/api/jobs')
            raise AssertionError('Initial password gave access to downloads.')
        except HTTPError as error:
            assert error.code == 403
        request(site + '/api/password', {'current': current, 'new': changed}, {'Origin': site})

    first_login(member_initial, password)
    assert any(item['username'] == 'compose-test' for item in request(site + '/api/admin/members', client=admin_browser)[0]['members'])
    # A short password must retry in place without requesting the email again.
    assert 'compose-test' in manage('users', f'{email}\nshort\n{admin_password}\n5\n')

    print('Testing forgotten administrator password recovery without the old password.', flush=True)
    # The member's first password change revoked its initial login. Establish a
    # valid session before checking that administrator recovery preserves it.
    assert request(site + '/api/login', {'username': 'compose-test', 'password': password},
                   {'Origin': site})[0] == {'name': 'compose-test'}
    assert request(site + '/api/me')[0] == {'name': 'compose-test'}
    assert 'mediadock reset-admin' in admin_browser.open(site, timeout=8).read().decode()
    assert '已取消' in manage('reset-admin', '0\n')
    recovered_password = secrets.token_urlsafe(24)
    secrets_used.append(recovered_password)
    recovery = manage('reset-admin', f'\n1\nshort\n{recovered_password}\n{recovered_password}\n')
    assert email in recovery and '管理员密码已重置' in recovery and '至少 12 个字符' in recovery
    assert recovered_password not in recovery
    for endpoint, body in (('/api/me', None), ('/api/login', {'username': email, 'password': admin_password})):
        try:
            request(site + endpoint, body, {'Origin': site}, admin_browser)
            raise AssertionError('The previous administrator login remained valid after recovery.')
        except HTTPError as error:
            assert error.code == 401
    admin_password = recovered_password
    result, _ = request(site + '/api/login', {'username': email, 'password': admin_password}, {'Origin': site}, admin_browser)
    assert result == {'name': email, 'role': 'admin', 'setup_required': False}
    assert request(site + '/api/me')[0] == {'name': 'compose-test'}
    assert any(item['username'] == 'compose-test' for item in request(site + '/api/admin/members', client=admin_browser)[0]['members'])

    def login(origin, client=None, secure=False):
        result, headers = request(origin + '/api/login', {'username': 'compose-test', 'password': password},
                                  {'Origin': origin}, client)
        assert result == {'name': 'compose-test'}
        assert 'HttpOnly' in headers['Set-Cookie']
        assert ('Secure' in headers['Set-Cookie']) == secure
        assert request(origin + '/api/me', client=client)[0] == {'name': 'compose-test'}

    login(site)
    manage('users', f'{email}\n{admin_password}\n3\ncompose-test\n')
    try:
        login(site)
        raise AssertionError('Disabled member could still log in.')
    except HTTPError as error:
        assert error.code == 401
    manage('users', f'{email}\n{admin_password}\n4\ncompose-test\n')
    login(site)
    changed_password = secrets.token_urlsafe(24)
    secrets_used.append(changed_password)
    manage('users', f'{email}\n{admin_password}\n2\ncompose-test\n{changed_password}\n{changed_password}\n')
    password = secrets.token_urlsafe(24)
    secrets_used.append(password)
    first_login(changed_password, password)
    login(site)
    for service, binding in (('pocketbase', '127.0.0.1'), ('mediadock', '0.0.0.0')):
        container = deployment.compose('ps', '-q', service, capture=True).stdout.strip()
        details = json.loads(subprocess.check_output(['docker', 'inspect', container], text=True))[0]
        for bindings in details['NetworkSettings']['Ports'].values():
            assert all(item['HostIp'] == binding for item in bindings or [])
    app_image = 'ghcr.io/mini3535/mediadock-app:v0.6.2'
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

    print('Testing restoration using a verified copy and a mandatory safety backup.', flush=True)
    request(site + '/api/login', {'username': email, 'password': admin_password}, {'Origin': site}, admin_browser)
    status = request(site + '/api/admin/status', client=admin_browser)[0]
    assert status['backups'][0]['name'] == archive.name and status['mode'] == 'http'
    record = request(site + '/api/admin/members?q=compose', client=admin_browser)[0]['members'][0]['id']
    request(site + '/api/admin/members', {'action': 'disable', 'record': record}, {'Origin': site}, admin_browser)
    assert '账号已恢复' in manage('restore-accounts', '1\nRESTORE\n')
    login(site)
    assert len(list((HOSTED.parent / 'backups').glob('pocketbase-*.tar.gz'))) >= 2

    print('Testing occupied 80/443, changed HTTP port and independent HTTPS.', flush=True)
    with occupied_web_ports(app_image) as fixture:
        assert_web_ports_occupied(app_image)
        # The occupied port must be rejected and the next answer accepted.
        configuration = manage('configure', f'1\n3\n{address}\np\n80\n19115\na\n9090\n\nHTTP\n')
        assert '端口 80 无法绑定' in configuration
        deployment.load()
        site = deployment.values['MEDIADOCK_ORIGIN']
        login(site)
        with tempfile.TemporaryDirectory() as directory:
            certificate, key = (Path(directory) / name for name in ('cert.pem', 'key.pem'))
            def renew():
                subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                                '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1',
                                '-keyout', str(key), '-out', str(certificate)], check=True, capture_output=True)

            renew()
            manage('configure', f'3\n2\n127.0.0.1\np\n18443\n\n{certificate}\n{key}\n')
            deployment.load()
            tls_site = deployment.values['MEDIADOCK_ORIGIN']
            assert tls_site == 'https://127.0.0.1:18443'
            context = ssl.create_default_context(cafile=str(certificate))
            member_cookies = http.cookiejar.CookieJar()
            tls_browser = build_opener(ProxyHandler({}), HTTPSHandler(context=context), HTTPCookieProcessor(member_cookies))
            login(tls_site, tls_browser, secure=True)
            manage('restart')
            login(tls_site, tls_browser, secure=True)
            print('Testing certificate replacement without restarting the application.', flush=True)
            tls_id = deployment.compose('ps', '-q', 'tls', capture=True).stdout.strip()
            app_id = deployment.compose('ps', '-q', 'mediadock', capture=True).stdout.strip()
            if os.environ.get('MEDIADOCK_TEST_PUBLISHED') != '1':
                print('Testing uninterrupted transfer across a real Caddy reload.', flush=True)
                binary = Path(directory) / 'caddy'
                subprocess.run(['docker', 'cp', f'{tls_id}:/usr/bin/caddy', str(binary)], check=True)
                binary.chmod(0o700)
                subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', str(HOSTED / 'tests'), '-p', 'test_reload.py', '-v'],
                               env={**os.environ, 'CADDY_BIN': str(binary)}, check=True)
            renew()
            assert '已重新加载' in manage('cert-sync')
            assert '无需重载' in manage('cert-sync')
            assert tls_id and tls_id == deployment.compose('ps', '-q', 'tls', capture=True).stdout.strip()
            assert app_id and app_id == deployment.compose('ps', '-q', 'mediadock', capture=True).stdout.strip()
            # Trust only the replacement certificate and keep the logged-in browser's cookies.
            context = ssl.create_default_context(cafile=str(certificate))
            tls_browser = build_opener(ProxyHandler({}), HTTPSHandler(context=context), HTTPCookieProcessor(member_cookies))
            assert request(tls_site + '/api/me', client=tls_browser)[0] == {'name': 'compose-test'}
            assert_web_ports_occupied(app_image)
            if fixture:
                assert subprocess.check_output(['docker', 'inspect', '-f', '{{.State.Running}}', fixture], text=True).strip() == 'true'
            print('Testing an existing external HTTPS reverse proxy.', flush=True)
            manage('configure', '2\nhttps://127.0.0.1:19443\n\n')
            deployment.load()
            assert deployment.values['MEDIADOCK_HTTP_PORT'] == '19115'
            assert deployment.values['MEDIADOCK_ADMIN_PORT'] == '9090'
            manage('port', '20443\n')
            changed = deployment.load()
            assert changed['MEDIADOCK_ORIGIN'] == 'https://127.0.0.1:20443'
            assert changed['MEDIADOCK_HTTP_PORT'] == '19115' and changed['MEDIADOCK_ADMIN_PORT'] == '9090'
            manage('restore')
            assert deployment.load()['MEDIADOCK_ORIGIN'] == 'https://127.0.0.1:19443'
            proxy = 'mediadock-existing-proxy-test'
            command = ['docker', 'run', '-d', '--name', proxy, '--network', 'mediadock-hosted_default',
                       '--user', f'{os.getuid()}:{os.getgid()}', '-p', '19443:8443',
                       '--tmpfs', '/config:mode=1777', '--tmpfs', '/data:mode=1777']
            for source, target in (('Caddyfile', '/etc/caddy/Caddyfile'), ('cert.pem', '/certs/cert.pem'), ('key.pem', '/certs/key.pem')):
                command += ['-v', f'{HOSTED / "tls" / source}:{target}:ro']
            subprocess.run([*command, 'caddy:2.11.9-alpine'], check=True, stdout=subprocess.DEVNULL)
            try:
                for attempt in range(20):
                    try:
                        login('https://127.0.0.1:19443', tls_browser, secure=True)
                        with patch.dict(os.environ, SSL_CERT_FILE=str(certificate)):
                            assert '登录接口检查通过' in manage('proxy-check')
                        break
                    except URLError:
                        if attempt == 19:
                            raise
                        time.sleep(.5)
            finally:
                subprocess.run(['docker', 'rm', '-f', proxy], check=False, stdout=subprocess.DEVNULL)
        manage('configure', f'1\n3\n{address}\n\nHTTP\n')
        deployment.load()
        login(deployment.values['MEDIADOCK_ORIGIN'])
        result, _ = request(deployment.values['MEDIADOCK_ORIGIN'] + '/api/login',
                            {'username': email, 'password': admin_password},
                            {'Origin': deployment.values['MEDIADOCK_ORIGIN']}, admin_browser)
        assert result == {'name': email, 'role': 'admin', 'setup_required': False}
        assert not deployment.compose('--profile', 'tls', 'ps', '-q', 'tls', capture=True).stdout.strip()
        assert_web_ports_occupied(app_image)

    from smoke_acme import test_automatic_https
    test_automatic_https(deployment, manage, password)
    login(deployment.values['MEDIADOCK_ORIGIN'])

    if os.environ.get('MEDIADOCK_TEST_PUBLISHED') == '1':
        print('Testing update while retaining member credentials.', flush=True)
        update = manage('update')
        assert '将尝试使用宿主机网络从源码构建' not in update
        login(deployment.values['MEDIADOCK_ORIGIN'])

    print('Testing automatic installation recovery from an unrelated directory.', flush=True)
    resumed = manage('resume', '')
    assert '从已有容器识别到安装目录' in resumed
    assert str(HOSTED.parent) in resumed
    assert '已有管理员账号' in resumed
    assert '已在副本中校验数据库' in resumed
    login(deployment.values['MEDIADOCK_ORIGIN'])

    if os.environ.get('MEDIADOCK_TEST_PUBLISHED') == '1':
        print('Testing in-place repair of a legacy external URL with a local-only listener.', flush=True)
        previous = deployment.load()
        assert previous['MEDIADOCK_MODE'] == 'http' and previous['MEDIADOCK_BIND'] == '0.0.0.0'
        path = HOSTED / '.env'
        broken = path.read_text().replace('MEDIADOCK_BIND=0.0.0.0', 'MEDIADOCK_BIND=127.0.0.1')
        path.write_text(broken)
        # Declining the final confirmation must not touch the running service or old settings.
        assert '已返回' in manage('resume', '\n3\n\n\n0\n')
        assert path.read_text() == broken
        login(previous['MEDIADOCK_ORIGIN'])
        repaired = manage('resume', '\n3\n\n\nHTTP\n')
        assert '旧版填写了外部网址' in repaired and '已在副本中校验数据库' in repaired
        assert deployment.load() == previous
        login(previous['MEDIADOCK_ORIGIN'])

    logs = deployment.compose('logs', '--no-color', capture=True).stdout
    for secret in (*secrets_used, '/#/pbinstall/'):
        assert secret not in logs, 'Credentials appeared in container logs.'
    print('Passed automatic admin setup, browser profile and members, forgotten admin password recovery, password retry, public HTTP, CLI accounts, private backend, port changes, custom HTTPS with occupied 80/443, restart and backup.', flush=True)


if __name__ == '__main__':
    main()
