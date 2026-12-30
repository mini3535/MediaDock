"""Exercise image downloads without network access or Docker."""
from contextlib import redirect_stderr
import hashlib
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from zipfile import ZipFile

from pocketbase import fetch


def release() -> bytes:
    buffer = io.BytesIO()
    with ZipFile(buffer, 'w') as archive:
        archive.writestr('pocketbase', b'test executable')
        archive.writestr('../outside', b'must not be extracted')
    return buffer.getvalue()


class Response(io.BytesIO):
    def __init__(self, payload: bytes, length: int | None = None):
        super().__init__(payload)
        self.headers = {'Content-Length': str(len(payload) if length is None else length)}


class PocketBaseFetch(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.destination = Path(self.directory.name) / 'pocketbase'
        self.payload = release()
        self.digest = hashlib.sha256(self.payload).hexdigest()
        self.output = io.StringIO()
        self.enterContext(redirect_stderr(self.output))
        self.sleep = self.enterContext(patch.object(fetch.time, 'sleep'))

    def fetch_release(self, arch='amd64'):
        with patch.dict(fetch.CHECKSUMS, {arch: self.digest}):
            fetch.fetch(arch, self.destination)

    def test_both_architectures_use_official_https_and_verify_before_extracting(self):
        for arch in ('amd64', 'arm64'):
            with self.subTest(arch=arch), patch.object(fetch, 'urlopen', return_value=Response(self.payload)) as opened:
                self.fetch_release(arch)
                request = opened.call_args.args[0]
                self.assertEqual(request.full_url,
                                 f'https://github.com/pocketbase/pocketbase/releases/download/v{fetch.VERSION}/pocketbase_{fetch.VERSION}_linux_{arch}.zip')
                self.assertEqual(opened.call_args.kwargs, {'timeout': 30})
                self.assertEqual(self.destination.read_bytes(), b'test executable')
                self.assertEqual(self.destination.stat().st_mode & 0o777, 0o755)
                self.assertEqual(list(Path(self.directory.name).iterdir()), [self.destination])
        self.sleep.assert_not_called()
        self.assertIn('SHA-256 verification passed', self.output.getvalue())

    def test_temporary_network_error_retries_then_succeeds(self):
        with patch.object(fetch, 'urlopen', side_effect=[URLError('temporary DNS failure'), Response(self.payload)]) as opened:
            self.fetch_release()
        self.assertEqual(opened.call_count, 2)
        self.sleep.assert_called_once_with(2)
        self.assertIn('temporary DNS failure', self.output.getvalue())
        self.assertEqual(self.destination.read_bytes(), b'test executable')

    def test_truncated_response_is_discarded_before_retry(self):
        with patch.object(fetch, 'urlopen', side_effect=[Response(b'partial', len(self.payload)), Response(self.payload)]):
            self.fetch_release()
        self.assertIn('incomplete download', self.output.getvalue())
        self.assertEqual(self.destination.read_bytes(), b'test executable')

    def test_timeouts_stop_after_four_attempts_and_preserve_existing_binary(self):
        self.destination.write_bytes(b'existing executable')
        with patch.object(fetch, 'urlopen', side_effect=TimeoutError('fixture timeout')) as opened:
            with self.assertRaisesRegex(fetch.FetchError, 'Docker build network'):
                self.fetch_release()
        self.assertEqual(opened.call_count, 4)
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [2, 4, 8])
        self.assertEqual(self.destination.read_bytes(), b'existing executable')
        self.assertEqual(list(Path(self.directory.name).iterdir()), [self.destination])

    def test_http_503_retries_and_404_fails_immediately(self):
        for code, count in ((503, 4), (404, 1)):
            with self.subTest(code=code), patch.object(
                fetch, 'urlopen', side_effect=HTTPError('https://github.com/', code, 'fixture error', {}, None),
            ) as opened:
                with self.assertRaises(fetch.FetchError):
                    self.fetch_release()
                self.assertEqual(opened.call_count, count)
        self.assertFalse(self.destination.exists())

    def test_checksum_mismatch_is_never_extracted_or_retried(self):
        with patch.object(fetch, 'urlopen', return_value=Response(b'proxy error page')) as opened:
            with self.assertRaisesRegex(fetch.FetchError, 'SHA-256 verification failed'):
                self.fetch_release()
        self.assertEqual(opened.call_count, 1)
        self.sleep.assert_not_called()
        self.assertEqual(list(Path(self.directory.name).iterdir()), [])

    def test_unknown_architecture_fails_before_download(self):
        with patch.object(fetch, 'urlopen') as opened:
            with self.assertRaisesRegex(fetch.FetchError, 'Unsupported PocketBase architecture'):
                fetch.fetch('armv7', self.destination)
        opened.assert_not_called()

    def test_oversized_download_is_rejected(self):
        with patch.object(fetch, 'MAX_BYTES', 4), patch.object(fetch, 'urlopen', return_value=Response(self.payload)):
            with self.assertRaisesRegex(fetch.FetchError, 'size limit'):
                self.fetch_release()
        self.assertFalse(self.destination.exists())

    def test_valid_checksum_with_invalid_archive_reports_extraction_failure(self):
        self.payload = b'not a zip archive'
        self.digest = hashlib.sha256(self.payload).hexdigest()
        with patch.object(fetch, 'urlopen', return_value=Response(self.payload)):
            with self.assertRaisesRegex(fetch.FetchError, 'archive extraction failed'):
                self.fetch_release()
        self.assertFalse(self.destination.exists())

    def test_slow_transfer_is_retried(self):
        with patch.object(fetch.time, 'monotonic', side_effect=[0, 181, 200, 201]), patch.object(
            fetch, 'urlopen', side_effect=[Response(self.payload), Response(self.payload)],
        ):
            self.fetch_release()
        self.sleep.assert_called_once_with(2)
        self.assertIn('attempt time limit', self.output.getvalue())
