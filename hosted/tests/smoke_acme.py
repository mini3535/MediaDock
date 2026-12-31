"""Real HTTP-01 and TLS-ALPN-01 challenges against a disposable local Pebble CA."""
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
from urllib.request import build_opener, HTTPSHandler, ProxyHandler

from deployment.acme import caddyfile, save_automatic
from deployment.webroot import SUFFIX
from deployment.config import save_settings
from deployment.snapshots import Snapshot


def test_automatic_https(deployment, manage, member_password):
    if os.environ.get('MEDIADOCK_DISPOSABLE_TEST') != '1':
        raise RuntimeError('ACME smoke tests require a disposable host.')
    hosted = deployment.hosted
    snapshot = Snapshot(hosted)
    old_trust = os.environ.get('SSL_CERT_FILE')
    container = 'mediadock-pebble.test'
    temporary = tempfile.TemporaryDirectory()
    directory = Path(temporary.name)
    try:
        # Bind only the management API to a random loopback host port.
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            management_port = probe.getsockname()[1]
        certificate, key = directory / 'server.pem', directory / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=mediadock-pebble.test', '-addext', 'subjectAltName=DNS:mediadock-pebble.test,IP:127.0.0.1',
                        '-keyout', str(key), '-out', str(certificate)], check=True, capture_output=True)
        configuration = {'pebble': {'listenAddress': '0.0.0.0:14000', 'managementListenAddress': '0.0.0.0:15000',
                         'certificate': '/fixture/server.pem', 'privateKey': '/fixture/key.pem',
                         'httpPort': 8080, 'tlsPort': 8443, 'externalAccountBindingRequired': False,
                         'profiles': {'default': {'description': 'Isolated MediaDock smoke test', 'validityPeriod': 7776000},
                                      'shortlived': {'description': 'Unattended renewal test', 'validityPeriod': 45}}}}
        (directory / 'pebble.json').write_text(json.dumps(configuration))
        subprocess.run(['docker', 'run', '-d', '--name', container, '--network', 'mediadock-hosted_default',
                        '--user', f'{os.getuid()}:{os.getgid()}', '-p', f'127.0.0.1:{management_port}:15000',
                        '-v', f'{directory}:/fixture:ro', '-e', 'PEBBLE_VA_NOSLEEP=1', '-e', 'PEBBLE_WFE_NONCEREJECT=0', '-e', 'PEBBLE_AUTHZREUSE=0',
                        'ghcr.io/letsencrypt/pebble:2.10.3@sha256:0c81f05db371f436c97fb894bd6d2ab8fc9c8e2ce40f8bef8a8e15941bcd75ef', '-config', '/fixture/pebble.json'],
                       check=True, stdout=subprocess.DEVNULL)
        client = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context(cafile=str(certificate))))
        for attempt in range(40):
            try:
                with client.open(f'https://127.0.0.1:{management_port}/roots/0', timeout=2) as response:
                    root_certificate = response.read()
                break
            except OSError:
                if attempt == 39:
                    raise
                time.sleep(.5)
        root = directory / 'root.pem'
        root.write_bytes(root_certificate)
        os.environ['SSL_CERT_FILE'] = str(root)
        acme = hosted / 'acme'
        acme.mkdir(mode=0o700, exist_ok=True)
        (acme / 'secrets').mkdir(mode=0o700, exist_ok=True)
        shutil.copyfile(certificate, acme / 'pebble-server.pem')
        settings = deployment.values | {'MEDIADOCK_MODE': 'auto', 'MEDIADOCK_ORIGIN': 'https://mediadock.example.test:18443',
                    'MEDIADOCK_BIND': '127.0.0.1', 'MEDIADOCK_ALLOW_HTTP': '0', 'MEDIADOCK_TLS_PORT': '18443',
                    'MEDIADOCK_ACME_METHOD': 'http', 'MEDIADOCK_ACME_PROVIDER': 'none'}
        # Distinct DNS names ensure each method has to obtain its own certificate.
        tls_host = 'tls.mediadock.example.test'
        tls_settings = settings | {'MEDIADOCK_ACME_METHOD': 'tls', 'MEDIADOCK_TLS_PORT': '443',
                                   'MEDIADOCK_ORIGIN': 'https://' + tls_host}
        second_site = caddyfile(tls_settings).split('\n}\n', 1)[1]
        text = (caddyfile(settings) + second_site).replace('issuer acme {', 'issuer acme {\n      profile default\n      dir https://mediadock-pebble.test:14000/dir\n      trusted_roots /etc/mediadock/pebble-server.pem')
        assert text.count('dir https://mediadock-pebble.test:14000/dir') == 2
        (acme / 'Caddyfile').write_text(text)
        # Pebble validates HTTP on Docker port 8080 with real DNS and HTTP requests.
        # No host port 80/443 or public DNS names are needed by this isolated fixture.
        overlay = {'services': {'autohttps': {'ports': ['0.0.0.0:18443:8443'],
                   'networks': {'default': {'aliases': ['mediadock.example.test', tls_host]}}}}}
        (hosted / 'compose.auto.yaml').write_text(json.dumps(overlay))
        save_settings(hosted / '.env', settings)
        print('Testing real ACME issuance using the isolated Pebble CA.', flush=True)
        installation = manage('build' if os.environ.get('MEDIADOCK_BUILD_FROM_SOURCE') == '1' else 'start')
        if os.environ.get('MEDIADOCK_TEST_PUBLISHED') == '1':
            assert '将尝试使用宿主机网络从源码构建' not in installation
        deployment.load()
        deployment.certificate_status()
        print('Checking the distinct certificate obtained using TLS-ALPN-01.', flush=True)
        tls_context = ssl.create_default_context(cafile=str(root))
        for attempt in range(40):
            try:
                with socket.create_connection(('127.0.0.1', 18443), timeout=5) as raw:
                    with tls_context.wrap_socket(raw, server_hostname=tls_host) as secured:
                        assert ('DNS', tls_host) in secured.getpeercert()['subjectAltName']
                break
            except OSError:
                if attempt == 39:
                    raise
                time.sleep(.5)
        connection = http.client.HTTPSConnection('mediadock.example.test', 18443,
                     context=ssl.create_default_context(cafile=str(root)))
        connection.sock = connection._context.wrap_socket(socket.create_connection(('127.0.0.1', 18443)),
                                                         server_hostname='mediadock.example.test')
        try:
            connection.request('POST', '/api/login', json.dumps({'username': 'compose-test', 'password': member_password}),
                               {'Content-Type': 'application/json', 'Origin': settings['MEDIADOCK_ORIGIN']})
            response = connection.getresponse()
            assert response.status == 200
            assert 'Secure' in response.getheader('Set-Cookie')
            assert json.loads(response.read()) == {'name': 'compose-test'}
        finally:
            connection.close()
        saved = deployment.compose('exec', '-T', 'autohttps', 'sh', '-c', "find /data -name '*.crt' -exec cat '{}' ';'", capture=True).stdout
        assert 'BEGIN CERTIFICATE' in saved
        manage('restart')
        persisted = deployment.compose('exec', '-T', 'autohttps', 'sh', '-c', "find /data -name '*.crt' -exec cat '{}' ';'", capture=True).stdout
        assert persisted == saved, 'Restart lost the managed certificate.'
        modules = deployment.compose('exec', '-T', 'autohttps', 'caddy', 'list-modules', capture=True).stdout
        for provider in ('cloudflare', 'alidns', 'tencentcloud', 'huaweicloud'):
            assert 'dns.providers.' + provider in modules
        print('Testing offline Caddy configuration validation for all DNS provider modules.', flush=True)
        fake = 'fixture-' + 'A' * 32
        for name in ('CF_API_TOKEN', 'ALIYUN_ACCESS_KEY_ID', 'ALIYUN_ACCESS_KEY_SECRET', 'TENCENTCLOUD_SECRET_ID', 'TENCENTCLOUD_SECRET_KEY', 'HUAWEICLOUD_ACCESS_KEY_ID', 'HUAWEICLOUD_SECRET_ACCESS_KEY'):
            target = acme / 'secrets' / name
            target.write_text(fake)
            target.chmod(0o600)
        for provider in ('cloudflare', 'alidns', 'tencentcloud', 'huaweicloud'):
            print('Validating provider', provider, flush=True)
            (acme / 'Caddyfile').write_text(caddyfile(settings | {'MEDIADOCK_ACME_METHOD': 'dns', 'MEDIADOCK_ACME_PROVIDER': provider}))
            if provider == 'cloudflare':
                token = acme / 'secrets/CF_API_TOKEN'
                invalid = 'fixture-invalid-format'
                token.write_text(invalid)
                result = deployment.compose('run', '--rm', '--no-deps', '-T', 'autohttps', 'validate',
                                            '--config', '/etc/mediadock/Caddyfile', '--adapter', 'caddyfile',
                                            capture=True, check=False, stderr=subprocess.STDOUT)
                assert result.returncode != 0 and 'DNS 配置验证失败' in result.stdout
                assert invalid not in result.stdout, 'Invalid DNS credential appeared in diagnostics.'
                token.write_text(fake)
            deployment.validate_configuration()
        (acme / 'Caddyfile').write_text(text)
        inspect = json.loads(subprocess.check_output(['docker', 'inspect', deployment.compose('ps', '-q', 'autohttps', capture=True).stdout.strip()], text=True))[0]
        assert fake not in json.dumps(inspect['Config']['Env'])
        assert fake not in deployment.compose('logs', '--no-color', 'autohttps', capture=True).stdout
        existing_website(deployment, directory, settings, tls_context)
    except Exception:
        subprocess.run(['docker', 'logs', '--tail', '60', container], check=False)
        raise
    finally:
        if old_trust is None:
            os.environ.pop('SSL_CERT_FILE', None)
        else:
            os.environ['SSL_CERT_FILE'] = old_trust
        # Keep the account and certificate volumes. Restore only deployment files.
        Snapshot.restore(hosted, snapshot.directory)
        deployment.load()
        try:
            manage('start')
        finally:
            snapshot.discard()
            subprocess.run(['docker', 'rm', '-f', container], check=False, stdout=subprocess.DEVNULL)
            temporary.cleanup()


