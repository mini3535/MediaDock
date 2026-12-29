"""One download per process, with restricted network and filesystem usage."""
from __future__ import annotations

import ipaddress
import json
import os
import resource
import socket
import sys
from pathlib import Path

from .media import MAX_BYTES, PROFILES, public_link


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
                raise ValueError('Expected one complete video')
            result.pop('additional_urls', None)
            return super().process_ie_result(result, download, extra_info)

    return PublicDownloader


def download(url, profile):
    url, _, extractors = public_link(url)
    height = PROFILES[profile]
    from yt_dlp import YoutubeDL

    options = {
        'allowed_extractors': extractors,
        'format': f'b[protocol=https][vcodec!=none][acodec!=none][ext=mp4]{height}',
        'outtmpl': 'media.%(ext)s',
        'noplaylist': True,
        'max_filesize': MAX_BYTES, 'socket_timeout': 12,
        'retries': 1, 'fragment_retries': 0, 'cachedir': False,
        'proxy': '', 'quiet': True, 'noprogress': True, 'logger': Quiet(),
        'no_warnings': True, 'enable_file_urls': False,
        'remote_components': [], 'js_runtimes': {},
        'postprocessors': [], 'fixup': 'never', 'overwrites': False,
    }
    with single_video(YoutubeDL)(options) as downloader:
        result = downloader.extract_info(url, download=True)
        title = result.get('title') if isinstance(result, dict) else None
    file = Path('media.mp4')
    if not file.is_file() or not 0 < file.stat().st_size <= MAX_BYTES:
        return 1
    with file.open('rb') as stream:
        if stream.read(12)[4:8] != b'ftyp':
            return 1
    name = ''.join(c for c in str(title or 'video') if c.isprintable() and c != chr(92) and c not in '/:*?"<>|').strip()
    Path('result.json').write_text(json.dumps({'title': name[:100] or 'video'}, ensure_ascii=True), encoding='utf-8')
    return 0


def main():
    os.environ['YTDLP_NO_PLUGINS'] = '1'
    limit = MAX_BYTES + 4 * 1024 ** 2
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    if soft != resource.RLIM_INFINITY:
        limit = min(soft, limit)
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, hard))
    sys.addaudithook(outbound_only)
    return download(*sys.argv[1:])


if __name__ == '__main__':
    try:
        status = main()
    except Exception:
        status = 1
    raise SystemExit(status)
