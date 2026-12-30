"""Keep PocketBase's temporary administrator link out of Docker logs."""
import os
import re
import signal
import subprocess
from pathlib import Path

SETUP = Path('/tmp/mediadock-pb-setup')
LINK = re.compile(r'http://0\.0\.0\.0:8090/(_/#/pbinstall/[\w.-]+)', re.ASCII)


def main():
    os.umask(0o077)
    SETUP.unlink(missing_ok=True)
    child = subprocess.Popen([
        'pocketbase', 'serve', '--http=0.0.0.0:8090', '--dir=/data',
        '--hooksDir=/app/hooks', '--migrationsDir=/app/migrations', '--hooksWatch=false',
    ], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')

    def stop(signum, _frame):
        if child.poll() is None:
            child.send_signal(signum)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        for line in child.stdout:
            if '/#/pbinstall/' in line:
                match = LINK.search(line)
                if match:
                    SETUP.write_text(match[1], encoding='ascii')
                continue
            if 'first superuser' not in line:
                print(line, end='')
        code = child.wait()
        return code if code >= 0 else 128 - code
    finally:
        SETUP.unlink(missing_ok=True)
        if child.poll() is None:
            child.terminate()
            child.wait()


if __name__ == '__main__':
    raise SystemExit(main())
