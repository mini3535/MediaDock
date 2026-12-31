"""Deployment choices, offline backups and certificate notices."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

from deployment import database, health
from deployment.cli import Deployment, main
from deployment.config import Cancelled, DeployError, LoopbackMismatch, save_settings, read_settings, wizard
from test_manage import values


class Maintenance(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.hosted = self.root / 'hosted'
        self.hosted.mkdir()
        self.app = Deployment(self.hosted)
        self.app.values = values()
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.report = {'tools': [], 'active': [], 'ports': {80: True, 443: True}}
        self.enterContext(patch('deployment.environment.detect', return_value=self.report))
        self.enterContext(patch('deployment.acme.dns_hints'))

    def wizard(self, *answers, edit=None, available=lambda *args: None):
        with patch('builtins.input', side_effect=answers):
            return wizard(self.hosted, available, edit)

    def test_port_matrix_selects_real_validation_and_reuses_dns_credential(self):
        for http, tls, method, port in ((True, True, 'both', 443), (True, False, 'http', 18443),
                                         (False, True, 'tls', 443), (False, False, 'dns', 18443)):
            with self.subTest(method=method, port=port), patch('deployment.acme.secret', return_value='fixture-secret') as secret:
                self.report['ports'] = {80: http, 443: tls}
                (self.hosted / '.env').unlink(missing_ok=True)
                args = ['3', '', 'media.example.test', '']
                if method == 'dns':
                    # DNS credentials are now strictly opt-in when both standard ports are busy.
                    args[-1:] = ['v', '3', '', '1']
                config = self.wizard(*args)
                self.assertEqual(config['MEDIADOCK_ACME_METHOD'], method)
                self.assertEqual(int(config['MEDIADOCK_TLS_PORT']), port)
                if method == 'dns':
                    changed = self.wizard('22443', edit='port')
                    changed = self.wizard('new.example.test', edit='domain')
                    self.assertEqual(changed['MEDIADOCK_ORIGIN'], 'https://new.example.test:22443')
                    self.assertIn('new.example.test', (self.hosted / 'acme/Caddyfile').read_text())
                    self.assertIn('0.0.0.0:22443:8443', (self.hosted / 'compose.auto.yaml').read_text())
                    self.assertEqual((self.hosted / 'acme/secrets/CF_API_TOKEN').read_text(), 'fixture-secret')
                    secret.assert_called_once()

    def test_custom_proxy_ports_survive_both_wizards(self):
        previous = values('proxy', 'demo.example.test', 19443) | {'MEDIADOCK_HTTP_PORT': '19115', 'MEDIADOCK_ADMIN_PORT': '8901'}
        save_settings(self.hosted / '.env', previous)
        for changed in (self.wizard('20443', edit='port'), self.wizard('2', 'https://demo.example.test:20443', '')):
            self.assertEqual(changed, previous | {'MEDIADOCK_ORIGIN': 'https://demo.example.test:20443'})

    def test_public_ip_cannot_silently_bind_loopback(self):
        with self.assertRaises(DeployError):
            save_settings(self.hosted / '.env', values() | {'MEDIADOCK_BIND': '127.0.0.1'})
        config = self.wizard('1', '3', '127.0.0.1', '203.0.113.10', '', '', 'HTTP')
        self.assertEqual(config['MEDIADOCK_BIND'], '0.0.0.0')
        self.assertEqual(config['MEDIADOCK_ORIGIN'], 'http://203.0.113.10:18115')

    def test_reinstall_repairs_old_loopback_site_without_resetting_ports(self):
        old = values(number=19115) | {'MEDIADOCK_BIND': '127.0.0.1', 'MEDIADOCK_ADMIN_PORT': '8901'}
        content = ''.join(f'{name}={value}\n' for name, value in old.items())
        self.app.settings.write_text(content)
        with self.assertRaises(LoopbackMismatch):
            self.app.load()
        with patch('deployment.cli.Deployment', return_value=self.app), patch('sys.argv', ['manage.py', 'install']), \
                patch.object(self.app, 'runtime'), patch.object(self.app, 'existing'), patch.object(self.app, 'shortcut'), \
                patch.object(self.app, 'apply_configuration') as apply:
            main()
            apply.assert_called_once_with(install=True)
        with self.assertRaises(Cancelled):
            self.wizard('', '3', '', '', '0')
        self.assertEqual(self.app.settings.read_text(), content)
        private = self.wizard('', '', '')
        self.assertEqual(private['MEDIADOCK_ORIGIN'], 'http://127.0.0.1:19115')
        self.assertEqual(private['MEDIADOCK_BIND'], '127.0.0.1')
        self.assertEqual(private['MEDIADOCK_ADMIN_PORT'], '8901')
        self.app.settings.write_text(content)
        public = self.wizard('', '3', '', '', 'HTTP')
        self.assertEqual(public, old | {'MEDIADOCK_BIND': '0.0.0.0'})

    def test_failed_repair_restores_the_private_listener(self):
        old = values() | {'MEDIADOCK_BIND': '127.0.0.1'}
        content = ''.join(f'{name}={value}\n' for name, value in old.items())
        self.app.settings.write_text(content)
        with patch.object(self.app, 'existing'), patch.object(self.app, 'available'), patch.object(self.app, 'acquire'), \
                patch.object(self.app, 'firewall'), patch.object(self.app, 'compose'), patch.object(self.app, 'backup_before_upgrade'), \
                patch.object(self.app, 'launch', side_effect=[DeployError('launch failed'), None]) as launch, \
                patch('builtins.input', side_effect=['', '3', '', '', 'HTTP']), self.assertRaisesRegex(DeployError, 'launch failed'):
            self.app.apply_configuration(install=True)
        self.assertEqual(launch.call_count, 2)
        self.assertEqual(self.app.values, old)
        self.assertEqual(self.app.settings.read_text(), content)

    def test_update_uses_fresh_installer_after_fast_forward(self):
        outputs = [Mock(stdout=value) for value in ('', 'old', '', '', 'new')]
        with patch('deployment.cli.run', side_effect=outputs), patch.object(self.app, 'start') as start, \
                patch('deployment.cli.os.execv', side_effect=SystemExit) as launch, self.assertRaises(SystemExit):
            self.app.update()
        self.assertEqual(launch.call_args.args[1][1:], [str(self.hosted / 'manage.py'), 'install'])
        start.assert_not_called()

    def test_fallback_and_advanced_ports(self):
        def available(bind, number, service):
            if number in (18115, 8090, 8091, 18443):
                raise DeployError('端口已占用')
        settings = self.wizard('2', 'https://media.example.test:19443', '', available=available)
        self.assertEqual(settings['MEDIADOCK_HTTP_PORT'], '18116')
        self.assertEqual(settings['MEDIADOCK_ADMIN_PORT'], '8092')
        self.assertEqual(self.wizard('19115', '20443', edit='port')['MEDIADOCK_HTTP_PORT'], '18116')

    def test_automatic_https_rejects_custom_tls_validation_port(self):
        self.report['ports'][80] = False
        before = self.wizard('3', '1', 'example.test', '')
        with self.assertRaisesRegex(DeployError, '443'):
            self.wizard('22000', edit='port')
        self.assertEqual(read_settings(self.hosted / '.env'), before)

    def test_lan_no_public_firewall_prompt(self):
        self.app.values['MEDIADOCK_BIND'] = '192.168.1.50'
        with patch.object(self.app, 'firewall_port') as firewall:
            self.app.firewall()
            firewall.assert_not_called()

    def test_archive_is_verified_before_restore_and_only_changes_account_data(self):
        path = self.root / 'data.db'
        connection = sqlite3.connect(path)
        connection.executescript("CREATE TABLE members (name TEXT); INSERT INTO members VALUES ('old-account');")
        connection.close()
        archive = self.root / 'database.tar.gz'
        with tarfile.open(archive, 'w:gz') as file:
            file.add(path, './data.db')
        self.assertEqual(database.verify(archive), 1)
        volume = self.root / 'volume'
        volume.mkdir()
        (volume / 'old').touch()
        with archive.open('rb') as stream:
            database.restore(stream, volume)
        self.assertFalse((volume / 'old').exists())
        self.assertEqual((volume / 'data.db').read_bytes(), path.read_bytes())
        archive.write_bytes(archive.read_bytes()[:-6])
        with self.assertRaises(DeployError):
            database.verify(archive)
        self.assertTrue((volume / 'data.db').is_file())

    def test_reject_archive_links_and_missing_database(self):
        for name in ('../file', '/file', 'ordinary', 'link'):
            with self.subTest(name=name):
                archive = self.root / 'bad.tar.gz'
                with tarfile.open(archive, 'w:gz') as file:
                    info = tarfile.TarInfo(name)
                    if name == 'link':
                        info.type = tarfile.SYMTYPE
                        info.linkname = '/outside'
                    file.addfile(info)
                with self.assertRaises(DeployError):
                    database.verify(archive)

    def test_invalid_backup_stops_upgrade_and_restarts_running_services(self):
        app = self.app
        process = subprocess.CompletedProcess([], 0, stdout='mediadock\npocketbase\n')
        with patch.object(app, 'compose', return_value=process) as compose, patch.object(app, 'acquire'), patch.object(app, 'launch') as launch:
            with self.assertRaisesRegex(DeployError, '备份校验'):
                app.start(upgrade=True)
            launch.assert_not_called()
            self.assertEqual(compose.call_args.args, ('start', 'mediadock', 'pocketbase'))
            self.assertEqual(list((self.root / 'backups').iterdir()), [])

    def test_both_upgrade_routes_back_up_before_launch(self):
        app = self.app
        for route in ('update', 'install'):
            events = []
            with self.subTest(route=route), patch('deployment.cli.run', return_value=Mock(stdout='')), \
                    patch.object(app, 'compose', return_value=Mock(stdout='abc')), patch.object(app, 'acquire'), \
                    patch.object(app, 'launch', side_effect=lambda: events.append('launch')), patch.object(app, 'runtime_dns'), \
                    patch.object(app, 'backup', side_effect=lambda: events.append('backup')):
                if route == 'update':
                    app.update()
                else:
                    app.resume()
                self.assertEqual(events, ['backup', 'launch'])

    def test_smtp_test_failure_preserves_previous_settings(self):
        path = self.hosted / 'state/mail.json'
        path.parent.mkdir()
        path.write_text('{"recipient":"test@example.test"}')
        previous = path.read_bytes()
        with patch('deployment.health.send', side_effect=OSError('test password')), patch('sys.stdin.isatty', return_value=True), \
                patch('builtins.input', side_effect=['1', 'smtp.example.test', '', '', 'from@example.test', '', '']), \
                patch('getpass.getpass', return_value='test password'), self.assertRaises(DeployError):
            health.configure_mail(self.app)
        self.assertEqual(path.read_bytes(), previous)
        self.assertNotIn('test password', self.output.getvalue())

    def test_notify_on_threshold_repeat_failure_and_recovery_once(self):
        state = self.hosted / 'state'
        state.mkdir()
        (state / 'mail.json').write_text('{"password":"private"}')
        with patch('deployment.health.send') as mail:
            for flag in ('ok', 'error', 'error', 'error', 'ok', 'ok', 'expiring', 'expiring', 'ok'):
                report = {'status': flag, 'manager': 'dev', 'days': 13 if flag == 'expiring' else 45, 'expires_at': 500}
                health.notify(self.app, report)
            self.assertEqual(mail.call_count, 4)
            self.assertIn('连续', mail.call_args_list[0].args[1])
            self.assertIn('恢复', mail.call_args_list[1].args[1])
            self.assertIn('13 天', mail.call_args_list[2].args[1])
            self.assertIn('恢复', mail.call_args_list[3].args[1])
        health.publish(self.app, report)
        self.assertNotIn('private', (state / 'dashboard/status.json').read_text())

    def test_notification_failure_retries_without_disclosing_password(self):
        state = self.hosted / 'state'
        state.mkdir()
        (state / 'mail.json').write_text('{"password":"private"}')
        with patch('deployment.health.send', side_effect=[OSError('private'), None]) as mail:
            for _ in range(3):
                health.notify(self.app, {'status': 'expiring', 'manager': 'tls', 'days': 6, 'expires_at': 500})
            self.assertEqual(mail.call_count, 2)
            self.assertNotIn('private', self.output.getvalue())

    def test_automatic_renewal_events_and_recovery(self):
        result = Mock(returncode=0, stdout='bad event\n{"logger":"tls.renew","level":"error"}\n')
        with patch.object(self.app, 'compose', return_value=result):
            self.assertTrue(health.renewal_error(self.app))
            result.stdout += '{"logger":"tls.renew","level":"info","msg":"certificate renewed successfully"}\n'
            self.assertFalse(health.renewal_error(self.app))
