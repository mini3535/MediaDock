"""Same-origin web application. Run one Uvicorn worker on a private port."""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import datetime
import secrets
import time
import os
import re
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit, quote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .auth import AuthUnavailable, EMAIL, PocketBase, RateLimit, RECORD, Sessions, SESSION_TTL, USERNAME
from .auth import limits, member_info
from .status import overview
from .jobs import AtCapacity, Jobs
from .media import MIME, OUTPUTS, PLATFORMS, PROFILES, image_kind, links, public_link, worker_command

STATIC = Path(__file__).with_name('static')
PUBLIC = {'/', '/assets/app.css', '/assets/app.js', '/api/login'}
SINGLE_RANGE = re.compile(r'bytes=(?:[0-9]{1,12}-[0-9]{0,12}|-[0-9]{1,12})')


class JobFileResponse(FileResponse):
    def __init__(self, job):
        super().__init__(job.file, filename=job.title + '.' + job.format, media_type=MIME[job.format])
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
    username: str = Field(max_length=254)
    password: str = Field(min_length=12, max_length=64)


class Password(Input):
    current: str = Field(min_length=12, max_length=64)
    new: str = Field(min_length=12, max_length=64)


class AdminProfile(Password):
    email: str = Field(max_length=254)


class MemberChange(Input):
    action: str = Field(max_length=8)
    username: str = Field(default='', max_length=32)
    record: str = Field(default='', max_length=15)
    password: str = Field(default='', max_length=64)
    expires_on: str = Field(default='', max_length=10)
    daily_limit: int = Field(default=0, ge=0, le=10000)


class NewJob(Input):
    url: str = Field(default='', max_length=4096)
    source: str = Field(default='', max_length=32)
    output: str = Field(default='auto', max_length=4)
    preview: bool = False
    quality: str = Field(default='auto', max_length=4)


