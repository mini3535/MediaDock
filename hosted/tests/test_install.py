"""Exercise the public shell bootstrap with isolated Git and Docker fixtures."""
import json
import os
from pathlib import Path
import pty
import select
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

INSTALLER = Path(__file__).resolve().parents[1] / 'install.sh'
REMOTE = 'https://github.com/mini3535/MediaDock.git'
MANAGER = '''#!/bin/sh
printf 'manager %s\\n' "$*"
IFS= read -r answer || answer=''
printf 'wizard-input %s\\n' "$answer"
exit "$FAKE_MANAGER_EXIT"
'''


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.cwd = self.root / 'unrelated-directory'
        self.cwd.mkdir()
        self.state = self.root / 'state'
        self.record = self.state / 'mediadock/install.json'
        self.log = self.root / 'commands.jsonl'
        self.containers = self.root / 'containers.json'
        self.containers.write_text('[]')
        self.env = dict(os.environ, HOME=str(self.home), XDG_STATE_HOME=str(self.state),
                        PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                        FAKE_LOG=str(self.log), FAKE_CONTAINERS=str(self.containers),
                        FAKE_MANAGER_EXIT='0', FAKE_MANAGER=MANAGER)
        self.executable('uname', "print('Linux' if sys.argv[1] == '-s' else 'x86_64')")
        self.executable('docker', '''
args = sys.argv[1:]
containers = json.loads(Path(os.environ['FAKE_CONTAINERS']).read_text())
if args == ['info']:
    pass
elif args[:2] == ['ps', '-aq']:
    assert '-a' in args[1] and 'label=com.docker.compose.project=mediadock-hosted' in args
    print(' '.join('fixture-' + str(i) for i in range(len(containers))))
elif args[0] == 'inspect':
    print(json.dumps(containers))
else:
    raise SystemExit('Unexpected Docker mutation: ' + repr(args))
''')
        self.executable('git', '''
args = sys.argv[1:]
if args[0] == 'clone':
    root = Path(args[-1])
    (root / '.git').mkdir(parents=True)
    (root / '.git/remote').write_text(args[-2])
    (root / 'hosted').mkdir()
    (root / 'hosted/manage.sh').write_text(os.environ['FAKE_MANAGER'])
else:
    assert args[0] == '-C'
    root, args = Path(args[1]), args[2:]
    if args == ['rev-parse', '--show-toplevel']:
        while not (root / '.git').exists() and root != root.parent:
            root = root.parent
        if not (root / '.git').exists():
            raise SystemExit(128)
        print(root)
    elif args == ['config', '--get', 'remote.origin.url']:
        print((root / '.git/remote').read_text())
    elif args == ['status', '--porcelain', '--untracked-files=no']:
        if (root / '.git/dirty').exists():
            print(' M tracked-file')
    elif args in (['fetch', 'origin', 'main'], ['merge', '--ff-only', 'origin/main']):
        pass
    else:
        raise SystemExit('Unexpected Git command: ' + repr(args))
''')

    def executable(self, name, code):
        target = self.bin / name
        target.write_text(f'#!{sys.executable}\n' + '''import json, os, sys
from pathlib import Path
with open(os.environ['FAKE_LOG'], 'a') as log:
    log.write(json.dumps([Path(sys.argv[0]).name, *sys.argv[1:]]) + '\\n')
''' + code + '\n')
        target.chmod(0o700)

    def repository(self, root, remote=REMOTE):
        (root / '.git').mkdir(parents=True)
        (root / '.git/remote').write_text(remote)
        (root / 'hosted').mkdir()
        (root / 'hosted/manage.sh').write_text(MANAGER)
        (root / 'hosted/manage.sh').chmod(0o700)
        (root / 'hosted/.env').write_text('preserve-settings\n')
        return root

    def container_at(self, root):
        self.containers.write_text(json.dumps([{'Config': {'Labels': {
            'com.docker.compose.project.working_dir': str(root / 'hosted')}}}]))

    def bootstrap(self, *arguments, expected=0):
        result = subprocess.run(['sh', str(INSTALLER), *map(str, arguments)], cwd=self.cwd,
                                env=self.env, input='continue-wizard\n', capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        if expected == 0:
            self.assertIn('manager install', result.stdout)
            self.assertIn('wizard-input continue-wizard', result.stdout)
        return result.stdout + result.stderr

    def assert_location(self, root):
        self.assertEqual(json.loads(self.record.read_text()), {'root': str(root)})
        self.assertEqual(self.record.stat().st_mode & 0o777, 0o600)

    def assert_no_clone(self):
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertFalse(any(call[:2] == ['git', 'clone'] for call in calls), calls)

    def test_legacy_default_discovered_from_unrelated_directory(self):
        root = self.repository(self.home / 'mediadock')
        output = self.bootstrap()
        self.assertIn(str(root), output)
        self.assert_location(root)
        self.assertEqual((root / 'hosted/.env').read_text(), 'preserve-settings\n')
        self.assert_no_clone()

    def test_existing_stopped_container_selects_arbitrary_path(self):
        root = self.repository(self.root / 'custom apps' / "我的项目's folder")
        self.container_at(root)
        output = self.bootstrap()
        self.assertIn('从已有容器识别', output)
        self.assertIn(shlex.quote(str(root / 'hosted/manage.sh')), output)
        self.assert_location(root)
        self.assert_no_clone()

    def test_existing_container_blocks_conflicting_destination(self):
        root = self.repository(self.root / 'original')
        self.container_at(root)
        other = self.root / 'another'
        self.assertIn(str(root), self.bootstrap(other, expected=1))
        self.assertFalse(other.exists())
        self.assertFalse(self.record.exists())
        self.assert_no_clone()

    def test_missing_container_directory_does_not_create_new_installation(self):
        self.container_at(self.root / 'missing')
        self.assertIn('但原仓库不可用', self.bootstrap(expected=1))
        self.assertFalse((self.home / 'mediadock').exists())
        self.assert_no_clone()

    def test_install_record_recovers_after_manager_failure(self):
        root = self.root / 'arbitrary deployment'
        self.env['FAKE_MANAGER_EXIT'] = '7'
        self.bootstrap(root, expected=7)
        self.assert_location(root)
        self.env['FAKE_MANAGER_EXIT'] = '0'
        self.assertIn('识别到已有项目目录', self.bootstrap())
        self.assert_location(root)

    def test_shortcut_recovers_legacy_custom_install(self):
        root = self.repository(self.root / 'old custom installation')
        (self.bin / 'mediadock').symlink_to(root / 'hosted/manage.sh')
        self.bootstrap()
        self.assert_location(root)
        self.assert_no_clone()

    def test_current_repository_recovers_install_from_subdirectory(self):
        root = self.repository(self.root / 'any-project-name')
        self.cwd = root / 'hosted'
        self.bootstrap()
        self.assert_location(root)
        self.assert_no_clone()

    def test_first_install_accepts_relative_custom_directory(self):
        self.bootstrap('custom app')
        self.assert_location(self.cwd / 'custom app')

    def test_domain_only_quick_install_and_retry_keep_the_same_directory(self):
        output = self.bootstrap('--https', 'Media.Example.test')
        self.assertIn('manager install --https media.example.test', output)
        self.assert_location(self.home / 'mediadock')
        self.assertIn('识别到已有项目目录', self.bootstrap('--https', 'media.example.test'))

    def test_quick_install_accepts_custom_port_and_location(self):
        root = self.root / 'my app'
        output = self.bootstrap('--https', 'media.example.test:19443', root)
        self.assertIn('manager install --https media.example.test:19443', output)
        self.assert_location(root)
        self.container_at(root)
        output = self.bootstrap('--https', 'media.example.test')
        self.assertIn('从已有容器识别', output)
        self.assert_location(root)
        self.assertFalse((self.home / 'mediadock').exists())

    def test_invalid_quick_site_never_clones_or_replaces_installation(self):
        for value in ('localhost', '127.0.0.1', 'https://media.example.test', 'media.example.test:65536',
                      'media.example.test:80', 'media.example.test/some/path', 'bad name.test', 'bad..test'):
            with self.subTest(value=value):
                self.assertIn('请填写自己的公网域名', self.bootstrap('--https', value, expected=1))
        self.assert_no_clone()
        self.assertFalse(self.record.exists())

    def test_first_install_accepts_home_expansion(self):
        self.bootstrap('~/my apps/project')
        self.assert_location(self.home / 'my apps/project')

    def test_multiple_candidates_require_explicit_choice(self):
        first = self.repository(self.home / 'mediadock')
        second = self.repository(self.root / 'another-installation')
        self.record.parent.mkdir(parents=True)
        self.record.write_text(json.dumps({'root': str(second)}))
        output = self.bootstrap(expected=1)
        self.assertIn(str(first), output)
        self.assertIn(str(second), output)
        self.assert_no_clone()
        self.bootstrap(second)
        self.assert_location(second)

    def test_noninteractive_new_install_requires_directory(self):
        self.assertIn('显式指定目录', self.bootstrap(expected=1))
        self.assert_no_clone()
        self.assertFalse((self.home / 'mediadock').exists())

    def test_foreign_or_dirty_repository_is_preserved(self):
        for name, remote, dirty in (('foreign', 'https://example.invalid/other.git', False), ('dirty', REMOTE, True)):
            with self.subTest(name=name):
                root = self.repository(self.root / name, remote)
                if dirty:
                    (root / '.git/dirty').touch()
                self.bootstrap(root, expected=1)
                self.assertEqual((root / 'hosted/.env').read_text(), 'preserve-settings\n')
                self.assertFalse(self.record.exists())
                self.assert_no_clone()

    def test_nonempty_directory_is_preserved(self):
        root = self.root / 'other-data'
        root.mkdir()
        (root / 'precious').write_text('keep')
        self.bootstrap(root, expected=1)
        self.assertEqual((root / 'precious').read_text(), 'keep')
        self.assert_no_clone()

    def test_interactive_https_retries_only_domain_and_keeps_stdin(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        process = subprocess.Popen(['sh', str(INSTALLER), '--https'], cwd=self.cwd, env=self.env,
                                   stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        os.close(slave)
        try:
            os.write(master, b'invalid\nmedia.example.test:19443\n')
            output = b''
            deadline = time.monotonic() + 15
            while b'manager install --https media.example.test:19443' not in output:
                self.assertLess(time.monotonic(), deadline, output.decode())
                if select.select([process.stdout], [], [], .1)[0]:
                    chunk = os.read(process.stdout.fileno(), 4096)
                    self.assertTrue(chunk, output.decode())
                    output += chunk
            os.write(master, b'continue-wizard\n')
            remaining, _ = process.communicate(timeout=15)
            output += remaining
            self.assertEqual(process.returncode, 0, output.decode())
            self.assertIn('请填写自己的公网域名', output.decode())
            self.assertIn(b'wizard-input continue-wizard', output)
            self.assert_location(self.home / 'mediadock')
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()

    def test_interactive_directory_prompt_preserves_wizard_input(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        process = subprocess.Popen(['sh', str(INSTALLER)], cwd=self.cwd, env=self.env,
                                   stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        os.close(slave)
        try:
            output = b''
            deadline = time.monotonic() + 15
            while '请输入安装目录'.encode() not in output:
                self.assertLess(time.monotonic(), deadline, output.decode())
                if select.select([process.stdout], [], [], .1)[0]:
                    chunk = os.read(process.stdout.fileno(), 4096)
                    self.assertTrue(chunk, output.decode())
                    output += chunk
            root = self.root / 'interactive custom directory'
            os.write(master, (str(root) + '\ncontinue-wizard\n').encode())
            remaining, _ = process.communicate(timeout=15)
            output += remaining
            self.assertEqual(process.returncode, 0, output.decode())
            self.assertIn(b'wizard-input continue-wizard', output)
            self.assert_location(root)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
