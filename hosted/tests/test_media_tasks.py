"""No platform credentials or live media required."""
import asyncio
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from yt_dlp import YoutubeDL
from yt_dlp.networking import Response

from mediadock import jobs
from mediadock.jobs import AtCapacity, Jobs, media_file, merge_command
from mediadock.media import MAX_BYTES, MAX_PICTURES, links, public_link
from mediadock.public_pages import MediaError, gallery, kuaishou
from mediadock.worker import candidates, choose, download, gallery_zip, outbound_only, preview_rows, Transfer

MP4 = bytes.fromhex('000000146674797069736f6d0000000069736f6d')
FFMPEG = os.environ.get('FFMPEG_BIN') or shutil.which('ffmpeg')


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.folder)

    def test_extract_unique_links_and_ignore_unrelated_sites(self):
        choices = links('打开【https://www.bilibili.com/video/BV123】https://www.bilibili.com/video/BV123，'
                        '打开 https://v.kuaishou.com/a1/。 https://example.test/foo 复制 http://youtu.be/test')
        self.assertEqual([item['platform'] for item in choices], ['Bilibili', '快手'])
        self.assertEqual(choices[1]['url'], 'https://v.kuaishou.com/a1/')
        self.assertEqual(links('无链接'), [])
        self.assertEqual(links('https://example.org/other'), [])
        self.assertEqual(public_link('https://www.xiaohongshu.com/explore/abc')[1], '小红书')

    def test_media_worker_does_not_start_subprocesses_or_connect_to_internal_services(self):
        with self.assertRaises(PermissionError):
            outbound_only('subprocess.Popen', ())
        with socket.socket() as sock:
            for address in (('127.0.0.1', 443), ('192.168.2.1', 443), ('10.0.1.1', 80), ('8.8.8.8', 8090)):
                with self.subTest(address=address), self.assertRaises(PermissionError):
                    outbound_only('socket.connect', (sock, address))

    def test_kuaishou_public_metadata_preview_and_video(self):
        video = 'https://cdn.example.test/original.mp4'
        cover = 'https://cdn.example.test/cover.jpg'
        photo = {'caption': '海边散步', 'userName': '小王', 'coverUrls': [{'url': cover}], 'manifest': {'adaptationSet': [
            {'representation': [{'url': video, 'height': 720, 'fileSize': len(MP4)}]}]}}
        html = 'window.INIT_STATE = ' + json.dumps({'detail': {'photo': photo}}) + ';</script>'
        def fetch(_downloader, request):
            url = request if isinstance(request, str) else request.url
            content = {video: MP4, cover: b'\xff\xd8\xfftest'}.get(url, html.encode())
            return Response(io.BytesIO(content), url, {'Content-Length': str(len(content))})
        with patch.object(YoutubeDL, 'urlopen', fetch):
            source = 'https://www.kuaishou.com/short-video/example'
            download(source, 'auto', 'auto', 'preview')
            info = json.loads(Path('result.json').read_text())
            self.assertEqual((info['title'], info['author']), ('海边散步', '小王'))
            self.assertTrue(info['cover'])
            self.assertEqual(info['choices'][0]['height'], 720)
            self.assertNotIn(video, json.dumps(info))
            self.assertFalse(Path('media.mp4').exists())
            download(source, '720')
            self.assertEqual(Path('media.mp4').read_bytes(), MP4)
            self.assertEqual(json.loads(Path('progress.json').read_text())['received'], len(MP4))

    def test_kuaishou_and_tiktok_public_images(self):
        images = ['https://example.test/a.jpg', 'https://example.test/b.png']
        quick = kuaishou('window.INIT_STATE = ' + json.dumps({'photo': {'atlas': images}}))
        self.assertEqual(quick['images'], images)
        page = '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">' + json.dumps({'itemStruct': {
            'imagePost': {'images': [{'imageURL': {'urlList': [i]}} for i in images]}}}) + '</script>'
        self.assertEqual(gallery(page, 'TikTok', '')['images'], images)

    def test_rednote_album_is_not_a_video_cover(self):
        media = 'https://example.test/image.png'
        def page(video):
            return 'window.__INITIAL_STATE__=' + json.dumps({'note': {'noteDetailMap': {'abc': {'note': {
                'title': '相册', 'video': video, 'imageList': [{'urlDefault': media}], 'user': {'nickname': '作者'}}}}}}) + ';</script>'
        url = 'https://www.xiaohongshu.com/explore/abc'
        album = gallery(page(None), '小红书', url)
        self.assertEqual(album['images'], [media])
        self.assertEqual(album['uploader'], '作者')
        self.assertIsNone(gallery(page({'media': {}}), '小红书', url))

    def test_gallery_packaging_checks_type_and_number(self):
        class Fetch:
            def urlopen(self, request):
                content = b'\xff\xd8\xfffixture' if 'jpg' in request.url else b'\x89PNG\r\n\x1a\nfixture'
                return Response(io.BytesIO(content), request.url, {})
        gallery_zip(Fetch(), ['https://test.example/p.jpg', 'https://test.example/b.png'], {})
        with ZipFile('media.zip') as archive:
            self.assertEqual(archive.namelist(), ['image-01.jpg', 'image-02.png'])
        self.assertTrue(media_file(Path('media.zip'), 'zip'))
        with self.assertRaisesRegex(MediaError, 'pictures'):
            gallery_zip(Fetch(), ['https://example.test/a.jpg'] * (MAX_PICTURES + 1), {})

    def test_reject_unsupported_or_oversize_responses(self):
        class Fetch:
            def urlopen(self, request):
                return Response(io.BytesIO(b'html'), request.url, {'Content-Length': str(MAX_BYTES + 1)})
        with self.assertRaisesRegex(MediaError, 'limit'):
            Transfer(Fetch()).stream('https://test.example/file.mp4', io.BytesIO(), {})
        with self.assertRaisesRegex(MediaError, 'format'):
            Transfer(Fetch()).stream('http://test.example/file.mp4', io.BytesIO(), {})

    def test_bounded_format_selection_and_separate_tracks(self):
        base = {'url': 'https://example.test/video', 'height': 720, 'ext': 'mp4', 'filesize': 32000}
        formats = [base, base | {'height': 1080, 'acodec': 'none'},
                   base | {'ext': 'm4a', 'vcodec': 'none', 'filesize': 1024},
                   base | {'height': 2160, 'filesize': MAX_BYTES + 10},
                   base | {'height': 1080, 'protocol': 'm3u8_native'}, base | {'has_drm': True},
                   base | {'height': 1440, 'url': 'http://example.test/video'}, base | {'height': 360, 'ext': 'webm'}]
        options = candidates({'formats': formats})
        self.assertEqual(len(options), 4)
        meta, tracks = choose(options, 'auto', 'auto')
        self.assertTrue(meta['merge'])
        self.assertEqual(len(tracks), 2)
        self.assertEqual(meta['size'], 33024)
        self.assertEqual(choose(options, '720', 'mp4')[0]['height'], 720)
        self.assertEqual(choose(options, 'auto', 'webm')[0]['height'], 360)
        with self.assertRaisesRegex(MediaError, 'limit'):
            choose(options[:1], 'auto', 'mp4')
        with self.assertRaisesRegex(MediaError, 'format'):
            choose(options, '480', 'mp4')

    def test_preview_selection_never_silently_changes_resolution(self):
        base = {'url': 'https://example.test/media', 'ext': 'mp4', 'filesize': 5000, 'height': 480}
        options = candidates({'formats': [base, base | {'height': 720, 'filesize': MAX_BYTES + 1}]})
        self.assertEqual(choose(options, '720', 'mp4')[0]['height'], 480)
        with self.assertRaisesRegex(MediaError, 'limit'):
            choose(options, '720', 'mp4', exact=True)
        with self.assertRaisesRegex(MediaError, 'changed'):
            choose(options, '1080', 'mp4', exact=True)
        self.assertEqual(choose(options, '480', 'mp4', exact=True)[0]['height'], 480)

    def test_preview_shows_usable_alternative_for_same_quality(self):
        base = {'url': 'https://example.test/media', 'ext': 'mp4', 'filesize': 31000, 'height': 720}
        options = candidates({'formats': [base | {'tbr': 5000, 'filesize': MAX_BYTES + 1}, base,
                                          base | {'height': 1080, 'filesize': MAX_BYTES + 1}]})
        self.assertEqual([item['height'] for item in preview_rows(options)], [720, 1080])
        self.assertEqual(preview_rows(options)[0], choose(options, '720', 'mp4', exact=True)[0])

    @unittest.skipUnless(FFMPEG, 'ffmpeg is needed for a real mux test')
    def test_mux_local_video_with_silent_audio_mp4_and_webm(self):
        for kind, vcodec, acodec in (('mp4', 'mpeg4', 'aac'), ('webm', 'libvpx-vp9', 'libopus')):
            with self.subTest(kind=kind):
                def run(*args):
                    result = subprocess.run(args, capture_output=True, timeout=20)
                    self.assertEqual(result.returncode, 0, result.stderr.decode())
                run(FFMPEG, '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=green:s=128x96:r=10:d=1',
                    '-an', '-c:v', vcodec, '-threads', '1', '-f', kind, 'video.track')
                run(FFMPEG, '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=mono',
                    '-t', '1', '-c:a', acodec, '-f', kind, 'audio.track')
                args = merge_command(kind, FFMPEG)
                self.assertNotIn('http', ' '.join(args))
                run(*args)
                self.assertTrue(media_file(Path('media.' + kind), kind))
                run(FFMPEG, '-v', 'error', '-i', 'media.' + kind, '-map', '0:v:0', '-map', '0:a:0', '-f', 'null', '-')


class JobTests(unittest.IsolatedAsyncioTestCase):
    async def test_immediate_cancel_per_user_and_timeout(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        registry = Jobs(directory, lambda *args: [sys.executable, '-c', 'import time; time.sleep(20)'])
        self.addAsyncCleanup(registry.close)
        first = registry.submit('one', 'private-url', 'YouTube', 'auto')
        with self.assertRaises(AtCapacity):
            registry.submit('one', 'private-url', 'YouTube', 'auto')
        self.assertNotIn('private-url', str(first.public()))
        self.assertIsNone(registry.get('two', first.id))
        self.assertTrue(registry.cancel(first))
        await first.task
        self.assertEqual(first.status, 'cancelled')
        self.assertFalse(first.directory.exists())
        with patch.object(jobs, 'TIMEOUT', .08):
            job = registry.submit('one', 'other', 'YouTube', 'auto')
            await job.task
        self.assertEqual(job.error, 'timeout')
        self.assertFalse(job.directory.exists())
        job.expires = 0
        self.assertIsNone(registry.get('one', job.id))
