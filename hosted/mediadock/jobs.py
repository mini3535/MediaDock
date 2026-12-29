"""Per-user task registry and bounded temporary media files."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from .media import MAX_BYTES, worker_command

TTL = 30 * 60
TIMEOUT = 240
MAX_JOBS = 16
MAX_PER_OWNER = 5
MAX_RUNNING = 2


@dataclass
class Job:
    id: str
    owner: str
    platform: str
    quality: str
    created: int
    directory: Path
    expires: float = 0
    status: str = 'running'
    title: str = ''
    size: int = 0
    readers: int = 0

    @property
    def file(self):
        return self.directory / 'media.mp4'

    def public(self):
        return {key: getattr(self, key) for key in
                ('id', 'platform', 'quality', 'created', 'status', 'title', 'size')}


class AtCapacity(Exception):
    pass


class Jobs:
    def __init__(self, directory: Path, command=worker_command):
        self.directory, self.command = directory, command
        self.entries = {}
        self.tasks = set()

    def sweep(self):
        now = time.monotonic()
        for key, job in list(self.entries.items()):
            if job.status != 'running' and job.readers == 0 and job.expires <= now:
                self.remove(key)

    def remove(self, key):
        job = self.entries.pop(key)
        shutil.rmtree(job.directory, ignore_errors=True)

    def submit(self, owner, url, platform, quality):
        self.sweep()
        owned = [job for job in self.entries.values() if job.owner == owner]
        if any(job.status == 'running' for job in owned):
            raise AtCapacity('你已有正在处理的任务。')
        if sum(job.status == 'running' for job in self.entries.values()) >= MAX_RUNNING:
            raise AtCapacity('处理中的任务已满，请稍后再试。')
        if len(owned) >= MAX_PER_OWNER:
            old = next((job for job in owned if not job.readers), None)
            if old is None:
                raise AtCapacity('下载中的任务较多，请稍后再试。')
            self.remove(old.id)
        if len(self.entries) >= MAX_JOBS or shutil.disk_usage(self.directory).free < 4 * MAX_BYTES:
            raise AtCapacity('服务器缓存已满，请稍后再试。')
        key = secrets.token_hex(16)
        directory = self.directory / key
        directory.mkdir(mode=0o700)
        job = self.entries[key] = Job(key, owner, platform, quality, int(time.time()), directory)
        task = asyncio.create_task(self.run(job, url))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return job

    async def run(self, job, url):
        process = None
        try:
            # Build a minimal environment, keeping application credentials and proxy settings out.
            base = str(Path(__file__).resolve().parents[1])
            env = {'PATH': os.defpath, 'PYTHONPATH': base, 'PYTHONNOUSERSITE': '1',
                   'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUTF8': '1', 'HOME': str(job.directory)}
            process = await asyncio.create_subprocess_exec(
                *self.command(url, job.quality), cwd=job.directory, env=env,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL)
            code = await asyncio.wait_for(process.wait(), TIMEOUT)
            meta = job.directory / 'result.json'
            if code != 0 or not meta.is_file() or meta.stat().st_size > 4096:
                return
            if (not job.file.is_file() or job.file.is_symlink() or
                    not 0 < job.file.stat().st_size <= MAX_BYTES):
                return
            with job.file.open('rb') as stream:
                if stream.read(12)[4:8] != b'ftyp':
                    return
            info = json.loads(meta.read_text(encoding='utf-8'))
            job.title = str(info.get('title') or 'video')[:100]
            job.size = job.file.stat().st_size
            job.status = 'ready'
        except (OSError, ValueError, AttributeError, TimeoutError):
            pass
        finally:
            if process is not None and process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
            if job.status != 'ready':
                job.status = 'failed'
                shutil.rmtree(job.directory, ignore_errors=True)
            job.expires = time.monotonic() + TTL

    def list(self, owner):
        self.sweep()
        return [job.public() for job in reversed(self.entries.values()) if job.owner == owner]

    def get(self, owner, key):
        self.sweep()
        job = self.entries.get(key)
        return job if job and job.owner == owner else None

    async def close(self):
        for task in self.tasks.copy():
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
