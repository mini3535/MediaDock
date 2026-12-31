"""One download per process, with restricted network and filesystem usage."""
from __future__ import annotations

import errno
import ipaddress
import json
import os
import resource
import socket
import sys
import time
from zipfile import ZipFile
from pathlib import Path

from .media import (MAX_BYTES, MAX_PICTURES, MEGABYTE, OUTPUTS, PROFILES,
                    image_kind, public_link, valid_header)
from .public_pages import MediaError, https, page_info


def outbound_only(event, args):
    if event == 'socket.connect':
        sock, address = args
        if sock.family not in (socket.AF_INET, socket.AF_INET6):
            raise PermissionError('Unsupported address family')
        host, port = address[:2]
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            raise PermissionError('Address must be resolved before connecting') from None
        addr = getattr(addr, 'ipv4_mapped', None) or addr
        if port not in (80, 443) or not addr.is_global or addr.is_multicast or addr.is_reserved:
            raise PermissionError('Only public media endpoints are allowed')
    if event in ('subprocess.Popen', 'os.system', 'os.exec', 'os.posix_spawn', 'os.fork', 'os.forkpty'):
        raise PermissionError('External downloaders are disabled')


class Quiet:
    def debug(self, message):
        pass

    warning = error = debug


def single_video(downloader_base):
    class PublicDownloader(downloader_base):
        def get_info_extractor(self, ie_key):
            if ie_key not in self._ies:
                raise ValueError('Unsupported extractor')
            return super().get_info_extractor(ie_key)

        def build_request_director(self, handlers, preferences=None):
            # This Python handler connects through audited standard-library sockets.
            return super().build_request_director([h for h in handlers if h.RH_KEY == 'Urllib'], preferences)

        def process_ie_result(self, result, download=True, extra_info=None):
            kind = result.get('_type', 'video')
            if (kind not in ('video', 'url', 'url_transparent') or result.get('is_live') or
                    result.get('live_status') in ('is_live', 'is_upcoming', 'post_live') or
                    result.get('section_start') is not None or result.get('section_end') is not None):
                raise MediaError('single')
            result.pop('additional_urls', None)
            return super().process_ie_result(result, download, extra_info)

    return PublicDownloader


def clean(value, fallback):
    return ''.join(c for c in str(value or '') if c.isprintable() and c not in '\\/:*?"<>|').strip()[:100] or fallback


def amount(value):
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def file_size(item):
    return amount(item.get('filesize') or item.get('filesize_approx'))


def candidates(result):
    """Pair only compatible direct HTTPS files. Never pass network URLs to FFmpeg."""
    raw = result.get('formats') or [result]
    selected = [item for item in raw if isinstance(item, dict) and https(item.get('url'))
                and not item.get('has_drm') and not item.get('fragments')
                and item.get('protocol') in (None, 'https') and item.get('ext') in ('mp4', 'm4a', 'webm')]
    audio = {}
    for item in selected:
        if item.get('vcodec') == 'none' and item.get('acodec') != 'none':
            ext = 'mp4' if item['ext'] == 'm4a' else item['ext']
            if ext not in audio or amount(item.get('abr')) > amount(audio[ext].get('abr')):
                audio[ext] = item
    found = []
    for item in selected:
        kind = item['ext']
        if kind not in ('mp4', 'webm') or item.get('vcodec') == 'none':
            continue
        tracks = [item]
        if item.get('acodec') == 'none':
            if kind not in audio:
                continue
            tracks.append(audio[kind])
        sizes = [file_size(f) for f in tracks]
        total = sum(sizes) if all(sizes) or sum(sizes) > MAX_BYTES else 0
        found.append(({'format': kind, 'height': amount(item.get('height')), 'size': total,
                       'estimated': not all(amount(f.get('filesize')) for f in tracks), 'merge': len(tracks) == 2}, tracks))
    return sorted(found, key=lambda item: (item[0]['height'], item[0]['format'] == 'mp4', not item[0]['merge'],
                                          amount(item[1][0].get('tbr'))), reverse=True)


