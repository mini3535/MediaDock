"""PocketBase may live on loopback or at the fixed Compose address."""
import unittest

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
