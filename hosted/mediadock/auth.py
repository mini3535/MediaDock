"""PocketBase account access and bounded, opaque browser sessions."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import re
import secrets
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

USERNAME = re.compile(r'[a-z0-9][a-z0-9_.-]{2,31}')
EMAIL = re.compile(r'[^\s@]+@[^\s@]+\.[^\s@]+')
RECORD = re.compile(r'[a-z0-9]{15}')
BROWSER_SESSION = re.compile(r'[0-9A-Za-z_-]{43}')
SESSION_TTL = 8 * 3600


class AuthUnavailable(Exception):
    pass


def limits(record):
    today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    day = record.get('expiresOn', '')
    return {'setup_required': bool(record.get('mustChange')), 'expires_on': day,
            'expired': bool(day and day < today), 'daily_limit': int(record.get('dailyLimit') or 0),
            'used_today': int(record.get('usedToday') or 0) if record.get('usageDay') == today else 0}


def member_info(identity):
    info = {'name': identity[1]}
    if len(identity) > 2:
        policy = identity[2]
        if policy['setup_required']:
            info['setup_required'] = True
        if policy['expires_on'] or policy['daily_limit']:
            info.update({key: policy[key] for key in ('expires_on', 'daily_limit', 'used_today')})
    return info


class PocketBase:
    def __init__(self, address):
        parsed = urlsplit(address)
        if (parsed.scheme != 'http' or
                (parsed.hostname != '127.0.0.1' and address != 'http://pocketbase:8090') or
                not parsed.port or parsed.path or parsed.query or parsed.fragment or parsed.username is not None):
            raise ValueError('MEDIADOCK_POCKETBASE 必须是本机 HTTP 地址或 Compose 内部地址。')
        self.http = httpx.AsyncClient(base_url=address, timeout=3.0, trust_env=False,
                                      limits=httpx.Limits(max_connections=16))

    async def send(self, method, path, *, payload=None, token=None):
        headers = {'Authorization': token} if token else {}
        try:
            response = await self.http.request(method, path, headers=headers, json=payload)
            if response.status_code in (400, 401, 403, 404):
                return None
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise AuthUnavailable from exc

    async def post(self, path, **kwargs):
        return await self.send('POST', path, **kwargs)

    @staticmethod
    def identity(result):
        if result is None:
            return None
        record = result.get('record', {}) if isinstance(result, dict) else {}
        if not isinstance(record, dict):
            return None
        user_id, username = record.get('id'), record.get('username')
        if (record.get('enabled') is not True or not isinstance(user_id, str) or not RECORD.fullmatch(user_id)
                or not isinstance(username, str) or not USERNAME.fullmatch(username)):
            return None
        return user_id, username, limits(record)

    async def login(self, username, password):
        response = await self.post('/api/collections/members/auth-with-password',
                                   payload={'identity': username, 'password': password})
        identity = self.identity(response)
        if identity and isinstance(response.get('token'), str) and response['token']:
            return identity, response['token']
        return None

    async def member(self, token):
        return self.identity(await self.post('/api/collections/members/auth-refresh', token=token))

    async def complete(self, token):
        result = await self.post('/api/mediadock/complete', token=token, payload={})
        return result.get('status', 'denied') if isinstance(result, dict) else 'denied'

    async def change_password(self, token, current, new):
        result = await self.post('/api/mediadock/password', token=token,
                                 payload={'current': current, 'next': new})
        return isinstance(result, dict) and result.get('success') is True

    @staticmethod
    def admin_identity(result):
        record = result.get('record', {}) if isinstance(result, dict) else {}
        if (not isinstance(record, dict) or record.get('collectionName') != '_superusers' or
                not RECORD.fullmatch(str(record.get('id', ''))) or
                not EMAIL.fullmatch(str(record.get('email', '')))):
            return None
        return {'id': record['id'], 'email': record['email'],
                'setup_required': record.get('mediadockSetupRequired') is True}

    async def admin_login(self, email, password):
        result = await self.post('/api/collections/_superusers/auth-with-password',
                                 payload={'identity': email, 'password': password})
        identity = self.admin_identity(result)
        if identity and isinstance(result.get('token'), str) and result['token']:
            return identity, result['token']
        return None

    async def administrator(self, token):
        return self.admin_identity(await self.post('/api/collections/_superusers/auth-refresh', token=token))

    async def admin_profile(self, token, current, email, new):
        result = await self.post('/api/mediadock/admin/profile', token=token,
                                 payload={'current': current, 'email': email, 'next': new})
        return isinstance(result, dict) and result.get('success') is True


@dataclass(frozen=True)
class Session:
    owner: str
    token: str
    expires: float
    role: str = 'member'


def digest(raw):
    return hashlib.sha256(raw.encode('ascii')).digest()


class Sessions:
    def __init__(self):
        self.items = OrderedDict()

    def issue(self, owner, token, role='member'):
        now = time.monotonic()
        for key, session in list(self.items.items()):
            if session.expires <= now:
                del self.items[key]
        previous = [key for key, item in self.items.items() if item.owner == owner]
        for key in previous[:-4]:
            del self.items[key]
        raw = secrets.token_urlsafe(32)
        self.items[digest(raw)] = Session(owner, token, now + SESSION_TTL, role)
        while len(self.items) > 4096:
            self.items.popitem(last=False)
        return raw

    def get(self, raw):
        if not BROWSER_SESSION.fullmatch(raw):
            return None
        key = digest(raw)
        item = self.items.get(key)
        if item and item.expires <= time.monotonic():
            self.items.pop(key, None)
            return None
        return item

    def drop(self, raw):
        if BROWSER_SESSION.fullmatch(raw):
            self.items.pop(digest(raw), None)

    def drop_owner(self, owner):
        for key, session in list(self.items.items()):
            if session.owner == owner:
                del self.items[key]


class RateLimit:
    def __init__(self, count, window=60, capacity=4096):
        self.count, self.window, self.capacity = count, window, capacity
        self.keys = OrderedDict()

    def allow(self, key):
        now = time.monotonic()
        times = self.keys.setdefault(key, deque())
        self.keys.move_to_end(key)
        while len(self.keys) > self.capacity:
            self.keys.popitem(last=False)
        while times and now - times[0] >= self.window:
            times.popleft()
        if len(times) >= self.count:
            return False
        times.append(now)
        return True
