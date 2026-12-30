"""Run the management script with a disposable project and a fake Docker CLI."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

HOSTED = Path(__file__).resolve().parents[1]
DOCKER = r'''
import json
import os
from pathlib import Path
import sys

arguments = sys.argv[1:]
with open(os.environ['FAKE_DOCKER_LOG'], 'a') as log:
    log.write(json.dumps(arguments) + '\n')
if arguments[0] == 'version':
    print('28.0.1')
elif arguments[:2] == ['compose', 'version']:
    print('2.24.0')
else:
    command = arguments[arguments.index('--file') + 2:]
    if command[:2] == ['--progress', 'plain']:
        command = command[2:]
    if command[0] == 'build':
        print('fixture build output')
        if os.environ.get('FAKE_BUILD_FAILURE'):
            print('fixture download error', file=sys.stderr)
            sys.exit(42)
    elif command[0] == 'up' and os.environ.get('FAKE_UP_FAILURE'):
        sys.exit(43)
    elif command[0] == 'logs':
        print('fixture container log')
    elif command[0] == 'ps' and '-q' not in command:
        print('fixture service status')
'''


class ManagementScript(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name) / 'project with spaces'
        self.hosted = self.root / 'hosted'
        self.hosted.mkdir(parents=True)
        self.script = self.hosted / 'manage.sh'
        shutil.copyfile(HOSTED / 'manage.sh', self.script)
        self.settings = self.hosted / '.env'
        self.config = 'MEDIADOCK_ORIGIN=http://127.0.0.1:18115\nMEDIADOCK_HTTP_PORT=18115\nMEDIADOCK_ADMIN_PORT=8090\n'
        self.settings.write_text(self.config)
        self.bin = Path(self.directory.name) / 'bin'
        self.bin.mkdir()
        self.log = Path(self.directory.name) / 'docker.jsonl'
        for name, source in (('docker', f'#!{sys.executable}\n' + DOCKER), ('uname', '#!/bin/sh\nprintf Linux\n')):
            executable = self.bin / name
            executable.write_text(source)
            executable.chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                        FAKE_DOCKER_LOG=str(self.log))

    def run_manage(self, command, **environment):
        return subprocess.run(['sh', str(self.script), command], env=self.env | environment,
                              text=True, capture_output=True, timeout=30)

    def commands(self):
        arguments = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [args[args.index('--file') + 2:] for args in arguments if '--file' in args]

    def test_failed_first_install_reports_build_failure_and_preserves_configuration(self):
        result = self.run_manage('install', FAKE_BUILD_FAILURE='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('镜像构建失败', result.stderr)
        self.assertIn('fixture download error', result.stderr)
        self.assertIn('fixture build output', result.stderr)
        self.assertIn('sh hosted/manage.sh install', result.stderr)
        self.assertNotIn('服务启动或健康检查失败', result.stderr)
        self.assertFalse(any(command[0] in ('up', 'stop', 'logs') for command in self.commands()))
        self.assertEqual(self.settings.read_text(), self.config)

    def test_start_builds_once_then_starts_without_rebuilding(self):
        result = self.run_manage('start')
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.commands()
        self.assertEqual(commands.count(['--progress', 'plain', 'build']), 1)
        self.assertIn(['up', '-d', '--no-build', '--wait', '--wait-timeout', '120'], commands)
        self.assertEqual(self.settings.read_text(), self.config)

    def test_start_failure_shows_container_diagnostics(self):
        result = self.run_manage('start', FAKE_UP_FAILURE='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('服务启动或健康检查失败', result.stderr)
        self.assertIn('fixture service status', result.stderr)
        self.assertIn('fixture container log', result.stderr)
        self.assertNotIn('镜像构建失败', result.stderr)

    def test_update_uses_one_pull_build_and_keeps_existing_environment(self):
        # A Git stub keeps the update test local, without a remote or real commits.
        git = self.bin / 'git'
        git.write_text('#!/bin/sh\nexit 0\n')
        git.chmod(0o755)
        result = self.run_manage('update')
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.commands()
        builds = [command for command in commands if 'build' in command]
        self.assertEqual(builds, [['--progress', 'plain', 'build', '--pull']])
        self.assertIn(['up', '-d', '--no-build', '--wait', '--wait-timeout', '120'], commands)
        self.assertEqual(self.settings.read_text(), self.config)
