"""Same-origin web application. Run one Uvicorn worker on a private port."""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import os
import re
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .auth import AuthUnavailable, PocketBase, RateLimit, Sessions, SESSION_TTL, USERNAME
from .jobs import AtCapacity, Jobs
from .media import PROFILES, public_link, worker_command

STATIC = Path(__file__).with_name('static')
PUBLIC = {'/', '/assets/app.css', '/assets/app.js', '/api/login'}
SINGLE_RANGE = re.compile(r'bytes=(?:[0-9]{1,12}-[0-9]{0,12}|-[0-9]{1,12})')


class JobFileResponse(FileResponse):
    def __init__(self, job):
        super().__init__(job.file, filename=job.title + '.mp4', media_type='video/mp4')
        self.job = job

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.job.readers -= 1


def validate_origin(origin, allow_http=False):
    parsed = urlsplit(origin)
    if (not parsed.hostname or parsed.username is not None or parsed.path or parsed.fragment or parsed.query or
            parsed.scheme not in ('http', 'https') or not re.fullmatch(r'[a-z0-9.-]+(:[0-9]+)?', parsed.netloc) or
            parsed.port == 0 or (parsed.scheme == 'http' and parsed.hostname not in ('127.0.0.1', 'localhost') and not allow_http)):
        raise ValueError('站点地址无效。公网 HTTP 需要明确设置 MEDIADOCK_ALLOW_HTTP=1。')
    if parsed.port == (443 if parsed.scheme == 'https' else 80):
        raise ValueError('MEDIADOCK_ORIGIN 不需要显式填写默认端口。')
    return parsed


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Login(Input):
    username: str = Field(max_length=64)
    password: str = Field(min_length=12, max_length=64)


class Password(Input):
    current: str = Field(min_length=12, max_length=64)
    new: str = Field(min_length=12, max_length=64)


class NewJob(Input):
    url: str = Field(max_length=2048)
    quality: str = Field(default='auto', max_length=4)


def valid_password(password):
    try:
        return bool(password.strip()) and len(password.encode('utf-8')) <= 64
    except UnicodeError:
        return False


def reject(message, status):
    return JSONResponse({'detail': message}, status_code=status)


def init_cache(parent):
    # Only clear a dedicated child directory that this app has marked as disposable.
    path = parent / 'downloads'
    if path.is_symlink():
        raise RuntimeError('下载缓存目录不能是符号链接。')
    path.mkdir(mode=0o700, exist_ok=True)
    marker = path / '.mediadock-cache'
    if marker.is_symlink() or not marker.is_file():
        if any(path.iterdir()):
            raise RuntimeError('下载缓存目录非空，无法初始化。')
        marker.touch(mode=0o600, exist_ok=False)
    for child in path.iterdir():
        if re.fullmatch(r'[0-9a-f]{32}', child.name) and not child.is_symlink() and child.is_dir():
            shutil.rmtree(child)
    return path


