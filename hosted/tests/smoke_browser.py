"""Optional Playwright run against a real disposable PB and a deterministic media fixture."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mediadock.app import create_app
from test_integration import PocketBaseIntegration, fixture


def main():
    if not os.environ.get('POCKETBASE_BIN'):
        raise SystemExit('Set POCKETBASE_BIN to a local PocketBase binary.')
    setup = PocketBaseIntegration
    try:
        setup.setUpClass()
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            origin = f'https://mediadock.localhost:{listener.getsockname()[1]}'
            app = create_app(address=setup.address, origin=origin, data=setup.directory / 'browser', command=fixture)
            server = uvicorn.Server(uvicorn.Config(app, log_level='warning', ssl_certfile=str(setup.directory / 'cert.pem'),
                                                    ssl_keyfile=str(setup.directory / 'key.pem')))
            thread = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
            thread.start()
            try:
                for _ in range(100):
                    if server.started:
                        break
                    time.sleep(.05)
                subprocess.run(['node', str(Path(__file__).with_suffix('.cjs'))], input=json.dumps([origin, *setup.legacy_admin]),
                               text=True, check=True, timeout=100)
            finally:
                server.should_exit = True
                thread.join(8)
    finally:
        setup.doClassCleanups()


if __name__ == '__main__':
    main()
