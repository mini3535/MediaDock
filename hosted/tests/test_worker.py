from __future__ import annotations

import io
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from yt_dlp import YoutubeDL
from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.networking import Response

from mediadock.media import PLATFORMS, public_link
from mediadock.worker import Quiet, download, single_video


class FixtureIE(InfoExtractor):
    IE_NAME = 'youtube'
    _VALID_URL = r'https://youtu\.be/(?P<id>[\w-]+)'

    def _real_extract(self, url):
        return {'id': self._match_id(url), 'title': '实验/视频', 'formats': [
            {'url': 'https://video.example.test/fixture.mp4', 'ext': 'mp4', 'height': 360,
             'vcodec': 'avc1', 'acodec': 'mp4a'},
        ]}


class WorkerTests(unittest.TestCase):
    def test_url_policy(self):
        url, platform, _ = public_link('  HTTPS://YOUTU.BE:443/example?x=1#share  ')
        self.assertEqual((url, platform), ('https://youtu.be/example?x=1', 'YouTube'))
        for bad in ('http://youtu.be/abc', 'https://notyoutube.com/abc', 'https://youtube.com.invalid/abc',
                    'https://person@youtu.be/abc', 'https://youtu.be:8090/a',
                    'https://127.0.0.1/x', 'https://youtu.be/a\n', 'https://youtu.be/a b'):
            with self.subTest(bad=bad):
                if bad.endswith('\n'):
                    # Whitespace surrounding a pasted URL is removed before validation.
                    self.assertEqual(public_link(bad)[0], bad.rstrip())
                else:
                    with self.assertRaises(ValueError):
                        public_link(bad)

    def test_configured_extractors_exist(self):
        for platform, (_hosts, extractors) in PLATFORMS.items():
            with self.subTest(platform=platform), single_video(YoutubeDL)({
                'allowed_extractors': extractors, 'logger': Quiet(),
            }) as downloader:
                if platform == '快手':
                    self.assertFalse(downloader._ies)  # Uses only its public page adapter.
                else:
                    self.assertTrue(downloader._ies)
                self.assertEqual(set(downloader._request_director.handlers), {'Urllib'})
                with self.assertRaises(ValueError):
                    downloader.get_info_extractor('Generic')

    def test_download_through_ytdlp_with_deterministic_response(self):
        payload = bytes.fromhex('000000146674797069736f6d0000000069736f6d')

        def fake_fetch(_downloader, request):
            self.assertEqual(request.url, 'https://video.example.test/fixture.mp4')
            return Response(io.BytesIO(payload), request.url,
                            {'Content-Type': 'video/mp4', 'Content-Length': str(len(payload))})

        with TemporaryDirectory() as temp:
            previous = Path.cwd()
            try:
                os.chdir(temp)
                def install_fixture(downloader):
                    downloader.add_info_extractor(FixtureIE())

                with patch.object(YoutubeDL, 'urlopen', fake_fetch), patch.object(
                    YoutubeDL, 'add_default_info_extractors', install_fixture,
                ):
                    self.assertEqual(download('https://youtu.be/example', '480'), 0)
                self.assertEqual(Path('media.mp4').read_bytes(), payload)
                self.assertEqual(json.loads(Path('result.json').read_text())['title'], '实验视频')
            finally:
                os.chdir(previous)
