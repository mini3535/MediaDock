"""Read public structured metadata, without executing scripts or using platform credentials."""
from __future__ import annotations

import json
import re
from urllib.parse import unquote, urlsplit

from .media import MAX_PICTURES, MEGABYTE, public_link


class MediaError(Exception):
    pass


def https(url):
    if not isinstance(url, str) or len(url) > 16384 or any(c.isspace() or ord(c) < 32 for c in url):
        return False
    try:
        link = urlsplit(url)
        return bool(link.hostname and link.scheme == 'https' and link.username is None and link.port in (None, 443))
    except ValueError:
        return False


def pick(value):
    if isinstance(value, dict):
        return pick(value.get('url') or value.get('urlList') or value.get('url_list') or [])
    if isinstance(value, list):
        return next((url for url in map(pick, value) if url), '')
    return value if https(value) else ''


def find(data, key):
    stack = [data]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if item.get(key):
                return item[key]
            stack.extend(reversed(item.values()))
        elif isinstance(item, list):
            stack.extend(reversed(item))
    return None


def picture_set(items, title, author):
    images = list(dict.fromkeys(url for url in map(pick, items) if url))
    if len(images) > MAX_PICTURES:
        raise MediaError('pictures')
    if not images:
        return None
    return {'title': title or '图集', 'uploader': author, 'images': images, 'thumbnail': images[0]}


def kuaishou(page):
    match = re.search(r'window\.INIT_STATE\s*=\s*', page)
    if not match:
        raise MediaError('unknown')
    photo = find(json.JSONDecoder().raw_decode(page, match.end())[0], 'photo')
    if not isinstance(photo, dict):
        raise MediaError('unknown')
    title = photo.get('caption') or '快手作品'
    author = photo.get('userName') or ''
    album = photo.get('atlas') or photo.get('images') or []
    if isinstance(album, dict):
        album = album.get('list') or album.get('images') or []
    if isinstance(album, list) and album:
        gallery = picture_set(album, title, author)
        if gallery:
            return gallery
    entries = []
    for track in (photo.get('manifest') or {}).get('adaptationSet') or []:
        for item in track.get('representation') or []:
            source = pick(item) or pick(item.get('backupUrl'))
            if source:
                entries.append({'url': source, 'ext': 'mp4', 'height': item.get('height') or photo.get('height'),
                                'width': item.get('width') or photo.get('width'), 'filesize': item.get('fileSize'),
                                'vcodec': item.get('videoCodec') or 'h264', 'acodec': 'aac'})
    if not entries:
        for item in photo.get('mainMvUrls') or []:
            if pick(item):
                entries.append({'url': pick(item), 'ext': 'mp4', 'height': photo.get('height'), 'vcodec': 'h264', 'acodec': 'aac'})
    if not entries:
        raise MediaError('format')
    return {'title': title, 'uploader': author, 'formats': entries, 'thumbnail': pick(photo.get('coverUrls')),
            'http_headers': {'Referer': 'https://www.kuaishou.com/'}}


def gallery(page, platform, url):
    if platform == '小红书':
        from yt_dlp.utils import js_to_json
        match = re.search(r'window\.__INITIAL_STATE__\s*=\s*(.+?)\s*;?\s*</script>', page, re.S)
        if not match:
            return None
        data = json.loads(js_to_json(match[1]))
        notes = data.get('note', {}).get('noteDetailMap', {})
        identity = urlsplit(url).path.rstrip('/').split('/')[-1]
        item = notes.get(identity, {}).get('note') or {}
        if item.get('video') or item.get('type') == 'video':
            return None
        return picture_set((pick(p.get('urlDefault')) or pick(p.get('urlPre')) or pick(p.get('infoList'))
                            for p in item.get('imageList') or []), item.get('title'), (item.get('user') or {}).get('nickname'))
    if platform not in ('TikTok', '抖音'):
        return None
    match = re.search(r'<script[^>]+id=["\'](?:__UNIVERSAL_DATA_FOR_REHYDRATION__|SIGI_STATE|RENDER_DATA)["\'][^>]*>(.*?)</script>', page, re.S)
    if not match:
        return None
    text = match[1].strip()
    data = json.loads(unquote(text) if text.startswith('%') else text)
    item = find(data, 'itemStruct') or find(data, 'awemeDetail') or find(data, 'aweme_detail')
    if not isinstance(item, dict):
        return None
    pictures = (item.get('imagePost') or {}).get('images') or item.get('images') or []
    return picture_set((p.get('imageURL') or p.get('displayImage') or p for p in pictures),
                       item.get('desc'), (item.get('author') or {}).get('nickname'))


def page_info(downloader, url, platform, output):
    from yt_dlp.networking import Request
    host, path = urlsplit(url).hostname, urlsplit(url).path
    short = host in ('b23.tv', 'v.douyin.com', 'xhslink.com', 'www.xhslink.com', 'vt.tiktok.com', 'vm.tiktok.com')
    photos = platform == '小红书' or (platform in ('抖音', 'TikTok') and
                                  (short or '/photo/' in path or '/note/' in path or output == 'zip'))
    if platform != '快手' and not short and not photos:
        return url, None
    headers = {'Accept-Language': 'zh-CN,zh;q=0.9'}
    if platform == '快手':
        headers.update({'User-Agent': 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148',
                        'Referer': 'https://www.kuaishou.com/'})
        match = re.search(r'/(?:short-video|fw/photo)/([0-9A-Za-z_-]+)', path)
        if match:
            url = 'https://www.kuaishou.com/short-video/' + match[1]
    with downloader.urlopen(Request(url, headers=headers)) as response:
        resolved, label, _ = public_link(response.url)
        if label != platform:
            raise MediaError('invalid')
        if not photos and platform != '快手':
            return resolved, None
        page = response.read(4 * MEGABYTE).decode('utf-8', errors='replace')
    if platform == '快手':
        return resolved, kuaishou(page)
    try:
        return resolved, gallery(page, platform, resolved)
    except (TypeError, ValueError, AttributeError):
        return resolved, None
