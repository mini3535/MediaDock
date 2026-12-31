"""No-token HTTPS deployment and safe reuse of an existing site's public challenge folder."""
from contextlib import redirect_stdout
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from deployment import cloudflare, webroot
from deployment.acme import secret
from deployment.cli import Deployment, main
from deployment.config import Cancelled, DeployError, read_settings, save_settings, wizard
from deployment.snapshots import Snapshot

HOST = 'media.example.test'


def report(http=False, tls=False):
    return {'active': [], 'tools': [], 'ports': {80: http, 443: tls, 18443: True, 18115: True}}


class AutomaticTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.hosted, self.site = directory / 'hosted', directory / 'public site'
        self.hosted.mkdir()
        self.site.mkdir()
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.detect = self.enterContext(patch('deployment.environment.detect', return_value=report()))
        self.enterContext(patch('deployment.acme.dns_hints'))
        self.enterContext(patch('deployment.webroot.candidates', return_value=[self.site]))
        self.getpass = self.enterContext(patch('deployment.acme.getpass.getpass', side_effect=AssertionError('unexpected token prompt')))

    def configure(self, answers=(), automatic=None, edit=None, available=lambda *args: None):
        with patch('builtins.input', side_effect=answers):
            values = wizard(self.hosted, available, edit, automatic=automatic)
        self.assertEqual(read_settings(self.hosted / '.env'), values)
        return values

    def overlay(self):
        return json.loads((self.hosted / 'compose.auto.yaml').read_text())['services']['autohttps']

    def test_no_menu_or_credentials_with_either_public_port(self):
        for port80, port443, method, number in ((True, True, 'both', 443), (True, False, 'http', 8443), (False, True, 'tls', 443)):
            with self.subTest(method=method), patch('deployment.webroot.probe', side_effect=AssertionError('unnecessary probe')):
                (self.hosted / '.env').unlink(missing_ok=True)
                self.detect.return_value = report(port80, port443)
                values = self.configure(automatic=HOST)
                self.assertEqual(values['MEDIADOCK_ACME_METHOD'], method)
                self.assertEqual(values['MEDIADOCK_ACME_PROVIDER'], 'none')
                self.assertEqual(values['MEDIADOCK_TLS_PORT'], str(number))
                text = (self.hosted / 'acme/Caddyfile').read_text()
                self.assertEqual('disable_http_challenge' in text, not port80)
                self.assertEqual('disable_tlsalpn_challenge' in text, not port443)
                self.assertEqual('0.0.0.0:80:8080' in self.overlay()['ports'], port80)
                self.assertNotIn('volumes', self.overlay())
        self.getpass.assert_not_called()

    def test_busy_default_prefers_another_proxy_compatible_port(self):
        checked = []
        self.detect.return_value = report(True, False)
        def busy(bind, number, service):
            checked.append(number)
            if number in (443, 8443, 2053):
                raise DeployError('occupied')
        values = self.configure(automatic=HOST, available=busy)
        self.assertEqual(values['MEDIADOCK_ORIGIN'], 'https://' + HOST + ':2083')
        self.assertEqual(values['MEDIADOCK_ACME_METHOD'], 'http')
        self.assertNotIn(8444, checked)
        self.assertEqual(self.overlay()['ports'], ['0.0.0.0:2083:8443', '0.0.0.0:80:8080'])

    def test_existing_nonstandard_port_survives_upgrade_and_gets_proxy_guidance(self):
        self.detect.return_value = report(True, False)
        before = self.configure(automatic=HOST + ':18443')
        self.output.truncate(0)
        self.output.seek(0)
        self.assertEqual(self.configure(automatic=HOST), before)
        self.assertIn('Cloudflare 橙云代理', self.output.getvalue())
        self.assertIn('仅 DNS', self.output.getvalue())
        self.getpass.assert_not_called()

    def test_all_proxy_ports_busy_falls_back_with_clear_guidance(self):
        self.detect.return_value = report(True, False)
        def busy(bind, number, service):
            if number in cloudflare.HTTPS_PORTS:
                raise DeployError('occupied')
        values = self.configure(automatic=HOST, available=busy)
        self.assertEqual(values['MEDIADOCK_TLS_PORT'], '8444')
        self.assertIn('仅 DNS', self.output.getvalue())
        self.assertEqual(values['MEDIADOCK_ACME_METHOD'], 'http')

    def test_quick_custom_port_and_busy_port_suggestion(self):
        self.detect.return_value = report(True, True)
        def busy(bind, number, service):
            if number == 19443:
                raise DeployError('occupied')
        values = self.configure(automatic=HOST + ':19443', available=busy)
        self.assertEqual(values['MEDIADOCK_ORIGIN'], 'https://' + HOST + ':19444')
        self.assertEqual(values['MEDIADOCK_ACME_METHOD'], 'http')
        self.assertIn('19443 不可用', self.output.getvalue())
        values = self.configure(automatic=HOST)
        self.assertEqual(values['MEDIADOCK_TLS_PORT'], '19444')

    def test_quick_install_with_existing_website_uses_only_challenge_mount(self):
        with patch('deployment.webroot.served', return_value=True):
            values = self.configure(automatic=HOST)
        self.assertEqual(values['MEDIADOCK_ORIGIN'], 'https://' + HOST + ':8443')
        self.assertEqual(values['MEDIADOCK_ACME_METHOD'], 'webroot')
        self.assertEqual(values['MEDIADOCK_ACME_PROVIDER'], 'none')
        self.assertEqual(self.overlay()['ports'], ['0.0.0.0:8443:8443'])
        self.assertEqual(self.overlay()['volumes'], [{'type': 'bind', 'target': webroot.MOUNT,
                         'source': str(self.site / webroot.SUFFIX), 'bind': {'create_host_path': False}}])
        self.assertFalse(list((self.site / webroot.SUFFIX).iterdir()))
        self.assertFalse(list((self.hosted / 'acme/secrets').iterdir()))
        self.assertEqual(webroot.previous_root(self.hosted), self.site)
        caddy = (self.hosted / 'acme/Caddyfile').read_text()
        self.assertIn(f'storage mediadock_webroot {HOST} {webroot.MOUNT}', caddy)
        self.assertNotIn('disable_http_challenge', caddy)
        self.assertIn('disable_tlsalpn_challenge', caddy)
        self.assertNotIn(str(self.site), caddy)
        with patch('deployment.webroot.discover', side_effect=AssertionError('port change should not reprobe')):
            changed = self.configure(['20443'], edit='port')
        self.assertEqual(changed['MEDIADOCK_TLS_PORT'], '20443')
        self.assertEqual(webroot.previous_root(self.hosted), self.site)
        with patch('deployment.webroot.served', return_value=True) as served:
            self.configure(['other.example.test'], edit='domain')
        self.assertEqual(served.call_args.args[0], 'other.example.test')
        deployment = Deployment(self.hosted)
        deployment.load()
        with patch.object(deployment, 'firewall_port') as firewall:
            deployment.firewall()
        firewall.assert_called_once_with('20443')

    def test_screenshot_empty_or_zero_secret_returns_with_domain_and_port(self):
        self.detect.return_value = report(True, False)
        with patch('sys.stdin.isatty', return_value=True):
            for answer in ('0', ''):
                self.getpass.side_effect = [answer]
                settings = self.configure(['3', '', HOST, 'p', '21443', 'v', '3', '', '1', ''])
                self.assertEqual(settings['MEDIADOCK_ORIGIN'], 'https://' + HOST + ':21443')
                self.assertEqual(settings['MEDIADOCK_ACME_METHOD'], 'http')
                self.assertFalse(list((self.hosted / 'acme/secrets').iterdir()))
        self.assertIn('已保留', self.output.getvalue())
        self.assertIn('输入 0 返回', self.getpass.call_args.args[0])

    def test_unsaved_half_of_dns_pair_is_discarded(self):
        self.getpass.side_effect = ['partial-private-value', '']
        with patch('sys.stdin.isatty', return_value=True), patch('deployment.webroot.served', return_value=True):
            values = self.configure(['3', '', HOST, 'v', '3', '', '2', ''])
        self.assertEqual(values['MEDIADOCK_ACME_METHOD'], 'webroot')
        self.assertNotIn('partial-private-value', self.output.getvalue())
        self.assertFalse(list((self.hosted / 'acme/secrets').iterdir()))

    def test_no_site_never_assumes_dns_and_allows_inline_domain_correction(self):
        with patch('deployment.webroot.served', side_effect=[False, True]):
            values = self.configure(['3', '', HOST, 'p', '23443', '', '0', 'd', 'fixed.example.test', ''])
        self.assertEqual(values['MEDIADOCK_ORIGIN'], 'https://fixed.example.test:23443')
        self.assertIn('单独放行网页端口无法完成验证', self.output.getvalue())
        self.assertNotIn('Cloudflare API Token', self.output.getvalue())

    def test_no_site_can_select_proxy_keep_hostname_or_enter_custom_root(self):
        with patch('deployment.webroot.served', return_value=False):
            values = self.configure(['2', ''], automatic=HOST)
        self.assertEqual(values['MEDIADOCK_MODE'], 'proxy')
        self.assertEqual(values['MEDIADOCK_ORIGIN'], 'https://' + HOST)
        with patch('deployment.webroot.served', side_effect=[False, True]):
            values = self.configure(['5', str(self.site)], automatic=HOST + ':19443')
        self.assertEqual(values['MEDIADOCK_ACME_METHOD'], 'webroot')
        self.assertEqual(values['MEDIADOCK_ORIGIN'], 'https://' + HOST + ':19443')

    def test_failed_quick_check_can_cancel_without_changing_active_installation(self):
        self.detect.return_value = report(True, True)
        old = self.configure(automatic=HOST)
        self.detect.return_value = report()
        config = (self.hosted / 'acme/Caddyfile').read_bytes()
        with patch('deployment.webroot.served', return_value=False), self.assertRaises(Cancelled):
            self.configure(['0', '0'], automatic='other.example.test:19443')
        self.assertEqual(old, read_settings(self.hosted / '.env'))
        self.assertEqual(config, (self.hosted / 'acme/Caddyfile').read_bytes())
        self.assertFalse((self.site / '.well-known').exists())

    def test_offer_direct_443_if_custom_port_has_no_challenge_route(self):
        self.detect.return_value = report(False, True)
        with patch('deployment.webroot.served', return_value=False):
            values = self.configure(['6', ''], automatic=HOST + ':20443')
        self.assertEqual(values['MEDIADOCK_ORIGIN'], 'https://' + HOST)
        self.assertEqual(values['MEDIADOCK_ACME_METHOD'], 'tls')

    def test_retry_after_80_frees_keeps_nonstandard_port(self):
        self.detect.side_effect = [report(), report(True, True)]
        with patch('deployment.webroot.served', return_value=False):
            values = self.configure(['1', ''], automatic=HOST + ':20443')
        self.assertEqual(values['MEDIADOCK_TLS_PORT'], '20443')
        self.assertEqual(values['MEDIADOCK_ACME_METHOD'], 'http')

    def test_switch_to_dns_requires_explicit_choice_and_saved_token_is_reusable(self):
        self.getpass.side_effect = ['test-credential']
        with patch('deployment.webroot.served', return_value=False), patch('sys.stdin.isatty', return_value=True):
            values = self.configure(['4', '1'], automatic=HOST)
        self.assertEqual(values['MEDIADOCK_ACME_PROVIDER'], 'cloudflare')
        self.assertIn(cloudflare.token_url(HOST), self.output.getvalue())
        self.output.truncate(0)
        self.output.seek(0)
        self.assertEqual(self.configure(automatic=HOST), values)
        self.assertNotIn('dash.cloudflare.com', self.output.getvalue())
        self.getpass.assert_called_once()
        self.assertNotIn('test-credential', self.output.getvalue())
        with patch('deployment.webroot.served', return_value=True):
            other = self.configure(automatic='other.example.test')
        self.assertEqual(other['MEDIADOCK_ACME_METHOD'], 'webroot')
        self.assertEqual(list((self.hosted / 'acme/secrets').iterdir()), [])

    def test_cloudflare_template_requests_only_certificate_permissions(self):
        self.getpass.side_effect = ['private-test-token']
        with patch('deployment.webroot.served', return_value=False), patch('sys.stdin.isatty', return_value=True):
            self.configure(['4', '1'], automatic=HOST)
        output = self.output.getvalue()
        link = next(line for line in output.splitlines() if line.startswith('https://dash.cloudflare.com/'))
        target = urlsplit(link)
        query = parse_qs(target.query)
        self.assertEqual(target.netloc, 'dash.cloudflare.com')
        self.assertEqual(query['to'], ['/:account/api-tokens'])
        self.assertEqual(json.loads(query['permissionGroupKeys'][0]), [
            {'key': 'zone', 'type': 'read'}, {'key': 'dns', 'type': 'edit'}])
        self.assertIn(HOST, query['name'][0])
        self.assertNotIn('zoneId', query)
        self.assertNotIn('accountId', query)
        self.assertIn('将区域资源限定为', output)
        self.assertNotIn('private-test-token', output)

    def test_old_webroot_mount_is_removed_on_switch_and_restorable(self):
        with patch('deployment.webroot.served', return_value=True):
            self.configure(automatic=HOST)
        snapshot = Snapshot(self.hosted)
        self.detect.return_value = report(True, True)
        self.configure(automatic=HOST)
        self.assertNotIn('volumes', self.overlay())
        Snapshot.restore(self.hosted, snapshot.directory)
        self.assertEqual(webroot.previous_root(self.hosted), self.site)
        snapshot.discard()

    def test_quick_arguments_reject_ip_bad_host_or_port(self):
        for invalid in ('127.0.0.1', 'https://media.example.test', HOST + ':80', HOST + ':0', HOST + ':65536', HOST + '/admin'):
            with self.subTest(invalid=invalid), self.assertRaises(DeployError):
                self.configure(automatic=invalid)
        self.assertFalse((self.hosted / '.env').exists())

    def test_quick_deployment_uses_normal_backup_and_rollback_path(self):
        deployment = Mock(spec=Deployment)
        for args in (['install', '--https', HOST], ['https', HOST]):
            with patch('deployment.cli.Deployment', return_value=deployment), patch('sys.argv', ['manage.py', *args]):
                main()
                deployment.apply_configuration.assert_called_with(install=True, automatic=HOST)
        self.assertEqual(deployment.apply_configuration.call_count, 2)

    def test_malformed_secret_retries_without_disclosing_input(self):
        self.getpass.side_effect = ['bad input', '0']
        with patch('sys.stdin.isatty', return_value=True), self.assertRaises(Cancelled):
            secret('test')
        self.assertNotIn('bad input', self.output.getvalue())

    def test_invalid_method_combinations_are_rejected(self):
        self.detect.return_value = report(True, True)
        valid = self.configure(automatic=HOST)
        for method, number in [('both', '18443'), ('webroot', '80')]:
            with self.subTest(method=method), self.assertRaises(DeployError):
                save_settings(self.hosted / '.env', valid | {'MEDIADOCK_ACME_METHOD': method,
                              'MEDIADOCK_TLS_PORT': number, 'MEDIADOCK_ORIGIN': f'https://{HOST}:{number}'})


class WebrootTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.site = self.root / 'site'
        self.site.mkdir()
        self.directory = self.site / webroot.SUFFIX

    def test_local_probe_reads_exact_content_with_host_and_cleans_up(self):
        hosts = []
        class Handler(SimpleHTTPRequestHandler):
            def log_message(self, *args):
                hosts.append(self.headers.get('Host'))
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=str(self.site)))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        Thread(target=server.serve_forever, daemon=True).start()
        served = webroot.served
        wrong = self.root / 'unused'
        wrong.mkdir()
        (self.site / 'index.html').write_text('existing site')
        old = os.umask(0o077)
        try:
            with patch('deployment.webroot.served', side_effect=lambda *args: served(*args, port=server.server_port)):
                self.assertFalse(webroot.probe(wrong, HOST))
                self.assertTrue(webroot.probe(self.site, HOST))
        finally:
            os.umask(old)
        self.assertEqual(set(hosts), {HOST})
        self.assertEqual((self.site / 'index.html').read_text(), 'existing site')
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o755)
        self.assertEqual(list(self.directory.iterdir()), [])
        self.assertEqual(list(wrong.iterdir()), [])

    def test_wrong_body_and_offsite_redirect_never_qualify(self):
        with patch('deployment.webroot.http.client.HTTPConnection') as connection:
            result = connection.return_value.getresponse.return_value
            result.status = 200
            result.read.return_value = b'generic index'
            self.assertFalse(webroot.served(HOST, 'test', b'expected'))
            result.status = 302
            result.getheader.return_value = 'https://someone-else.example.test/.well-known/acme-challenge/test'
            self.assertFalse(webroot.served(HOST, 'test', b'expected'))
            self.assertEqual(connection.call_count, 2)

    def test_never_follows_a_challenge_symlink_or_clobbers_existing_file(self):
        other = self.root / 'private'
        other.mkdir()
        self.directory.parent.symlink_to(other, target_is_directory=True)
        self.assertFalse(webroot.probe(self.site, HOST))
        self.assertEqual(list(other.iterdir()), [])
        self.directory.parent.unlink()
        self.directory.mkdir(parents=True)
        keep = self.directory / 'existing'
        keep.write_text('keep')
        with patch('deployment.webroot.secrets.token_urlsafe', return_value='existing'):
            self.assertFalse(webroot.probe(self.site, HOST))
        self.assertEqual(keep.read_text(), 'keep')
        for bad in (Path('/'), Path('relative'), self.root / '$HOME'):
            self.assertFalse(webroot.valid_root(bad))

    def test_nginx_root_discovery_uses_only_matching_domain_and_literal_directories(self):
        def exists(path):
            return str(path) == '/etc/nginx/conf.d/media.example.test.conf'
        config = 'server { server_name media.example.test; root /opt/static/site; # root /ignored;\n root /$var; }'
        with patch.object(Path, 'is_file', exists), patch.object(Path, 'stat', return_value=Mock(st_size=200)), \
                patch.object(Path, 'read_text', return_value=config) as read:
            self.assertEqual(list(webroot.nginx_roots(HOST)), [Path('/opt/static/site')])
            read.return_value = config.replace(HOST, 'different.example.test')
            self.assertEqual(list(webroot.nginx_roots(HOST)), [])

    def test_only_public_directory_of_http_container_is_considered(self):
        responses = [subprocess.CompletedProcess([], 0, '123|nginx:alpine|0.0.0.0:80->8080/tcp\n456|unrelated|0.0.0.0:80->80/tcp\n789|nginx|0.0.0.0:88->80/tcp\n'),
                     subprocess.CompletedProcess([], 0, json.dumps([
                         {'Type':'bind','Source':str(self.site),'Destination':'/usr/share/nginx/html'},
                         {'Type':'bind','Source':'/private','Destination':'/etc/ssl'},
                         {'Type':'volume','Source':'/volume','Destination':'/var/www/html'}]))]
        with patch('deployment.webroot.subprocess.run', side_effect=responses) as docker:
            self.assertEqual(list(webroot.container_roots()), [self.site])
        self.assertIn('123', docker.call_args.args[0])
        self.assertNotIn('456', docker.call_args.args[0])
        self.assertNotIn('789', docker.call_args.args[0])
        self.assertIn('{{json .Mounts}}', docker.call_args.args[0])
