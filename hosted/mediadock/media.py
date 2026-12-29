"""Public-link presets and the isolated downloader process."""
from __future__ import annotations

import re
import sys
from urllib.parse import urlsplit, urlunsplit

MEGABYTE = 1024 ** 2
MAX_BYTES = 128 * MEGABYTE
PROFILES = {'auto': '', '720': '[height<=720]', '480': '[height<=480]'}
PLATFORMS = {
    'YouTube': (('youtube.com', 'youtu.be'), ('youtube',)),
    'Bilibili': (('bilibili.com', 'b23.tv'), ('bilibili', 'bilibiliplayer')),
    '抖音': (('douyin.com',), ('douyin',)),
    'TikTok': (('tiktok.com',), ('tiktok', r'vm.tiktok')),
    'X': (('x.com', 'twitter.com'), ('twitter',)),
    'Instagram': (('instagram.com',), ('instagram',)),
}


def public_link(value: str):
    if not isinstance(value, str):
        raise ValueError('请输入完整的视频网址。')
    value = value.strip()
    if (not value or len(value) > 2048 or chr(92) in value or
            any(ord(c) < 33 or ord(c) == 127 or c.isspace() for c in value)):
        raise ValueError('请粘贴一个完整网址，去掉分享文案。')
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ''
        if (parsed.scheme != 'https' or parsed.username is not None or
                parsed.port not in (None, 443) or not re.fullmatch(r'[a-z0-9.-]+', host)):
            raise ValueError
    except ValueError:
        raise ValueError('请使用支持平台的 HTTPS 视频网址。') from None
    for label, (domains, extractors) in PLATFORMS.items():
        if any(host == domain or host.endswith('.' + domain) for domain in domains):
            return urlunsplit(('https', host, parsed.path, parsed.query, '')), label, extractors
    raise ValueError('这个平台还未启用。')


def worker_command(url, profile):
    return [sys.executable, '-m', 'mediadock.worker', url, profile]