def create_app(*, address=None, origin=None, data=None, command=worker_command, allow_http=None):
    address = address or os.getenv('MEDIADOCK_POCKETBASE', 'http://127.0.0.1:8090')
    origin = origin or os.getenv('MEDIADOCK_ORIGIN', 'http://127.0.0.1:18115')
    if allow_http is None:
        allow_http = os.getenv('MEDIADOCK_ALLOW_HTTP') == '1'
    target = validate_origin(origin, allow_http=allow_http)
    state = Path(data or os.getenv('MEDIADOCK_DATA', 'state')).expanduser().resolve()
    secure = target.scheme == 'https'
    cookie = '__Host-md_session' if secure else 'md_local_session'
    cookie_options = {'httponly': True, 'secure': secure, 'samesite': 'strict', 'path': '/'}

    @asynccontextmanager
    async def lifespan(app):
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (state / '.worker.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            app.state.jobs = Jobs(init_cache(state), command)
            app.state.pb = PocketBase(address)
            app.state.sessions = Sessions()
            async def sweep():
                while True:
                    await asyncio.sleep(30)
                    app.state.jobs.sweep()
            task = asyncio.create_task(sweep())
            try:
                yield
            finally:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                await app.state.jobs.close()
                await app.state.pb.http.aclose()

    app = FastAPI(title='MediaDock', lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None, redirect_slashes=False)
    login_rate, per_name, pw_rate, job_rate = RateLimit(40), RateLimit(8), RateLimit(5), RateLimit(6)
    auth_slots = asyncio.Semaphore(2)

    @app.exception_handler(AuthUnavailable)
    async def unavailable(request, exc):
        return reject('账号服务暂时不可用，请稍后重试。', 503)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        # Pydantic errors may contain input, including passwords. Never return it.
        return reject('输入格式有误，请检查后重试。', 422)

    async def authorize(request, call_next):
        path = request.url.path
        if request.headers.get('host', '').lower() != target.netloc:
            return reject('请使用配置的站点地址访问。', 400)
        if request.method not in ('GET', 'HEAD', 'POST'):
            return reject('不支持此操作。', 405)
        if request.method == 'POST':
            if request.headers.get('origin') != origin:
                return reject('请从本站提交请求。', 403)
            length = request.headers.get('content-length', '')
            if not re.fullmatch(r'[0-9]{1,5}', length) or int(length) > 8192:
                return reject('请求超出大小限制。', 413)
            if request.headers.get('transfer-encoding'):
                return reject('请求格式无效。', 400)
        if request.headers.get('sec-fetch-site') == 'cross-site' and path != '/':
            return reject('请从本站发起请求。', 403)
        if path not in PUBLIC:
            sessions = app.state.sessions
            raw = request.cookies.get(cookie, '')
            session = sessions.get(raw)
            if not session:
                return reject('请先登录。', 401)
            try:
                member = await app.state.pb.member(session.token)
            except AuthUnavailable:
                return reject('账号服务暂时不可用，请稍后重试。', 503)
            if not member or member[0] != session.owner or sessions.get(raw) is not session:
                sessions.drop(raw)
                return reject('登录已过期或账号已停用，请重新登录。', 401)
            request.state.owner, request.state.name = member
            request.state.session = session
            request.state.raw = raw
        return await call_next(request)

    @app.middleware('http')
    async def guard(request, call_next):
        response = await authorize(request, call_next)
        response.headers.update({
            'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff',
            'X-Frame-Options': 'DENY', 'Referrer-Policy': 'no-referrer',
            'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                                       "img-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
        })
        if secure:
            response.headers['Strict-Transport-Security'] = 'max-age=15552000'
        return response

    @app.get('/', include_in_schema=False)
    async def home():
        return FileResponse(STATIC / 'index.html', media_type='text/html')

    @app.get('/assets/app.css', include_in_schema=False)
    async def css():
        return FileResponse(STATIC / 'app.css', media_type='text/css')

    @app.get('/assets/app.js', include_in_schema=False)
    async def js():
        return FileResponse(STATIC / 'app.js', media_type='text/javascript')

    @app.post('/api/login')
    async def login(body: Login, request: Request):
        name = body.username.strip().lower()
        if not USERNAME.fullmatch(name) or not valid_password(body.password):
            raise HTTPException(401, '账号或密码错误，或账号已停用。')
        if not login_rate.allow('all') or not per_name.allow(name) or auth_slots.locked():
            raise HTTPException(429, '尝试次数过多，请稍后再试。')
        async with auth_slots:
            result = await app.state.pb.login(name, body.password)
        if not result:
            raise HTTPException(401, '账号或密码错误，或账号已停用。')
        (owner, username), token = result
        app.state.sessions.drop(request.cookies.get(cookie, ''))
        response = JSONResponse({'name': username})
        response.set_cookie(cookie, app.state.sessions.issue(owner, token), max_age=SESSION_TTL, **cookie_options)
        return response

    @app.get('/api/me')
    async def me(request: Request):
        return {'name': request.state.name}

    @app.post('/api/logout')
    async def logout(request: Request):
        app.state.sessions.drop(request.state.raw)
        response = JSONResponse({'ok': True})
        response.delete_cookie(cookie, **cookie_options)
        return response

    @app.post('/api/password')
    async def change_password(body: Password, request: Request):
        if not pw_rate.allow(request.state.owner) or auth_slots.locked():
            raise HTTPException(429, '操作过于频繁，请稍后再试。')
        if (body.current == body.new or not valid_password(body.current) or not valid_password(body.new)):
            raise HTTPException(400, '请输入不同于当前密码的新密码，长度至少 12 个字符且不超过 64 字节。')
        async with auth_slots:
            changed = await app.state.pb.change_password(request.state.session.token, body.current, body.new)
        if not changed:
            raise HTTPException(400, '当前密码不正确，或登录已失效。')
        app.state.sessions.drop_owner(request.state.owner)
        response = JSONResponse({'ok': True})
        response.delete_cookie(cookie, **cookie_options)
        return response

    @app.get('/api/jobs')
    async def list_jobs(request: Request):
        return {'jobs': app.state.jobs.list(request.state.owner)}

    @app.post('/api/jobs', status_code=202)
    async def start_job(body: NewJob, request: Request):
        if body.quality not in PROFILES:
            raise HTTPException(400, '请选择可用的画质。')
        try:
            url, platform, _ = public_link(body.url)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        owner = request.state.owner
        if not job_rate.allow(owner):
            raise HTTPException(429, '提交过于频繁，请稍后再试。')
        try:
            job = app.state.jobs.submit(owner, url, platform, body.quality)
        except AtCapacity as exc:
            raise HTTPException(429, str(exc)) from None
        return job.public()

    @app.api_route('/api/jobs/{key}/file', methods=['GET', 'HEAD'])
    async def job_file(key: str, request: Request):
        job = app.state.jobs.get(request.state.owner, key)
        if not job:
            raise HTTPException(404, '找不到任务。')
        if job.status != 'ready':
            raise HTTPException(409, '文件尚未准备好。')
        range_header = request.headers.get('range')
        if range_header is not None and not SINGLE_RANGE.fullmatch(range_header):
            raise HTTPException(400, '该文件只支持单段下载。')
        if job.readers:
            raise HTTPException(429, '该文件正在下载，请稍后再试。')
        job.readers += 1
        return JobFileResponse(job)

    return app


app = create_app()
