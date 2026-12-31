"""Configuration, port checks and image acquisition without Docker."""
from contextlib import redirect_stdout
import errno
import io
import json
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from deployment.cli import Deployment, environment, main, run
from deployment.config import DeployError, check_port, host, origin, port, read_settings, save_settings, wizard
from smoke_compose import assert_web_ports_occupied, occupied_web_port_numbers, occupied_web_ports


def values(mode='http', hostname='203.0.113.10', number=18115):
    scheme = 'http' if mode == 'http' else 'https'
    return dict(MEDIADOCK_MODE=mode, MEDIADOCK_ORIGIN=f'{scheme}://{hostname}:{number}',
                MEDIADOCK_HTTP_PORT=str(number if mode != 'tls' else 18115), MEDIADOCK_ADMIN_PORT='8090',
                MEDIADOCK_TLS_PORT=str(number if mode == 'tls' else 18443),
                MEDIADOCK_BIND='0.0.0.0' if mode == 'http' else '127.0.0.1',
                MEDIADOCK_ALLOW_HTTP='1' if mode == 'http' else '0')


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.hosted = Path(self.directory) / 'hosted'
        self.hosted.mkdir()
        self.path = self.hosted / '.env'
        self.enterContext(redirect_stdout(io.StringIO()))

    def deployment(self):
        save_settings(self.path, values())
        result = Deployment(self.hosted)
        result.load()
        return result

    def test_public_ip_domain_and_custom_tls_settings(self):
        for config in (values(), values(hostname='media.example.com'), values('tls', 'media.example.com', 18443), values('proxy', 'media.example.com', 19443)):
            with self.subTest(config=config):
                save_settings(self.path, config)
                self.assertEqual(read_settings(self.path), config)
                self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertTrue((self.hosted / '.env.previous').exists())

    def test_reject_invalid_ports_hosts_and_urls(self):
        for validator, items in (
            (port, ('0', '65536', '-1', '018115', '18115\nMEDIADOCK_BIND=0.0.0.0')),
            (host, ('1.2.3.999', 'a b.com', 'https://example.com', 'a;id', '::1')),
            (origin, ('https://user@example.com', 'https://example.com/a', 'https://example.com:443', 'http://example.com:0')),
        ):
            for item in items:
                with self.subTest(item=item), self.assertRaises(DeployError):
                    validator(item)

    def test_old_config_stays_on_loopback(self):
        self.path.write_text('MEDIADOCK_ORIGIN=http://127.0.0.1:18115\nMEDIADOCK_HTTP_PORT=18115\nMEDIADOCK_ADMIN_PORT=8090\n')
        config = read_settings(self.path)
        self.assertEqual(config['MEDIADOCK_MODE'], 'local')
        self.assertEqual(config['MEDIADOCK_BIND'], '127.0.0.1')
        self.assertEqual(config['MEDIADOCK_ALLOW_HTTP'], '0')

    def test_http_mode_requires_matching_explicit_settings(self):
        for key, value in (('MEDIADOCK_ALLOW_HTTP', '0'), ('MEDIADOCK_BIND', 'not-an-ip'), ('MEDIADOCK_ORIGIN', 'http://203.0.113.10:19000'), ('MEDIADOCK_ADMIN_PORT', '18115')):
            with self.subTest(key=key), self.assertRaises(DeployError):
                save_settings(self.path, values() | {key: value})
        self.assertFalse(self.path.exists())

    def test_duplicate_settings_rejected(self):
        self.deployment()
        with self.path.open('a') as output:
            output.write('MEDIADOCK_BIND=127.0.0.1\n')
        with self.assertRaises(DeployError):
            read_settings(self.path)

    def test_busy_port_detected(self):
        with socket.socket() as listener:
            listener.bind(('0.0.0.0', 0))
            listener.listen()
            with self.assertRaisesRegex(DeployError, '已被占用'):
                check_port('0.0.0.0', listener.getsockname()[1])

    def test_http_wizard_reprompts_for_busy_port(self):
        def available(bind, number, service):
            if number == 18115:
                raise DeployError('端口已被占用')
        with patch('builtins.input', side_effect=['1', '3', '203.0.113.10', 'p', '18115', '19115', 'a', '9090', '', 'HTTP']):
            config = wizard(self.hosted, available)
        self.assertEqual(config['MEDIADOCK_ORIGIN'], 'http://203.0.113.10:19115')
        self.assertEqual(config['MEDIADOCK_BIND'], '0.0.0.0')
        self.assertEqual(config['MEDIADOCK_ADMIN_PORT'], '9090')

    def test_proxy_supports_custom_https_port(self):
        with patch('builtins.input', side_effect=['2', 'https://media.example.com:19443', 'a', '19115', '9090', '']):
            config = wizard(self.hosted, lambda *args: None)
        self.assertEqual(config['MEDIADOCK_ORIGIN'], 'https://media.example.com:19443')
        self.assertEqual(config['MEDIADOCK_BIND'], '127.0.0.1')

    def test_prebuilt_pull_does_not_build(self):
        deployment = self.deployment()
        with patch.object(deployment, 'compose', return_value=subprocess.CompletedProcess([], 0)) as compose:
            deployment.acquire()
        self.assertEqual([call.args for call in compose.call_args_list], [('config', '--quiet'), ('pull',)])

    def test_failed_pull_uses_host_network_source_build(self):
        deployment = self.deployment()
        config = json.dumps({'services': {service: {'image': 'fixture-' + service} for service in ('pocketbase', 'mediadock')}})
        results = [subprocess.CompletedProcess([], 0), subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 0, stdout=config)]
        with patch.object(deployment, 'compose', side_effect=results), patch('deployment.cli.run', return_value=subprocess.CompletedProcess([], 0)) as build:
            deployment.acquire()
        self.assertEqual(build.call_count, 2)
        for call in build.call_args_list:
            self.assertEqual(call.args[0][:9], ['docker', 'buildx', 'build', '--allow', 'network.host', '--network', 'host', '--load', '--progress'])

    def test_total_image_failure_preserves_config(self):
        deployment = self.deployment()
        config = json.dumps({'services': {'pocketbase': {'image': 'fixture-pocketbase'}}})
        results = [subprocess.CompletedProcess([], 0), subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 0, stdout=config)]
        with patch.object(deployment, 'compose', side_effect=results), patch('deployment.cli.run', return_value=subprocess.CompletedProcess([], 1)), self.assertRaisesRegex(DeployError, '镜像获取失败'):
            deployment.acquire()
        self.assertEqual(read_settings(self.path), values())

    def test_account_command_has_no_password_arguments(self):
        deployment = self.deployment()
        with patch.object(deployment, 'compose') as compose, patch('sys.stdin.isatty', return_value=False):
            deployment.accounts()
        self.assertEqual(compose.call_args.args, ('exec', '-T', 'pocketbase', 'python', 'accounts.py'))

    def test_admin_recovery_command_has_no_password_arguments(self):
        deployment = self.deployment()
        for terminal in (False, True):
            with self.subTest(terminal=terminal), patch.object(deployment, 'compose') as compose, \
                 patch('sys.stdin.isatty', return_value=terminal), patch('sys.stdout.isatty', return_value=terminal):
                deployment.accounts(reset=True)
                flags = ('exec',) if terminal else ('exec', '-T')
                self.assertEqual(compose.call_args.args, (*flags, 'pocketbase', 'python', 'accounts.py', 'reset-admin'))

    def test_admin_recovery_is_accessible_from_command_and_menu(self):
        for action, inputs in (('reset-admin', []), ('menu', ['11'])):
            with self.subTest(action=action), patch('deployment.cli.Deployment') as constructor, \
                 patch('sys.argv', ['manage.py', action]), patch('builtins.input', side_effect=inputs):
                constructor.return_value.settings = self.path
                main()
                constructor.return_value.accounts.assert_called_once_with(reset=True)

    def test_generated_credentials_only_pass_through_captured_stdout(self):
        deployment = self.deployment()
        account = {'status': 'created', 'email': 'generated@mediadock.invalid', 'password': 'random-initial-password'}
        with patch.object(deployment, 'compose', return_value=subprocess.CompletedProcess([], 0, stdout=json.dumps(account))) as compose:
            deployment.initial_admin()
        self.assertEqual(compose.call_args.args, ('exec', '-T', 'pocketbase', 'python', 'accounts.py', 'bootstrap'))
        self.assertTrue(compose.call_args.kwargs['capture'])

    def test_existing_administrator_credentials_are_preserved(self):
        deployment = self.deployment()
        with patch.object(deployment, 'compose', return_value=subprocess.CompletedProcess([], 0, stdout='{"status": "existing"}')) as compose:
            deployment.initial_admin()
        self.assertEqual(compose.call_count, 1)

    def test_shortcut_created_before_configuration_failure(self):
        deployment = Mock(spec=Deployment)
        deployment.settings = self.path
        deployment.apply_configuration.side_effect = DeployError('test configuration interrupted')
        with patch('deployment.cli.Deployment', return_value=deployment), patch('sys.argv', ['manage.py', 'install']), patch('sys.stderr', io.StringIO()):
            with self.assertRaises(SystemExit):
                main()
        self.assertEqual([call[0] for call in deployment.method_calls], ['runtime', 'existing', 'shortcut', 'apply_configuration'])

    def test_project_dns_validation(self):
        deployment = self.deployment()
        deployment.set_dns('223.5.5.5, 1.1.1.1')
        self.assertEqual((self.hosted / 'compose.dns.yaml').read_text().count('dns: ["223.5.5.5", "1.1.1.1"]'), 4)
        for value in ('127.0.0.1', 'localhost', '1.1.1.1;reboot', ''):
            with self.subTest(value=value), self.assertRaises(DeployError):
                deployment.set_dns(value)

    def test_env_vars_cannot_override_saved_bindings(self):
        with patch.dict('os.environ', {'MEDIADOCK_BIND': '0.0.0.0'}):
            self.assertNotIn('MEDIADOCK_BIND', environment())

    def test_binary_backup_output(self):
        path = Path(self.directory) / 'binary'
        with path.open('wb') as output:
            run(['python3', '-c', "import sys; sys.stdout.buffer.write(bytes([255, 0, 128]))"], stdout=output)
        self.assertEqual(path.read_bytes(), bytes([255, 0, 128]))

    def test_occupied_web_fixture_preserves_existing_listeners(self):
        for occupied in ((), (80,), (443,), (80, 443)):
            with self.subTest(occupied=occupied), patch('smoke_compose.occupied_web_port_numbers', return_value=set(occupied)), patch('smoke_compose.subprocess.run') as docker:
                with occupied_web_ports('test-image') as fixture:
                    self.assertEqual(fixture is None, len(occupied) == 2)
                if len(occupied) == 2:
                    docker.assert_not_called()
                else:
                    self.assertEqual(docker.call_count, 2)
                    command = docker.call_args_list[0].args[0]
                    for number in (80, 443):
                        self.assertEqual(f'{number}:8000' in command, number not in occupied)
                    self.assertEqual(docker.call_args_list[1].args[0], ['docker', 'rm', '-f', fixture])

    def test_web_fixture_does_not_hide_permission_errors(self):
        with patch('smoke_compose.subprocess.run', return_value=subprocess.CompletedProcess([], 0, stdout='[443]')) as docker:
            self.assertEqual(occupied_web_port_numbers('test-image'), {443})
        command = docker.call_args.args[0]
        self.assertIn('--read-only', command)
        self.assertEqual(command[command.index('--user') + 1], '0:0')
        self.assertEqual(command[command.index('--network') + 1], 'host')
        self.assertEqual(command[command.index('--cap-drop') + 1], 'ALL')
        self.assertEqual(command[command.index('--cap-add') + 1], 'NET_BIND_SERVICE')
        code = command[-1]
        with patch('socket.socket') as socket_class:
            socket_class.return_value.__enter__.return_value.bind.side_effect = PermissionError(errno.EACCES, 'denied')
            with self.assertRaises(PermissionError):
                exec(code, {})
        with patch('socket.socket') as socket_class, redirect_stdout(io.StringIO()) as output:
            socket_class.return_value.__enter__.return_value.bind.side_effect = [None, OSError(errno.EADDRINUSE, 'busy')]
            exec(code, {})
            self.assertEqual(json.loads(output.getvalue()), [443])

    def test_web_fixture_removes_partially_created_container(self):
        with patch('smoke_compose.occupied_web_port_numbers', return_value=set()), patch('smoke_compose.subprocess.run') as docker:
            docker.side_effect = [subprocess.CalledProcessError(125, 'docker'), subprocess.CompletedProcess([], 0)]
            with self.assertRaises(subprocess.CalledProcessError), occupied_web_ports('test-image'):
                self.fail('Should propagate fixture startup failure.')
            self.assertEqual(docker.call_args.args[0], ['docker', 'rm', '-f', 'mediadock-occupied-ports-test'])

    def test_web_ports_must_remain_occupied(self):
        for occupied, error in (({80, 443}, None), ({80}, AssertionError), (set(), AssertionError)):
            with self.subTest(occupied=occupied), patch('smoke_compose.occupied_web_port_numbers', return_value=occupied):
                if error:
                    with self.assertRaises(error):
                        assert_web_ports_occupied('test-image')
                else:
                    assert_web_ports_occupied('test-image')
