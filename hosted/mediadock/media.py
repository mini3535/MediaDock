"""Public platform allowlist and the task process interface."""
from __future__ import annotations

import re
import sys
from urllib.parse import urlsplit, urlunsplit

MEGABYTE = 1024 ** 2
MAX_BYTES = 128 * MEGABYTE
MAX_PICTURES = 30
PROFILES = {'auto': None, '2160': 2160, '1440': 1440, '1080': 1080, '720': 720, '480': 480, '360': 360}
OUTPUTS = {'auto', 'mp4', 'webm', 'zip'}
MIME = {'mp4': 'video/mp4', 'webm': 'video/webm', 'zip': 'application/zip'}
PLATFORMS = {
    'YouTube': (('youtube.com', 'youtu.be'), ('youtube',)),
    'Bilibili': (('bilibili.com', 'b23.tv'), ('bilibili', 'bilibiliplayer')),
    '抖音': (('douyin.com',), ('douyin',)),
    'TikTok': (('tiktok.com',), ('tiktok', r'vm\.tiktok')),
    'X': (('x.com', 'twitter.com'), ('twitter',)),
    'Instagram': (('instagram.com',), ('instagram',)),
    '快手': (('kuaishou.com', 'gifshow.com', 'kwai.com'), ()),
    '小红书': (('xiaohongshu.com', 'xhslink.com'), ('xiaohongshu',)),
    '微博': (('weibo.com', 'weibo.cn'), ('weibo', 'weibovideo')),
    'Vimeo': (('vimeo.com',), ('vimeo',)),
    'Dailymotion': (('dailymotion.com', 'dai.ly'), ('dailymotion',)),
    'Facebook': (('facebook.com', 'fb.watch'), ('facebook', 'facebook:reel', 'facebookredirecturl')),
    'Reddit': (('reddit.com', 'redditmedia.com'), ('reddit',)),
    'Pinterest': (('pinterest.com',), ('pinterest',)),
    'Snapchat': (('snapchat.com',), ('snapchatspotlight',)),
    'Twitch': (('twitch.tv',), ('twitch:clips', 'twitch:vod')),
}
MESSAGES = {
    'unknown': '暂时无法取得作品，请确认链接能公开打开，稍后重试。',
    'timeout': '处理超过 4 分钟，请降低清晰度或稍后再试。',
    'network': '连接视频平台失败，请稍后再试。多次失败请让管理员检查服务器网络。',
    'limit': '文件超过 128 MiB，请换较低清晰度或更短的作品。',
    'format': '当前条件下没有兼容格式，请先预览再选其他画质，或改用自动格式。',
    'changed': '平台已不再提供刚才选择的格式或清晰度，请点“换画质”重新预览。',
    'single': '暂不支持直播、合集或播放列表，请粘贴单个已发布作品的链接。',
    'private': '平台要求登录或限制了访问，请换一个可公开查看且已获授权的作品。',
    'album': '没有找到可打包的公开图片，请确认是图集作品，或改用自动格式。',
    'pictures': f'这个图集超过 {MAX_PICTURES} 张，请换较小的图集。',
    'merge': '音视频合并失败，请尝试其他格式或较低清晰度。',
    'quota': '今天的额度已用完，请在北京时间零点后重试。',
    'account': '暂时无法确认账号状态，请重新登录后再试。',
    'invalid': '收到的文件不完整或格式不匹配，请重试或换一个清晰度。',
    'disk': '服务器剩余空间不足，请稍后重试或联系管理员。',
}


def public_link(value: str):
    if not isinstance(value, str):
        raise ValueError('请输入完整的视频网址。')
    value = value.strip()
    if (not value or len(value) > 2048 or chr(92) in value or
            any(ord(c) < 33 or ord(c) == 127 or c.isspace() for c in value)):
        raise ValueError('请输入单个作品的 HTTPS 链接。')
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ''
        if (parsed.scheme != 'https' or parsed.username is not None or parsed.port not in (None, 443)
                or not re.fullmatch(r'[a-z0-9.-]+', host) or '..' in host or host.startswith('.')):
            raise ValueError
    except ValueError:
        raise ValueError('请使用支持平台的 HTTPS 作品网址。') from None
    for label, (domains, extractors) in PLATFORMS.items():
        if any(host == domain or host.endswith('.' + domain) for domain in domains):
            return urlunsplit(('https', host, parsed.path, parsed.query, '')), label, extractors
    raise ValueError('这个平台还未启用，请换一个支持的平台。')


def links(text):
    choices = {}
    for match in re.finditer(r'''https://[^\s<>“”「」『』【】《》，。！？、；：\u4e00-\u9fff"']+''', text, re.I):
        try:
            value = match[0].rstrip('.,;!?)]}）…')
            url, platform, _ = public_link(value)
        except ValueError:
            continue
        choices[url] = platform
        if len(choices) >= 10:
            break
    return [{'url': url, 'platform': platform} for url, platform in choices.items()]


def worker_command(url, profile, output='auto', preview=False, exact=False):
    action = 'preview' if preview else 'selected' if exact else 'download'
    return [sys.executable, '-m', 'mediadock.worker', url, profile, output, action]


def image_kind(header):
    if header.startswith(b'\xff\xd8\xff'):
        return 'jpg'
    if header.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if header.startswith(b'RIFF') and header[8:12] == b'WEBP':
        return 'webp'
    return None


def valid_header(header, extension):
    return ((extension == 'mp4' and header[4:8] == b'ftyp') or
            (extension == 'webm' and header.startswith(b'\x1aE\xdf\xa3')) or
            (extension == 'zip' and header.startswith(b'PK\x03\x04')))
