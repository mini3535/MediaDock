"""PocketBase may live on loopback or at the fixed Compose address."""
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from fastapi.testclient import TestClient
from mediadock.app import create_app, validate_origin

from mediadock.auth import PocketBase


class PocketBaseAddress(unittest.IsolatedAsyncioTestCase):
    async def test_allowed_addresses(self):
        for address in ('http://127.0.0.1:8090', 'http://127.0.0.1:12345', 'http://pocketbase:8090'):
            with self.subTest(address=address):
                await PocketBase(address).http.aclose()

    def test_reject_other_addresses(self):
        for address in ('http://pocketbase:80', 'http://pocketbase:8090/', 'http://pocketbase.example:8090',
                        'http://pocketbase:8090@proxy.example:8090', 'https://127.0.0.1:8090',
                        'http://192.168.0.1:8090', 'http://127.0.0.1:8090/path'):
            with self.subTest(address=address), self.assertRaises(ValueError):
                PocketBase(address)


class BrowserAccess(unittest.TestCase):
    def test_public_http_requires_explicit_opt_in(self):
        with self.assertRaises(ValueError):
            validate_origin('http://203.0.113.10:18115')
        self.assertEqual(validate_origin('http://203.0.113.10:19115', True).port, 19115)
        self.assertEqual(validate_origin('https://media.example.com:18443').port, 18443)

    def test_http_and_custom_port_https_login_cookies_and_origin_guard(self):
        for site, secure in (('http://203.0.113.10:19115', False), ('https://media.example.com:18443', True)):
            with self.subTest(site=site), TemporaryDirectory() as data:
                app = create_app(origin=site, data=data, allow_http=not secure)
                with patch.object(PocketBase, 'login', new=AsyncMock(return_value=(('a' * 15, 'member'), 'fixture-token'))), \
                     patch.object(PocketBase, 'member', new=AsyncMock(return_value=('a' * 15, 'member'))), \
                     TestClient(app, base_url=site, headers={'Origin': site}) as client:
                    self.assertEqual(client.get('/').status_code, 200)
                    response = client.post('/api/login', json={'username': 'member', 'password': 'fixture-password'})
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual('Secure' in response.headers['set-cookie'], secure)
                    self.assertIn('HttpOnly', response.headers['set-cookie'])
                    self.assertEqual(client.get('/api/me').json(), {'name': 'member'})
                    self.assertEqual(client.get('/', headers={'Host': 'wrong.invalid'}).status_code, 400)
                    self.assertEqual(client.post('/api/logout', json={}, headers={'Origin': 'https://wrong.invalid'}).status_code, 403)
                    self.assertEqual(client.post('/api/logout', json={}).status_code, 200)
                    self.assertEqual(client.get('/api/me').status_code, 401)