class ShareText(Input):
    text: str = Field(max_length=4096)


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
            app.state.started = int(time.time())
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
    admin_rate = RateLimit(35)
    link_rate = RateLimit(90)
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
                if session.role == 'admin':
                    profile = await app.state.pb.administrator(session.token)
                    member = ('admin:' + profile['id'], profile['email']) if profile else None
                    request.state.profile = profile
                else:
                    member = await app.state.pb.member(session.token)
            except AuthUnavailable:
                return reject('账号服务暂时不可用，请稍后重试。', 503)
            if not member or member[0] != session.owner or sessions.get(raw) is not session:
                sessions.drop(raw)
                return reject('登录已过期或账号已停用，请重新登录。', 401)
            if session.role == 'member':
                policy = member[2] if len(member) > 2 else limits({})
                if policy['expired']:
                    sessions.drop(raw)
                    return reject('账号已到期，请联系管理员延长使用时间。', 401)
                if policy['setup_required'] and path not in ('/api/password', '/api/me', '/api/logout'):
                    return reject('首次登录请先设置自己的密码。', 403)
                request.state.policy = policy
                request.state.identity = member_info(member)
            request.state.owner, request.state.name = member[:2]
            request.state.session = session
            request.state.raw = raw
            request.state.role = session.role
            if path.startswith('/api/admin/'):
                if session.role != 'admin':
                    return reject('此操作仅限管理员。', 403)
                if profile['setup_required'] and path != '/api/admin/profile':
                    return reject('请先修改初始管理员邮箱和密码。', 403)
            elif session.role == 'admin' and path not in ('/api/me', '/api/logout'):
                return reject('请使用成员账号进入下载工作台。', 403)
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
        admin = '@' in name
        if not (EMAIL if admin else USERNAME).fullmatch(name) or not valid_password(body.password):
            raise HTTPException(401, '账号或密码错误，或账号已停用。')
        if not login_rate.allow('all') or not per_name.allow(name) or auth_slots.locked():
            raise HTTPException(429, '尝试次数过多，请稍后再试。')
        async with auth_slots:
            result = await (app.state.pb.admin_login(name, body.password) if admin else app.state.pb.login(name, body.password))
        if not result:
            raise HTTPException(401, '账号或密码错误，或账号已停用。')
        identity, token = result
        if admin:
            owner = 'admin:' + identity['id']
            info = {'name': identity['email'], 'role': 'admin', 'setup_required': identity['setup_required']}
        else:
            if len(identity) > 2 and identity[2]['expired']:
                raise HTTPException(403, '账号已到期，请联系管理员延长使用时间。')
            owner = identity[0]
            info = member_info(identity)
        app.state.sessions.drop(request.cookies.get(cookie, ''))
        response = JSONResponse(info)
        response.set_cookie(cookie, app.state.sessions.issue(owner, token, 'admin' if admin else 'member'), max_age=SESSION_TTL, **cookie_options)
        return response

    @app.get('/api/me')
    async def me(request: Request):
        if request.state.role == 'admin':
            return {'name': request.state.name, 'role': 'admin', 'setup_required': request.state.profile['setup_required']}
        return request.state.identity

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

    @app.post('/api/admin/profile')
    async def admin_profile(body: AdminProfile, request: Request):
        email = body.email.strip().lower()
        if not pw_rate.allow(request.state.owner) or auth_slots.locked():
            raise HTTPException(429, '操作过于频繁，请稍后再试。')
        if (not EMAIL.fullmatch(email) or not valid_password(body.current) or not valid_password(body.new) or
                body.new == body.current or
                (request.state.profile['setup_required'] and email == request.state.name)):
            raise HTTPException(400, '请输入自己的邮箱和不同于初始密码的新密码，至少 12 个字符、最多 64 字节。')
        async with auth_slots:
            changed = await app.state.pb.admin_profile(request.state.session.token, body.current, email, body.new)
        if not changed:
            raise HTTPException(400, '保存失败，请检查当前密码、邮箱格式或该邮箱是否已被其他管理员使用。')
        app.state.sessions.drop_owner(request.state.owner)
        response = JSONResponse({'ok': True})
        response.delete_cookie(cookie, **cookie_options)
        return response

    @app.get('/api/admin/status')
    async def status():
        return overview(state, origin, app.state.jobs.entries, app.state.started)

    @app.get('/api/admin/members')
    async def members(request: Request, page: int = Query(default=1, ge=1, le=100000), q: str = Query(default='', max_length=32)):
        name = q.strip().lower()
        if name and not re.fullmatch(r'[a-z0-9_.-]+', name):
            raise HTTPException(400, '请按用户名搜索，输入小写字母、数字、点、下划线或连字符。')
        search = '&filter=' + quote(f'username ~ "{name}"') if name else ''
        result = await app.state.pb.send('GET', f'/api/collections/members/records?perPage=50&page={page}&sort=username{search}',
                                         token=request.state.session.token)
        if result is None:
            raise HTTPException(400, '无法读取成员，请重新登录后重试。')
        return {'members': [{'id': item['id'], 'username': item['username'], 'enabled': item['enabled'], **limits(item)}
                            for item in result['items']], 'page': result['page'], 'pages': result['totalPages'], 'total': result['totalItems']}

    @app.post('/api/admin/members')
    async def save_member(body: MemberChange, request: Request):
        if not admin_rate.allow(request.state.owner):
            raise HTTPException(429, '操作过于频繁，请稍后再试。')
        generated = body.action in ('create', 'password') and not body.password
        password = secrets.token_urlsafe(18) if generated else body.password
        if body.action in ('create', 'password') and (len(password) < 12 or not valid_password(password)):
            raise HTTPException(400, '成员密码至少 12 个字符、最多 64 字节。')
        if body.expires_on:
            try:
                if datetime.date.fromisoformat(body.expires_on).isoformat() != body.expires_on:
                    raise ValueError
            except ValueError:
                raise HTTPException(400, '请填写正确的到期日期，或留空表示长期有效。') from None
        policy = {'expiresOn': body.expires_on, 'dailyLimit': body.daily_limit}
        if body.action == 'create':
            username = body.username.strip().lower()
            if not USERNAME.fullmatch(username):
                raise HTTPException(400, '用户名需要 3–32 位小写英文字母、数字、点、下划线或连字符，以字母或数字开头。')
            result = await app.state.pb.send('POST', '/api/collections/members/records', token=request.state.session.token,
                                             payload={'username': username, 'password': password, 'mustChange': True,
                                                      'passwordConfirm': password, 'enabled': True, **policy})
        elif body.action in ('enable', 'disable', 'password', 'limits') and RECORD.fullmatch(body.record):
            if body.action == 'password':
                payload = {'password': password, 'passwordConfirm': password, 'mustChange': True}
            elif body.action == 'limits':
                payload = policy
            else:
                payload = {'enabled': body.action == 'enable'}
            result = await app.state.pb.send('PATCH', '/api/collections/members/records/' + body.record,
                                             token=request.state.session.token, payload=payload)
        else:
            raise HTTPException(400, '请选择有效的成员操作。')
        if result is None:
            raise HTTPException(400, '操作失败，请检查用户名是否重复、成员是否存在，以及密码是否符合要求。')
        if body.action != 'limits' or limits(result)['expired']:
            app.state.sessions.drop_owner(result['id'])
        response = {'ok': True, 'username': result['username']}
        if generated:
            response['initial_password'] = password
        return response

    @app.post('/api/links')
    async def identify(body: ShareText, request: Request):
        if not link_rate.allow(request.state.owner):
            raise HTTPException(429, '识别过于频繁，请稍后再试。')
        return {'links': links(body.text), 'platforms': list(PLATFORMS)}

    @app.get('/api/jobs')
    async def list_jobs(request: Request):
        result = {'jobs': app.state.jobs.list(request.state.owner)}
        if request.state.policy['daily_limit'] or request.state.policy['expires_on']:
            result['usage'] = request.state.identity
        return result

    @app.post('/api/jobs', status_code=202)
    async def start_job(body: NewJob, request: Request):
        if body.output not in OUTPUTS:
            raise HTTPException(400, '请选择可用的画质和格式。')
        owner = request.state.owner
        exact = False
        if body.source:
            previous = app.state.jobs.get(owner, body.source)
            if not previous:
                raise HTTPException(404, '原任务已清理，请重新粘贴链接。')
            if body.url or previous.status == 'running':
                raise HTTPException(400, '请从一个已结束的任务重试。')
            if previous.status == 'preview' and not body.preview and body.output != 'auto':
                if not any(str(item['height'] or 'auto') == body.quality and item['format'] == body.output
                           for item in previous.choices):
                    raise HTTPException(400, '请选择预览中列出的格式和清晰度。')
                exact = True
            elif previous.exact and not body.preview and (previous.quality, previous.output) == (body.quality, body.output):
                exact = True
            elif body.quality not in PROFILES:
                raise HTTPException(400, '请选择预览中的清晰度。')
            url, platform = previous.url, previous.platform
        else:
            if body.quality not in PROFILES:
                raise HTTPException(400, '请选择可用的画质。')
            options = links(body.url)
            if len(options) > 1:
                raise HTTPException(400, '发现多个作品链接，请先选择一个。')
            if not options:
                raise HTTPException(400, '未识别到受支持的 HTTPS 作品链接，请检查后再试。')
            url, platform, _ = public_link(options[0]['url'])
        policy = request.state.policy
        if not body.preview and policy['daily_limit'] and policy['used_today'] >= policy['daily_limit']:
            raise HTTPException(429, '今天的下载额度已用完。北京时间 0 点重置，也可以联系管理员调整。')
        if not job_rate.allow(owner):
            raise HTTPException(429, '提交过于频繁，请稍后再试。')
        try:
            token = request.state.session.token
            job = app.state.jobs.submit(owner, url, platform, body.quality, on_complete=lambda: app.state.pb.complete(token),
                                        preview=body.preview, output=body.output, exact=exact)
        except AtCapacity as exc:
            raise HTTPException(429, str(exc)) from None
        return job.public()

    @app.post('/api/jobs/{key}/cancel')
    async def cancel(key: str, request: Request):
        job = app.state.jobs.get(request.state.owner, key)
        if not job:
            raise HTTPException(404, '找不到任务。')
        if not app.state.jobs.cancel(job):
            raise HTTPException(409, '任务已完成或正在确认额度，请刷新查看。')
        return {'ok': True}

    @app.get('/api/jobs/{key}/cover')
    async def cover(key: str, request: Request):
        job = app.state.jobs.get(request.state.owner, key)
        if not job or job.status != 'preview' or not job.cover:
            raise HTTPException(404, '未提供封面。')
        path = job.directory / 'cover'
        with path.open('rb') as stream:
            kind = image_kind(stream.read(16))
        if not kind:
            raise HTTPException(404, '封面格式不支持。')
        return FileResponse(path, media_type='image/' + ('jpeg' if kind == 'jpg' else kind))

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