def existing_website(deployment, directory, settings, tls_context):
    """Only the separate web server can answer Pebble's HTTP requests for this name."""
    print('Testing real HTTP-01 issuance and renewal through an independent existing website.', flush=True)
    hosted = deployment.hosted
    website = 'existing.mediadock.example.test'
    root = directory / 'original website'
    public = root / SUFFIX
    public.mkdir(parents=True)
    (root / 'index.html').write_text('original site')
    (public / 'original').write_text('keep')
    image = json.loads(deployment.compose('config', '--format', 'json', capture=True).stdout)['services']['mediadock']['image']
    subprocess.run(['docker', 'run', '-d', '--name', website, '--network', 'mediadock-hosted_default',
                    '--user', f'{os.getuid()}:{os.getgid()}', '--read-only', '--cap-drop', 'ALL',
                    '-v', f'{root}:/site:ro', '--entrypoint', 'python', image, '-m', 'http.server', '8080', '--directory', '/site'],
                   check=True, stdout=subprocess.DEVNULL)
    try:
        values = settings | {'MEDIADOCK_ORIGIN': f'https://{website}:18443', 'MEDIADOCK_ACME_METHOD': 'webroot'}
        save_automatic(hosted, values, root=root)
        save_settings(hosted / '.env', values)
        deployment.load()
        config = hosted / 'acme/Caddyfile'
        text = config.read_text().replace('  admin off', '  admin off\n  renew_interval 3s')
        config.write_text(text.replace('issuer acme {', 'issuer acme {\n      profile shortlived\n      dir https://mediadock-pebble.test:14000/dir\n      trusted_roots /etc/mediadock/pebble-server.pem'))
        assert not list((hosted / 'acme/secrets').iterdir())
        deployment.validate_configuration()
        deployment.launch()
        def current():
            with socket.create_connection(('127.0.0.1', 18443), timeout=5) as raw:
                with tls_context.wrap_socket(raw, server_hostname=website) as secure:
                    return secure.getpeercert(binary_form=True)
        first = current()
        for _ in range(70):
            time.sleep(1)
            if current() != first:
                break
        else:
            raise AssertionError('No automatic renewal through the independent site.')
        deployment.verify_local()
        logs = subprocess.check_output(['docker', 'logs', website], stderr=subprocess.STDOUT, text=True)
        paths = {line.split('GET ', 1)[1].split(' ', 1)[0] for line in logs.splitlines()
                 if 'GET /.well-known/acme-challenge/' in line and ' 200 ' in line}
        assert len(paths) >= 2, 'Expected two distinct challenges on the existing site.'
        assert (root / 'index.html').read_text() == 'original site'
        assert (public / 'original').read_text() == 'keep'
        assert sorted(p.name for p in public.iterdir()) == ['original']
        print('Existing site served two challenges. Trusted certificate renewed, original files preserved.', flush=True)
    finally:
        subprocess.run(['docker', 'rm', '-f', website], check=False, stdout=subprocess.DEVNULL)
