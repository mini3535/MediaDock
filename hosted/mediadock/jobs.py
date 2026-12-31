"""Per-member jobs, bounded temporary storage, and a local-only track muxer."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from zipfile import BadZipFile, ZipFile, ZIP_STORED

from .auth import AuthUnavailable
from .media import MAX_BYTES, MAX_PICTURES, MEGABYTE, MESSAGES, MIME, image_kind, valid_header, worker_command

TTL = 30 * 60
TIMEOUT = 240
MAX_JOBS = 16
MAX_PER_OWNER = 5
MAX_RUNNING = 2


def metadata(path, limit=8192):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        return {}
    try:
        result = json.loads(path.read_text(encoding='utf-8'))
        return result if isinstance(result, dict) else {}
    except (ValueError, OSError):
        return {}


def media_file(path, extension):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_BYTES:
        return False
    with path.open('rb') as stream:
        if not valid_header(stream.read(16), extension):
            return False
    if extension == 'zip':
        with ZipFile(path) as archive:
            if not 0 < len(archive.infolist()) <= MAX_PICTURES:
                return False
            for i, item in enumerate(archive.infolist(), 1):
                if item.compress_type != ZIP_STORED or not 0 < item.file_size <= 16 * MEGABYTE:
                    return False
                with archive.open(item) as content:
                    kind = image_kind(content.read(16))
                    if not kind or item.filename != f'image-{i:02d}.{kind}':
                        return False
    return True


def merge_command(extension, ffmpeg='ffmpeg'):
    if extension not in ('mp4', 'webm'):
        raise ValueError('Unknown video format')
    args = [ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error', '-n', '-max_alloc', '67108864']
    for name in ('video.track', 'audio.track'):
        args.extend(['-protocol_whitelist', 'file', '-threads', '1'])
        if extension == 'mp4':
            args.extend(['-f', 'mov', '-enable_drefs', '0', '-use_absolute_path', '0'])
        else:
            args.extend(['-f', 'matroska'])
        args += ['-i', name]
    return args + ['-map', '0:v:0', '-map', '1:a:0', '-map_metadata', '-1', '-map_chapters', '-1',
                   '-c', 'copy', '-fs', str(MAX_BYTES + 1), '-f', extension, 'media.' + extension]


@dataclass
class Job:
    id: str
    owner: str
    platform: str
    quality: str
    created: int
    directory: Path
    url: str = field(repr=False)
    output: str = 'auto'
    preview: bool = False
    exact: bool = False
    expires: float = 0
    status: str = 'running'
    phase: str = '解析作品'
    title: str = ''
    author: str = ''
    format: str = 'mp4'
    height: int = 0
    pictures: int = 0
    duration: int = 0
    size: int = 0
    readers: int = 0
    error: str = ''
    cover: bool = False
    choices: list = field(default_factory=list)
    cancelled: bool = False
    task: asyncio.Task | None = field(default=None, repr=False)
    process: asyncio.subprocess.Process | None = field(default=None, repr=False)

    @property
    def file(self):
        return self.directory / ('media.' + self.format)

    def public(self):
        result = {key: getattr(self, key) for key in ('id', 'platform', 'quality', 'created', 'status', 'title', 'author',
                  'size', 'output', 'format', 'height', 'pictures', 'duration', 'phase', 'cover', 'choices', 'preview')}
        if self.status == 'running':
            stats = metadata(self.directory / 'progress.json', 512)
            if stats:
                result.update({k: stats.get(k) for k in ('received', 'total', 'eta')
                               if type(stats.get(k)) is int and stats[k] >= 0})
                if self.phase == '解析作品':
                    result['phase'] = '正在接收文件'
        elif self.status == 'failed':
            result['error'] = MESSAGES.get(self.error, MESSAGES['unknown'])
        if self.expires:
            result['remaining'] = max(0, int(self.expires - time.monotonic()))
        return result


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

    def submit(self, owner, url, platform, quality, on_complete=None, *, output='auto', preview=False, exact=False):
        self.sweep()
        owned = [job for job in self.entries.values() if job.owner == owner]
        if any(job.status == 'running' for job in owned):
            raise AtCapacity('你已有正在处理的任务，请等它完成或先取消。')
        if sum(job.status == 'running' for job in self.entries.values()) >= MAX_RUNNING:
            raise AtCapacity('服务器正在处理其他任务，请稍后再试。')
        if shutil.disk_usage(self.directory).free < 5 * MAX_BYTES:
            raise AtCapacity(MESSAGES['disk'])
        if len(owned) >= MAX_PER_OWNER:
            old = next((job for job in owned if not job.readers and job.status != 'ready'), None)
            old = old or next((job for job in owned if not job.readers), None)
            if old is None:
                raise AtCapacity('正在取回文件，请稍后再试。')
            self.remove(old.id)
        if len(self.entries) >= MAX_JOBS:
            raise AtCapacity('服务器缓存已满，请稍后再试。')
        key = secrets.token_hex(16)
        directory = self.directory / key
        directory.mkdir(mode=0o700)
        job = self.entries[key] = Job(key, owner, platform, quality, int(time.time()), directory, url, output, preview, exact)
        task = job.task = asyncio.create_task(self.run(job, on_complete))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return job

    def cancel(self, job):
        if job.status != 'running' or job.phase == '确认下载额度':
            return False
        job.cancelled = True
        job.phase = '正在取消'
        if job.process and job.process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                job.process.kill()
        return True

    async def execute(self, job, command, env, deadline):
        if job.cancelled:
            return 1
        process = await asyncio.create_subprocess_exec(
            *command, cwd=job.directory, env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        job.process = process
        try:
            if job.cancelled:
                return 1
            return await asyncio.wait_for(process.wait(), max(.01, deadline - time.monotonic()))
        finally:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
            job.process = None

    async def run(self, job, on_complete):
        deadline = time.monotonic() + TIMEOUT
        try:
            base = str(Path(__file__).resolve().parents[1])
            env = {'PATH': os.defpath, 'PYTHONPATH': base, 'PYTHONNOUSERSITE': '1',
                   'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUTF8': '1', 'HOME': str(job.directory)}
            command = self.command(job.url, job.quality, job.output, job.preview, job.exact)
            code = await self.execute(job, command, env, deadline)
            info = metadata(job.directory / 'result.json')
            if code or not info or job.cancelled:
                job.error = info.get('error', 'unknown')
                return
            job.title = str(info.get('title') or '作品')[:100]
            job.author = str(info.get('author') or '')[:100]
            job.height = int(info.get('height') or 0)
            job.pictures = int(info.get('pictures') or 0)
            job.duration = int(info.get('duration') or 0)
            if job.preview:
                job.choices = [{k: row[k] for k in ('format', 'size', 'height', 'estimated', 'merge')}
                               for row in info.get('choices', [])[:20] if row.get('format') in MIME]
                if not job.choices:
                    job.error = 'format'
                    return
                cover = job.directory / 'cover'
                job.cover = bool(info.get('cover') and not cover.is_symlink() and cover.is_file() and cover.stat().st_size <= 2 * MEGABYTE)
                job.status = 'preview'
                return
            job.format = info.get('format', 'mp4')
            if job.format not in MIME:
                job.error = 'invalid'
                return
            if info.get('merge'):
                job.phase = '正在合并音视频'
                job.error = 'merge'
                tracks = [job.directory / name for name in ('video.track', 'audio.track')]
                if job.format not in ('mp4', 'webm') or not all(media_file(p, job.format) for p in tracks):
                    return
                if sum(p.stat().st_size for p in tracks) > MAX_BYTES:
                    job.error = 'limit'
                    return
                if await self.execute(job, merge_command(job.format), env, deadline) or job.cancelled:
                    return
                for track in tracks:
                    track.unlink()
            if not media_file(job.file, job.format):
                job.error = 'limit' if job.file.is_file() and job.file.stat().st_size > MAX_BYTES else 'invalid'
                return
            job.phase = '确认下载额度'
            if on_complete:
                result = await on_complete()
                if result != 'ok':
                    job.error = 'quota' if result == 'quota' else 'account'
                    return
            job.size = job.file.stat().st_size
            job.status = 'ready'
        except TimeoutError:
            job.error = 'timeout'
        except AuthUnavailable:
            job.error = 'account'
        except (OSError, ValueError, KeyError, TypeError, AttributeError, BadZipFile):
            job.error = job.error or 'unknown'
        finally:
            if job.status not in ('ready', 'preview'):
                job.status = 'cancelled' if job.cancelled else 'failed'
                shutil.rmtree(job.directory, ignore_errors=True)
            job.expires = time.monotonic() + TTL
            job.task = None

    def list(self, owner):
        self.sweep()
        return [job.public() for job in reversed(self.entries.values()) if job.owner == owner]

    def get(self, owner, key):
        self.sweep()
        job = self.entries.get(key)
        return job if job and job.owner == owner else None

    async def close(self):
        for job in self.entries.values():
            if job.status == 'running':
                self.cancel(job)
        await asyncio.gather(*self.tasks, return_exceptions=True)
