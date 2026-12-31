"""Verify a cold PocketBase backup on a copy before replacing any live files."""
from __future__ import annotations

import gzip
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tarfile
import tempfile


def extract(stream, target):
    # Accept only the ordinary files and directories produced by our tar command.
    # Apply our own permissions. Never restore links, devices or archive ownership.
    with gzip.GzipFile(fileobj=stream) as compressed:
        with tarfile.open(fileobj=compressed, mode='r|') as archive:
            for item in archive:
                path = Path(item.name)
                if (path.is_absolute() or '..' in path.parts or not (item.isfile() or item.isdir())
                        or item.issparse() or item.size < 0):
                    raise ValueError('备份中有不支持的文件。')
                destination = target / path
                if item.isdir():
                    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
                else:
                    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    with archive.extractfile(item) as source, destination.open('xb') as output:
                        shutil.copyfileobj(source, output)
                    destination.chmod(0o600)
        # Read through the gzip trailer to check for truncation or a bad checksum.
        while compressed.read(1024 * 1024):
            pass
    database = target / 'data.db'
    if not database.is_file():
        raise ValueError('备份缺少账号数据库。')
    connection = sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)
    try:
        if connection.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise ValueError('备份中的账号数据库损坏。')
        return connection.execute('SELECT COUNT(*) FROM members').fetchone()[0]
    finally:
        connection.close()


def verify(path):
    from .config import DeployError
    try:
        with tempfile.TemporaryDirectory() as directory, path.open('rb') as stream:
            return extract(stream, Path(directory))
    except (OSError, ValueError, EOFError, tarfile.TarError, sqlite3.Error) as error:
        raise DeployError('账号备份校验未通过。请检查备份完整性和剩余磁盘空间，现有账号保持不变。') from error


def restore(stream, root):
    # This entry point runs as the volume owner with the account service stopped.
    with tempfile.TemporaryDirectory(dir=root) as directory:
        scratch = Path(directory)
        incoming, outgoing = scratch / 'incoming', scratch / 'outgoing'
        incoming.mkdir()
        outgoing.mkdir()
        extract(stream, incoming)
        moved = []
        try:
            for item in list(root.iterdir()):
                if item != scratch:
                    item.rename(outgoing / item.name)
            for item in list(incoming.iterdir()):
                moved.append(item.rename(root / item.name))
        except BaseException:
            for item in moved:
                item.rename(incoming / item.name)
            for item in outgoing.iterdir():
                item.rename(root / item.name)
            raise


if __name__ == '__main__':
    os.umask(0o077)
    restore(sys.stdin.buffer, Path('/data'))