def preview_rows(options):
    # For the same resolution, prefer a usable stream over a higher-bitrate oversized one.
    rows = {}
    for row, _ in options:
        key = row['format'], row['height']
        if key not in rows or (rows[key]['size'] > MAX_BYTES >= row['size']):
            rows[key] = row
    return sorted(rows.values(), key=lambda row: row['size'] > MAX_BYTES)[:20]


def choose(options, profile, output, *, exact=False):
    cap = None if profile == 'auto' else int(profile)
    matches = [(row, tracks) for row, tracks in options if (output == 'auto' or row['format'] == output)
               and (row['height'] == (cap or 0) if exact else not cap or 0 < row['height'] <= cap)]
    for row, tracks in matches:
        if row['size'] <= MAX_BYTES and all(amount(t.get('filesize')) <= MAX_BYTES for t in tracks):
            return row, tracks
    raise MediaError('limit' if matches else 'changed' if exact else 'format')


def write_json(name, data):
    temp = Path(name + '.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=True, allow_nan=False), encoding='utf-8')
    temp.replace(name)


class Transfer:
    def __init__(self, downloader, total=0):
        self.downloader = downloader
        self.total = total
        self.received = 0
        self.start = time.monotonic()
        self.last = 0

    def update(self, force=False):
        now = time.monotonic()
        if force or now - self.last >= .4:
            self.last = now
            speed = self.received / max(now - self.start, .01)
            eta = int((self.total - self.received) / speed) if speed and self.total > self.received else None
            write_json('progress.json', {'received': self.received, 'total': self.total, 'eta': eta})

    def stream(self, url, output, headers, *, single=False, picture=False):
        from yt_dlp.networking import Request
        if not https(url):
            raise MediaError('format')
        safe = {k: v for k, v in headers.items() if k.lower() in ('user-agent', 'referer', 'accept-language', 'origin')}
        with self.downloader.urlopen(Request(url, headers=safe)) as response:
            if not https(response.url):
                raise MediaError('invalid')
            length = amount(response.headers.get('Content-Length'))
            if length + self.received > MAX_BYTES:
                raise MediaError('limit')
            if single and length:
                self.total = length
            count = 0
            while chunk := response.read(128 * 1024):
                count += len(chunk)
                self.received += len(chunk)
                if self.received > MAX_BYTES or (picture and count > 16 * MEGABYTE):
                    raise MediaError('limit')
                output.write(chunk)
                self.update()
            if not count or (length and count != length):
                raise MediaError('invalid')
            self.update(True)


def gallery_zip(downloader, pictures, headers):
    if len(pictures) > MAX_PICTURES:
        raise MediaError('pictures')
    transfer = Transfer(downloader)
    with ZipFile('media.zip', 'x') as bundle:
        for number, source in enumerate(pictures, 1):
            picture = Path('picture.tmp')
            with picture.open('wb') as output:
                transfer.stream(source, output, headers, picture=True)
            with picture.open('rb') as stream:
                extension = image_kind(stream.read(16))
            if not extension:
                raise MediaError('invalid')
            bundle.write(picture, f'image-{number:02d}.{extension}')
            picture.unlink()
    if Path('media.zip').stat().st_size > MAX_BYTES:
        raise MediaError('limit')


def thumbnail(downloader, url):
    if not https(url):
        return False
    try:
        with downloader.urlopen(url) as response:
            if not https(response.url):
                return False
            content = response.read(2 * MEGABYTE + 1)
        if len(content) <= 2 * MEGABYTE and image_kind(content[:16]):
            Path('cover').write_bytes(content)
            return True
    except Exception:
        # Failure to retrieve an optional cover must not hide otherwise useful metadata.
        pass
    return False


def download(url, profile, output='auto', action='download'):
    url, platform, extractors = public_link(url)
    if (profile not in PROFILES and not (profile.isdecimal() and 1 <= int(profile) <= 9999)) or output not in OUTPUTS or action not in ('preview', 'download', 'selected'):
        raise MediaError('format')
    from yt_dlp import YoutubeDL
    options = {
        'allowed_extractors': extractors, 'format': 'bestvideo*/best', 'noplaylist': True,
        'ignore_no_formats_error': True, 'max_filesize': MAX_BYTES, 'socket_timeout': 12,
        'retries': 1, 'fragment_retries': 0, 'cachedir': False, 'proxy': '', 'quiet': True,
        'noprogress': True, 'logger': Quiet(), 'no_warnings': True, 'enable_file_urls': False,
        'remote_components': [], 'js_runtimes': {}, 'postprocessors': [], 'fixup': 'never', 'overwrites': False,
    }
    with single_video(YoutubeDL)(options) as downloader:
        url, result = page_info(downloader, url, platform, output)
        if not result:
            if not extractors:
                raise MediaError('format')
            result = downloader.extract_info(url, download=False)
        if not isinstance(result, dict) or result.get('is_live') or result.get('_type', 'video') != 'video':
            raise MediaError('single')
        headers = result.get('http_headers') or {}
        pictures = result.get('images') or []
        meta = {'title': clean(result.get('title'), platform + ' 作品'),
                'author': clean(result.get('uploader') or result.get('channel') or result.get('uploader_id'), ''),
                'pictures': len(pictures), 'duration': amount(result.get('duration'))}
        choices = candidates(result) if not pictures else []
        if action == 'preview':
            rows = preview_rows(choices)
            if pictures:
                rows = [{'format': 'zip', 'size': 0, 'height': 0, 'merge': False, 'estimated': False}]
            if not rows:
                raise MediaError('format')
            meta.update(choices=rows, cover=thumbnail(downloader, result.get('thumbnail')))
        elif pictures:
            if output not in ('auto', 'zip'):
                raise MediaError('format')
            gallery_zip(downloader, pictures, headers)
            meta['format'] = 'zip'
        else:
            if output == 'zip':
                raise MediaError('album')
            row, tracks = choose(choices, profile, output, exact=action == 'selected')
            meta.update(format=row['format'], height=row['height'], merge=row['merge'])
            transfer = Transfer(downloader, row['size'])
            for index, track in enumerate(tracks):
                name = ('video.track', 'audio.track')[index] if row['merge'] else 'media.' + row['format']
                with Path(name).open('xb') as file:
                    transfer.stream(track['url'], file, track.get('http_headers') or headers, single=not row['merge'])
                with Path(name).open('rb') as file:
                    if not valid_header(file.read(16), row['format']):
                        raise MediaError('invalid')
        write_json('result.json', meta)
        return 0


def main():
    os.environ['YTDLP_NO_PLUGINS'] = '1'
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    limit = MAX_BYTES + 4 * MEGABYTE
    resource.setrlimit(resource.RLIMIT_FSIZE, (min(soft, limit) if soft != resource.RLIM_INFINITY else limit, hard))
    if sys.platform == 'linux':
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        budget = 768 * MEGABYTE
        resource.setrlimit(resource.RLIMIT_AS, (min(soft, budget) if soft != resource.RLIM_INFINITY else budget, hard))
    sys.addaudithook(outbound_only)
    return download(*sys.argv[1:])


def error_code(error):
    if isinstance(error, MediaError):
        return str(error)
    if isinstance(error, OSError) and error.errno == errno.ENOSPC:
        return 'disk'
    text = str(error).lower()
    if 'login required' in text or 'sign in' in text or 'private video' in text or 'requires login' in text:
        return 'private'
    if isinstance(error, (ConnectionError, TimeoutError, socket.gaierror)) or any(
            word in text for word in ('timed out', 'failed to resolve', 'connection refused', 'network is unreachable')):
        return 'network'
    if 'format is not available' in text:
        return 'format'
    return 'unknown'


if __name__ == '__main__':
    try:
        status = main()
    except Exception as error:
        write_json('result.json', {'error': error_code(error)})
        status = 1
    raise SystemExit(status)
