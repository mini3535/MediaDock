"""Keep a real response open across Caddy's certificate replacement."""
import http.client
import os
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@unittest.skipUnless(os.environ.get('CADDY_BIN'), 'set CADDY_BIN to test a real TLS reload')
class ReloadTest(unittest.TestCase):
    def test_slow_download_survives_new_certificate(self):
        caddy = str(Path(os.environ['CADDY_BIN']).resolve())
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config, cert, key = [base / name for name in ('Caddyfile', 'cert.pem', 'key.pem')]
        release = threading.Event()
        block = b'original media block\n' * 16384

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Length', str(len(block) * 2))
                self.end_headers()
                self.wfile.write(block)
                self.wfile.flush()
                release.wait(20)
                self.wfile.write(block)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        web, admin = free_port(), free_port()
        template = (Path(__file__).parents[1] / 'caddy/manual.Caddyfile').read_text()
        config.write_text(template.replace('127.0.0.1:2019', f'127.0.0.1:{admin}').replace(':8443 {', f'https://127.0.0.1:{web} {{\n  bind 127.0.0.1')
                          .replace('/certs/', str(base) + '/').replace('mediadock:18115', f'127.0.0.1:{server.server_port}'))

        def renew():
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=127.0.0.1',
                            '-addext', 'subjectAltName=IP:127.0.0.1', '-keyout', str(key), '-out', str(cert)], capture_output=True, check=True)
            return ssl.create_default_context(cafile=str(cert))

        def connect(ctx):
            for _ in range(60):
                try:
                    conn = http.client.HTTPSConnection('127.0.0.1', web, context=ctx, timeout=3)
                    conn.connect()
                    return conn
                except OSError:
                    time.sleep(.05)
            self.fail('Timed out waiting for the expected certificate')

        first = renew()
        env = {**os.environ, 'HOME': str(base), 'XDG_CONFIG_HOME': str(base), 'XDG_DATA_HOME': str(base)}
        args = ['--config', str(config), '--adapter', 'caddyfile']
        process = subprocess.Popen([caddy, 'run', *args], env=env, cwd=base, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            connection = connect(first)
            connection.request('GET', '/download')
            response = connection.getresponse()
            self.assertEqual(response.read(4096), block[:4096])
            second = renew()
            reload = subprocess.Popen([caddy, 'reload', '--force', *args], env=env, cwd=base, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            try:
                current = connect(second)
                current.close()
                release.set()
                self.assertEqual(response.read(), block[4096:] + block)
                connection.close()
                self.assertEqual(reload.wait(10), 0, reload.stderr.read().decode())
            finally:
                release.set()
                if reload.poll() is None:
                    reload.kill()
                    reload.wait()
                reload.stderr.close()
        finally:
            release.set()
            process.terminate()
            process.wait(10)
            if process.returncode:
                print(process.stderr.read().decode())
            process.stderr.close()
