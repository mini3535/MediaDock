"""Fetch the pinned official Linux release for the PocketBase image."""
from __future__ import annotations

import hashlib
import http.client
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

VERSION = '0.40.6'
CHECKSUMS = {
    'amd64': '0e1f609158ed945f809f8a02ae012aa0427129c66ebb63c1aee76f2c0309373f',
    'arm64': 'd22c66ceb67ca92b7d767f36d826e848a276bcfa3c197ead20bf87c42208984f',
}
ATTEMPTS = 4
TIMEOUT = 30
MAX_SECONDS = 180
MAX_BYTES = 32 * 1024 * 1024


class FetchError(RuntimeError):
    pass


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def download(url: str, archive: Path) -> None:
    for attempt in range(1, ATTEMPTS + 1):
        log(f'PocketBase download attempt {attempt}/{ATTEMPTS} from {url}')
        try:
            request = Request(url, headers={'User-Agent': 'MediaDock-PocketBase-build',
                                            'Accept': 'application/octet-stream'})
            started = time.monotonic()
            with urlopen(request, timeout=TIMEOUT) as response, archive.open('wb') as output:
                size = 0
                while chunk := response.read(64 * 1024):
                    if time.monotonic() - started > MAX_SECONDS:
                        raise TimeoutError('download exceeded the attempt time limit')
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise FetchError('PocketBase archive exceeds the 32 MiB size limit.')
                    output.write(chunk)
                expected = response.headers.get('Content-Length')
                if expected is not None and size != int(expected):
                    raise OSError(f'incomplete download, received {size} of {expected} bytes')
            log(f'PocketBase download completed ({size} bytes).')
            return
        except (OSError, URLError, http.client.HTTPException) as error:
            archive.unlink(missing_ok=True)
            log(f'PocketBase download attempt {attempt} failed with {type(error).__name__} ({error}).')
            permanent_http = isinstance(error, HTTPError) and error.code not in (408, 429) and error.code < 500
            if attempt == ATTEMPTS or permanent_http:
                raise FetchError(
                    'PocketBase download failed. Check DNS, outbound HTTPS, system time, '
                    'CA certificates and access from the Docker build network to github.com '
                    'and release-assets.githubusercontent.com. TLS verification remains enabled.'
                ) from error
            delay = 2 ** attempt
            log(f'Retrying in {delay} seconds.')
            time.sleep(delay)


def fetch(arch: str, destination: Path = Path('pocketbase')) -> None:
    if arch not in CHECKSUMS:
        raise FetchError(f'Unsupported PocketBase architecture {arch!r}. Supported values are amd64 and arm64.')
    url = f'https://github.com/pocketbase/pocketbase/releases/download/v{VERSION}/pocketbase_{VERSION}_linux_{arch}.zip'
    # Never leave a partial executable behind, or overwrite one after a failed fetch.
    with TemporaryDirectory(prefix='.pocketbase-fetch-', dir=destination.parent) as directory:
        archive = Path(directory) / 'pocketbase.zip'
        download(url, archive)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        if digest != CHECKSUMS[arch]:
            raise FetchError(
                f'PocketBase SHA-256 verification failed for linux_{arch}. '
                f'Expected {CHECKSUMS[arch]}, received {digest}. '
                'The downloaded file will not be used. Check whether a proxy returned an error page or altered the file.'
            )
        log(f'PocketBase SHA-256 verification passed for linux_{arch}.')
        binary = Path(directory) / 'pocketbase'
        try:
            with ZipFile(archive) as package, package.open('pocketbase') as source, binary.open('wb') as output:
                shutil.copyfileobj(source, output)
        except (BadZipFile, KeyError, RuntimeError, EOFError) as error:
            raise FetchError(f'PocketBase archive extraction failed ({error}).') from error
        binary.chmod(0o755)
        binary.replace(destination)
    log(f'PocketBase {VERSION} for linux_{arch} is ready.')


def main() -> int:
    if len(sys.argv) != 2:
        log('Usage  python fetch.py <amd64|arm64>')
        return 1
    try:
        fetch(sys.argv[1])
    except (FetchError, OSError, ValueError) as error:
        log(f'PocketBase image build failed. {error}')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
