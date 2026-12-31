"""Access wizard, automatic HTTPS, certificates, proxy examples and configuration rollback."""
from contextlib import ExitStack, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from deployment.acme import caddyfile, domain
from deployment.certificates import inspect_certificate
from deployment.cli import Deployment
from deployment.config import Cancelled, DeployError, read_settings, save_settings, wizard
from deployment.environment import detect, show
from deployment.proxy import generate
from deployment.snapshots import Snapshot
from test_manage import values

REPORT = {'tools': [], 'active': [], 'ports': {80: True, 443: True, 18115: True, 18443: True}}


class AccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cert_directory = TemporaryDirectory()
        cls.addClassCleanup(cls.cert_directory.cleanup)
        cls.certificate, cls.key = (Path(cls.cert_directory.name) / name for name in ('cert.pem', 'key.pem'))
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2',
                        '-subj', '/CN=media.example.test', '-addext', 'subjectAltName=DNS:media.example.test,IP:127.0.0.1',
                        '-keyout', str(cls.key), '-out', str(cls.certificate)], check=True, capture_output=True)

    def setUp(self):
        self.hosted = Path(self.enterContext(TemporaryDirectory()))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch('deployment.environment.detect', return_value=REPORT))
        self.enterContext(patch('deployment.acme.dns_hints'))

    def wizard(self, answers, available=lambda *args: None):
        with patch('builtins.input', side_effect=answers):
            return wizard(self.hosted, available)

    def deployment(self):
        save_settings(self.hosted / '.env', values())
        result = Deployment(self.hosted)
        result.load()
        return result

    def application_mocks(self, deployment):
        stack = ExitStack()
        self.addCleanup(stack.close)
        return {name: stack.enter_context(patch.object(deployment, name)) for name in
                ('acquire', 'validate_configuration', 'launch', 'runtime_dns', 'firewall', 'info', 'proxy_check', 'existing')}

    def test_cancel_before_configuration_changes(self):
        with self.assertRaises(Cancelled):
            self.wizard(['0'])
        self.assertFalse((self.hosted / '.env').exists())

    def test_http_defaults_to_loopback_without_public_confirmation(self):
        settings = self.wizard(['1', '', ''])
        self.assertEqual(settings['MEDIADOCK_BIND'], '127.0.0.1')
        self.assertEqual(settings['MEDIADOCK_ORIGIN'], 'http://127.0.0.1:18115')
        self.assertIn('仅监听本机', self.output.getvalue())

    def test_http_public_requires_literal_confirmation_and_retries(self):
        settings = self.wizard(['1', '3', '203.0.113.10', '', 'y', 'HTTP'])
        self.assertEqual(settings['MEDIADOCK_BIND'], '0.0.0.0')
        self.assertIn('请选择 HTTP', self.output.getvalue())

    def test_http_confirmation_can_cancel_without_saving(self):
        with self.assertRaises(Cancelled):
            self.wizard(['1', '3', '203.0.113.10', '', '0'])
        self.assertFalse((self.hosted / '.env').exists())

    def test_http_accepts_explicit_lan_interface(self):
        with patch('deployment.config.check_port'):
            settings = self.wizard(['1', '2', '192.168.1.20', '', 'HTTP'])
        self.assertEqual(settings['MEDIADOCK_BIND'], '192.168.1.20')
        self.assertEqual(read_settings(self.hosted / '.env'), settings)

    def test_automatic_http_validation_supports_custom_https_port(self):
        settings = self.wizard(['3', '', 'media.example.test', 'p', '18443', ''])
        self.assertEqual(settings['MEDIADOCK_ORIGIN'], 'https://media.example.test:18443')
        self.assertEqual(settings['MEDIADOCK_ACME_METHOD'], 'http')
        overlay = json.loads((self.hosted / 'compose.auto.yaml').read_text())
        self.assertEqual(overlay['services']['autohttps']['ports'], ['0.0.0.0:18443:8443', '0.0.0.0:80:8080'])
        text = (self.hosted / 'acme/Caddyfile').read_text()
        self.assertIn('disable_tlsalpn_challenge', text)
        self.assertNotIn('disable_http_challenge', text)
        self.assertIn('persist_config off', text)
        self.assertEqual(read_settings(self.hosted / '.env'), settings)

    def test_automatic_tls_validation_requires_443(self):
        settings = self.wizard(['3', '', 'media.example.test', 'v', '2', 'p', ''])
        self.assertEqual(settings['MEDIADOCK_TLS_PORT'], '443')
        self.assertIn('必须使用公网端口 443', self.output.getvalue())
        self.assertNotIn('80:8080', (self.hosted / 'compose.auto.yaml').read_text())
        self.assertIn('disable_http_challenge', (self.hosted / 'acme/Caddyfile').read_text())

    def test_all_dns_providers_keep_credentials_out_of_config_and_output(self):
        for provider, expected in (('1', 'cloudflare'), ('2', 'alidns'), ('3', 'tencentcloud'), ('4', 'huaweicloud')):
            with self.subTest(provider=provider), patch('deployment.acme.secret', return_value='private-test-api-credential'):
                settings = self.wizard(['3', '', 'media.example.test', 'v', '3', 'p', '18443', '', provider])
                self.assertEqual(settings['MEDIADOCK_ACME_PROVIDER'], expected)
                self.assertNotIn('80:8080', (self.hosted / 'compose.auto.yaml').read_text())
                for name in ('.env', 'compose.auto.yaml', 'acme/Caddyfile'):
                    self.assertNotIn('private-test-api-credential', (self.hosted / name).read_text())
                self.assertNotIn('private-test-api-credential', self.output.getvalue())
                for secret in (self.hosted / 'acme/secrets').iterdir():
                    self.assertEqual(secret.read_text(), 'private-test-api-credential')
                    self.assertEqual(secret.stat().st_mode & 0o777, 0o600)
                self.assertIn('dns ' + expected, (self.hosted / 'acme/Caddyfile').read_text())

    def test_dns_credentials_require_a_real_terminal(self):
        with patch('sys.stdin.isatty', return_value=False), self.assertRaisesRegex(DeployError, '隐藏输入'):
            self.wizard(['3', '', 'media.example.test', 'v', '3', 'p', '18443', '', '1'])
        self.assertFalse((self.hosted / '.env').exists())

    def test_certificate_domain_expiry_and_key_pair_checks(self):
        metadata = inspect_certificate(self.certificate, 'media.example.test', self.key)
        self.assertGreaterEqual(metadata['days'], 1)
        inspect_certificate(self.certificate, '127.0.0.1')
        for hostname in ('wrong.example.test', '127.0.0.2'):
            with self.assertRaisesRegex(DeployError, '未覆盖'):
                inspect_certificate(self.certificate, hostname)
        wrong_key = self.hosted / 'invalid.key'
        wrong_key.write_text('not-a-private-key')
        with self.assertRaisesRegex(DeployError, '不匹配'):
            inspect_certificate(self.certificate, 'media.example.test', wrong_key)
        expired = subprocess.CompletedProcess([], 0, 'notBefore=Jan  1 00:00:00 2020 GMT\nnotAfter=Jan  1 00:00:00 2021 GMT\nDNS:media.example.test\n')
        with patch('deployment.certificates.subprocess.run', return_value=expired), self.assertRaisesRegex(DeployError, '已过期'):
            inspect_certificate(self.certificate)

    def test_manual_certificate_is_checked_before_configuration_saved(self):
        settings = self.wizard(['3', '2', '127.0.0.1', '', str(self.certificate), str(self.key)])
        self.assertEqual(settings['MEDIADOCK_MODE'], 'tls')
        sources = json.loads((self.hosted / 'tls/sources.json').read_text())
        self.assertEqual(sources['certificate'], str(self.certificate))
        self.assertEqual((self.hosted / 'tls/key.pem').stat().st_mode & 0o777, 0o600)

    def test_generated_proxy_examples_preserve_custom_port_and_host(self):
        settings = values('proxy', 'media.example.test', 19443)
        directory = generate(self.hosted, settings)
        nginx = (directory / 'nginx.conf.example').read_text()
        self.assertIn('listen 19443 ssl', nginx)
        self.assertIn('proxy_set_header Host $http_host', nginx)
        self.assertIn('http://127.0.0.1:19443', nginx)
        self.assertIn('mediadock:18115', (directory / 'nginx.docker.conf.example').read_text())
        self.assertIn('https://media.example.test:19443', (directory / 'Caddyfile.example').read_text())
        self.assertIn('宝塔', (directory / 'README.txt').read_text())

    def test_unsafe_automatic_domains_rejected(self):
        for text in ('127.0.0.1', 'localhost', 'a.local', '*.example.com', 'x.example.com\nadmin off'):
            with self.subTest(text=text), self.assertRaises(DeployError):
                domain(text)

    def test_acme_settings_reject_invalid_combinations(self):
        settings = values('tls', 'media.example.test', 18443) | {'MEDIADOCK_MODE': 'auto', 'MEDIADOCK_ACME_METHOD': 'dns', 'MEDIADOCK_ACME_PROVIDER': 'cloudflare'}
        for invalid in ({'MEDIADOCK_ACME_METHOD': 'unknown'}, {'MEDIADOCK_ACME_PROVIDER': 'other'}, {'MEDIADOCK_ACME_METHOD': 'tls'}):
            with self.subTest(invalid=invalid), self.assertRaises(DeployError):
                save_settings(self.hosted / '.env', settings | invalid)

    def test_environment_recommends_existing_proxy_without_mutations(self):
        self.assertEqual(show(REPORT | {'active': ['nginx']}), '2')
        self.assertEqual(show(REPORT), '3')
        self.assertEqual(show(REPORT | {'ports': {80: False, 443: False}}), '3')
        self.assertIn('DNS 验证', self.output.getvalue())

    def test_detection_excludes_own_https_and_includes_external_containers(self):
        output = 'mediadock-hosted|caddy:alpine my-tls\n|nginx:latest web\nproxy|traefik:latest reverse-proxy\n'
        with patch('deployment.environment.subprocess.run', return_value=subprocess.CompletedProcess([], 0, stdout=output)), \
                patch('pathlib.Path.glob', return_value=[]):
            report = detect(lambda *args: None)
        self.assertEqual(report['active'], ['nginx 容器', 'traefik 容器'])

    def test_http_access_check_does_not_attempt_tls(self):
        deployment = self.deployment()
        with patch.object(deployment, 'verify_local') as verify, patch('deployment.cli.http.client.HTTPSConnection') as https:
            deployment.proxy_check()
        verify.assert_called_once_with()
        https.assert_not_called()

    def test_cancel_preserves_live_mount_and_returns_to_main_menu(self):
        from deployment.cli import main
        deployment = self.deployment()
        with patch('deployment.cli.Deployment', return_value=deployment), patch('sys.argv', ['manage.py']), \
                patch.object(deployment, 'runtime'), patch.object(deployment, 'existing'), \
                patch.object(deployment, 'compose'), patch.object(Snapshot, 'restore') as restore, \
                patch('builtins.input', side_effect=['7', '1', '0', '0', '0']):
            main()
        restore.assert_not_called()
        self.assertEqual(self.output.getvalue().count('1 查看状态'), 2)
        self.assertFalse(list((self.hosted / 'state/configuration').glob('transaction-*')))

    def test_sync_skips_stopped_services_and_reloads_only_tls_when_running(self):
        self.wizard(['3', '2', '127.0.0.1', '', str(self.certificate), str(self.key)])
        deployment = Deployment(self.hosted)
        deployment.load()
        target = self.hosted / 'tls/cert.pem'
        target.write_bytes(target.read_bytes() + b'\n')
        with patch.object(deployment, 'compose', return_value=subprocess.CompletedProcess([], 0, stdout='')) as compose:
            deployment.sync_certificate()
            self.assertEqual(compose.call_count, 1)
        with patch.object(deployment, 'compose', return_value=subprocess.CompletedProcess([], 0, stdout='tls\n')) as compose, \
                patch.object(deployment, 'wait_for_page') as verify:
            deployment.sync_certificate()
            self.assertEqual(compose.call_args.args, ('exec', '-T', 'tls', 'caddy', 'reload', '--force', '--config', '/etc/caddy/Caddyfile', '--adapter', 'caddyfile'))
            verify.assert_called_once_with()
        self.assertEqual(target.read_bytes(), self.certificate.read_bytes())

    def test_sync_rechecks_restored_certificate_if_new_listener_fails(self):
        self.wizard(['3', '2', '127.0.0.1', '', str(self.certificate), str(self.key)])
        deployment = Deployment(self.hosted)
        deployment.load()
        target = self.hosted / 'tls/cert.pem'
        previous = target.read_bytes() + b'\n'
        target.write_bytes(previous)
        with patch.object(deployment, 'compose', return_value=subprocess.CompletedProcess([], 0, stdout='tls\n')), \
                patch.object(deployment, 'wait_for_page', side_effect=[DeployError('load failed'), None]) as verify:
            with self.assertRaisesRegex(DeployError, 'load failed'):
                deployment.sync_certificate()
        self.assertEqual(verify.call_count, 2)
        self.assertEqual(target.read_bytes(), previous)

    def test_snapshot_restores_certificates_secrets_and_env(self):
        self.deployment()
        (self.hosted / 'acme/secrets').mkdir(parents=True)
        (self.hosted / 'acme/secrets/token').write_text('private')
        snapshot = Snapshot(self.hosted)
        (self.hosted / 'acme/secrets/token').write_text('changed')
        (self.hosted / 'tls').mkdir()
        (self.hosted / 'tls/key.pem').write_text('new')
        Snapshot.restore(self.hosted, snapshot.directory)
        self.assertEqual((self.hosted / 'acme/secrets/token').read_text(), 'private')
        self.assertEqual((self.hosted / 'acme/secrets/token').stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.hosted / 'tls').exists())
        snapshot.discard()

    def test_failed_launch_restores_previous_configuration_and_restarts_it(self):
        deployment = self.deployment()
        mocks = self.application_mocks(deployment)
        def candidate():
            save_settings(deployment.settings, values('proxy', 'media.example.test', 19443))
        mocks['launch'].side_effect = [DeployError('new launch failed'), None]
        with patch.object(deployment, 'configure', side_effect=candidate), patch.object(deployment, 'compose'):
            with self.assertRaisesRegex(DeployError, 'new launch failed'):
                deployment.apply_configuration()
        self.assertEqual(read_settings(deployment.settings), values())
        self.assertEqual(mocks['launch'].call_count, 2)
        self.assertFalse((self.hosted / 'proxy').exists())

    def test_failure_before_launch_keeps_running_services_untouched(self):
        deployment = self.deployment()
        mocks = self.application_mocks(deployment)
        mocks['acquire'].side_effect = DeployError('pull failed')
        with patch.object(deployment, 'configure', side_effect=lambda: save_settings(deployment.settings, values('proxy', 'media.example.test', 19443))):
            with self.assertRaisesRegex(DeployError, 'pull failed'):
                deployment.apply_configuration()
        mocks['launch'].assert_not_called()
        self.assertEqual(read_settings(deployment.settings), values())

    def test_successful_change_and_manual_restore_swap_complete_snapshots(self):
        deployment = self.deployment()
        self.application_mocks(deployment)
        new = values('proxy', 'media.example.test', 19443)
        with patch.object(deployment, 'configure', side_effect=lambda: save_settings(deployment.settings, new)):
            deployment.apply_configuration()
        self.assertEqual(read_settings(deployment.settings), new)
        deployment.apply_configuration(restore=True)
        self.assertEqual(read_settings(deployment.settings), values())
        self.assertEqual(read_settings(self.hosted / 'state/configuration/previous/.env'), new)

    def test_first_install_failure_retains_complete_config_for_retry(self):
        deployment = Deployment(self.hosted)
        mocks = self.application_mocks(deployment)
        mocks['launch'].side_effect = DeployError('first start failed')
        with patch.object(deployment, 'configure', side_effect=lambda: save_settings(deployment.settings, values())):
            with self.assertRaisesRegex(DeployError, 'first start failed'):
                deployment.apply_configuration()
        self.assertEqual(read_settings(deployment.settings), values())
        self.assertFalse((self.hosted / 'state/configuration/previous').exists())

    def test_missing_restore_snapshot_is_reported_without_changes(self):
        deployment = self.deployment()
        with self.assertRaisesRegex(DeployError, '未找到'):
            deployment.apply_configuration(restore=True)
        self.assertEqual(read_settings(deployment.settings), values())

    def test_unchanged_certificate_does_not_restart_service(self):
        self.wizard(['3', '2', '127.0.0.1', '', str(self.certificate), str(self.key)])
        deployment = Deployment(self.hosted)
        deployment.load()
        with patch.object(deployment, 'compose') as compose:
            deployment.sync_certificate()
        compose.assert_not_called()
        self.assertIn('无需重载', self.output.getvalue())

    def test_timer_quotes_paths_and_does_not_contain_credentials(self):
        from deployment.timers import units
        result = units(self.hosted / 'path with space % $name')
        service = result['mediadock-cert-sync.service']
        self.assertIn('%%', service)
        self.assertIn('$$name', service)
        self.assertIn('ExecStart=/bin/sh "', service)
        self.assertIn(' cert-check', service)
        self.assertIn('OnUnitActiveSec=1h', result['mediadock-cert-sync.timer'])

    def test_configuration_operations_are_serialized(self):
        import fcntl
        deployment = self.deployment()
        directory = self.hosted / 'state'
        directory.mkdir()
        with (directory / 'configuration.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(DeployError, '另一个部署配置操作'):
                deployment.apply_configuration()
        self.assertEqual(read_settings(deployment.settings), values())

    def test_rollback_restart_failure_preserves_recovery_backup(self):
        deployment = self.deployment()
        mocks = self.application_mocks(deployment)
        mocks['launch'].side_effect = DeployError('Docker unavailable')
        with patch.object(deployment, 'configure', side_effect=lambda: save_settings(deployment.settings, values('proxy', 'media.example.test', 19443))), patch.object(deployment, 'compose'):
            with self.assertRaisesRegex(DeployError, '原配置文件已恢复'):
                deployment.apply_configuration()
        self.assertEqual(read_settings(deployment.settings), values())
        backups = list((self.hosted / 'state/configuration').glob('transaction-*'))
        self.assertEqual(len(backups), 1)
        self.assertTrue((backups[0] / '.env').is_file())

    def test_low_port_probe_uses_read_only_checks_for_docker_users(self):
        import errno
        from deployment.config import check_port
        process = subprocess.CompletedProcess([], 0, stdout='')
        with patch('deployment.config.socket.socket') as socket_class, patch('pathlib.Path.read_text', return_value='header\n'), patch('deployment.config.subprocess.run', return_value=process) as docker:
            socket_class.return_value.__enter__.return_value.bind.side_effect = PermissionError(errno.EACCES, 'permission')
            check_port('0.0.0.0', 80)
            self.assertEqual(docker.call_args.args[0], ['docker', 'ps', '--format', '{{.Ports}}'])
        process = subprocess.CompletedProcess([], 0, stdout='0.0.0.0:80->8080/tcp')
        with patch('deployment.config.socket.socket') as socket_class, patch('pathlib.Path.read_text', return_value='header\n'), patch('deployment.config.subprocess.run', return_value=process):
            socket_class.return_value.__enter__.return_value.bind.side_effect = PermissionError(errno.EACCES, 'permission')
            with self.assertRaisesRegex(DeployError, '端口 80 无法绑定'):
                check_port('0.0.0.0', 80)

    def test_own_https_port_can_be_reused_when_switching_modes(self):
        deployment = self.deployment()
        container = {'Config': {'Labels': {'com.docker.compose.service': 'tls'}},
                     'NetworkSettings': {'Ports': {'8443/tcp': [{'HostPort': '18443'}]}}}
        with patch.object(deployment, 'existing', return_value=[container]), patch('deployment.cli.check_port') as probe:
            deployment.available('0.0.0.0', 18443, 'autohttps')
        probe.assert_not_called()

    def test_restore_checks_installation_ownership_before_changing_files(self):
        deployment = self.deployment()
        Snapshot(self.hosted).commit()
        original = deployment.settings.read_bytes()
        with patch.object(deployment, 'existing', side_effect=DeployError('different installation')):
            with self.assertRaisesRegex(DeployError, 'different installation'):
                deployment.apply_configuration(restore=True)
        self.assertEqual(deployment.settings.read_bytes(), original)
        self.assertEqual(list((self.hosted / 'state/configuration').glob('transaction-*')), [])

    def test_launch_recreates_https_listeners_to_load_changed_files(self):
        deployment = self.deployment()
        with patch.object(deployment, 'compose') as compose, patch.object(deployment, 'verify_local'):
            compose.return_value.returncode = 0
            deployment.launch()
        self.assertEqual(compose.call_args_list[0].args,
                         ('--profile', 'tls', '--profile', 'auto', 'rm', '-sf', 'tls', 'autohttps'))
        self.assertEqual(compose.call_args_list[1].args[:3], ('up', '-d', '--no-build'))

    def test_http_local_check_uses_selected_lan_interface(self):
        deployment = self.deployment()
        deployment.values['MEDIADOCK_BIND'] = '192.168.1.20'
        with patch('deployment.cli.build_opener') as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'MediaDock'
            deployment.verify_local()
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url, 'http://192.168.1.20:18115')

    def test_certificate_validation_respects_each_image_entrypoint(self):
        deployment = self.deployment()
        for mode, service, command in (('tls', 'tls', ('caddy', 'validate')),
                                        ('auto', 'autohttps', ('validate',))):
            deployment.values['MEDIADOCK_MODE'] = mode
            with patch.object(deployment, 'compose') as compose:
                deployment.validate_configuration()
            self.assertEqual(compose.call_args.args[:5 + len(command)],
                             ('run', '--rm', '--no-deps', '-T', service, *command))

    def test_access_menu_remains_available_after_cancel(self):
        deployment = self.deployment()
        with patch.object(deployment, 'info'), patch.object(deployment, 'compose'), \
                patch.object(deployment, 'certificate_status'), \
                patch.object(deployment, 'apply_configuration', side_effect=Cancelled('cancelled')) as configure, \
                patch('deployment.cli.ask', side_effect=['invalid', '1', '0']):
            deployment.access()
        configure.assert_called_once_with()
        self.assertIn('请选择菜单中的数字', self.output.getvalue())
        self.assertIn('cancelled', self.output.getvalue())
