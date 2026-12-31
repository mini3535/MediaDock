"""Private, complete snapshots of managed deployment files. Never touch data volumes."""
import json
import os
from pathlib import Path
import shutil
import tempfile

from .config import DeployError

FILES = ('.env', 'tls', 'acme', 'compose.auto.yaml', 'proxy', 'compose.dns.yaml')


class Snapshot:
    def __init__(self, hosted):
        self.hosted = Path(hosted)
        self.state = self.hosted / 'state/configuration'
        self.state.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.directory = Path(tempfile.mkdtemp(prefix='transaction-', dir=self.state))
        present = []
        for name in FILES:
            source = self.hosted / name
            if source.exists():
                present.append(name)
                self.copy(source, self.directory / name)
        (self.directory / 'manifest.json').write_text(json.dumps(present))
        for root, dirs, files in os.walk(self.directory):
            Path(root).chmod(0o700)
            for name in files:
                (Path(root) / name).chmod(0o600)

    @staticmethod
    def copy(source, destination):
        if source.is_dir():
            shutil.copytree(source, destination)
        else:
            shutil.copy2(source, destination)

    @classmethod
    def restore(cls, hosted, source):
        source, hosted = Path(source), Path(hosted)
        try:
            manifest = json.loads((source / 'manifest.json').read_text())
        except (OSError, ValueError) as error:
            raise DeployError('未找到可恢复的部署配置。') from error
        if not isinstance(manifest, list) or any(name not in FILES for name in manifest):
            raise DeployError('配置备份清单无效。')
        for name in manifest:
            if not (source / name).exists():
                raise DeployError('配置备份不完整，当前未修改配置。')
        for name in FILES:
            destination = hosted / name
            if destination.is_dir() and name in manifest and (source / name).is_dir():
                # Keep a running container's read-only directory mount attached.
                for child in destination.iterdir():
                    if child.is_dir() and not child.is_symlink():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
                shutil.copytree(source / name, destination, dirs_exist_ok=True)
                continue
            if destination.is_dir():
                shutil.rmtree(destination)
            else:
                destination.unlink(missing_ok=True)
            if name in manifest:
                cls.copy(source / name, destination)

    def commit(self):
        previous = self.state / 'previous'
        shutil.rmtree(previous, ignore_errors=True)
        self.directory.replace(previous)

    def discard(self):
        shutil.rmtree(self.directory, ignore_errors=True)


def configuration_lock(method):
    """Serialize configuration changes, including systemd certificate sync jobs."""
    import functools

    @functools.wraps(method)
    def guarded(self, *args, **kwargs):
        import fcntl
        directory = self.hosted / 'state'
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (directory / 'configuration.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise DeployError('另一个部署配置操作正在进行，请等待其完成后重试。') from error
            return method(self, *args, **kwargs)
    return guarded
