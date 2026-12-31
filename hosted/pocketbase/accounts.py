"""Local-only account setup without passwords in arguments or Docker logs."""
from __future__ import annotations

import getpass
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

BASE = 'http://127.0.0.1:8090'
SETUP = Path('/tmp/mediadock-pb-setup')
INITIAL = Path('/data/mediadock-initial-admin.json')
USERNAME = re.compile(r'[a-z0-9][a-z0-9_.-]{2,31}')
BINARY = 'pocketbase'
HOOKS = Path('/app/hooks')
MIGRATIONS = Path('/app/migrations')


class AccountError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def request(path, data=None, token=None, method=None):
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = token
    payload = json.dumps(data).encode() if data is not None else None
    try:
        with build_opener(ProxyHandler({})).open(
            Request(BASE + path, payload, headers, method=method), timeout=10,
        ) as response:
            return json.load(response)
    except HTTPError as error:
        raise AccountError(f'账号操作失败，HTTP {error.code}。请检查管理员密码、用户名是否重复，以及密码是否符合要求。', error.code) from error
    except (URLError, ValueError) as error:
        raise AccountError('无法访问本机账号服务，请检查 PocketBase 日志。') from error


def password(prompt='密码', confirm=True):
    print('密码要求为至少 12 个字符、最多 64 字节，输入不回显。输入有误可在这里重试。')
    while True:
        value = getpass.getpass(prompt + '  ')
        if len(value) < 12 or len(value.encode('utf-8')) > 64 or not value.strip():
            print('密码至少 12 个字符，最多 64 字节。请重新输入，前面的信息已保留。')
            continue
        if confirm and value != getpass.getpass('再次输入密码  '):
            print('两次密码不一致，请重新输入密码，前面的信息已保留。')
            continue
        return value


def member_name():
    while True:
        name = input('成员用户名，3–32 位小写英文字母、数字、点、下划线或连字符  ').strip().lower()
        if USERNAME.fullmatch(name):
            return name
        print('用户名格式有误，需要以字母或数字开头，请重新输入。')


def authenticate(email, secret):
    try:
        return request('/api/collections/_superusers/auth-with-password', {'identity': email, 'password': secret})
    except AccountError as error:
        if error.status in (400, 401, 403):
            return None
        raise


def bootstrap():
    """Generate only the first administrator and retain resumable private state."""
    os.umask(0o077)
    with (INITIAL.parent / '.mediadock-bootstrap.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return bootstrap_locked()


def existing_installation():
    database = INITIAL.parent / 'data.db'
    with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True) as connection:
        if not connection.execute('SELECT count(*) FROM _superusers').fetchone()[0]:
            raise AccountError('首次设置链接未就绪或已过期，请运行 mediadock restart，再运行 mediadock users。现有配置已保留。')
    INITIAL.unlink(missing_ok=True)
    return {'status': 'existing'}


def bootstrap_locked():
    credentials = json.loads(INITIAL.read_text()) if INITIAL.exists() else None
    if credentials:
        result = authenticate(credentials['email'], credentials['password'])
        if result:
            if result['record'].get('mediadockSetupRequired') is True:
                return {'status': 'pending', **credentials}
            INITIAL.unlink(missing_ok=True)
            return {'status': 'existing'}
    setup = SETUP.read_text().strip() if SETUP.exists() else ''
    temporary_token = setup.rsplit('/', 1)[-1] if setup.startswith('_/#/pbinstall/') else ''
    if not temporary_token:
        return existing_installation()
    try:
        request('/api/collections/_superusers/auth-refresh', {}, temporary_token)
    except AccountError as error:
        if error.status not in (400, 401, 403):
            raise
        return existing_installation()
    if not credentials:
        credentials = {'email': f'admin-{secrets.token_hex(6)}@mediadock.invalid',
                       'password': secrets.token_urlsafe(24)}
        # Write before creation so interruption cannot lose the initial password.
        pending = INITIAL.with_suffix('.pending')
        with pending.open('w') as output:
            json.dump(credentials, output)
            output.flush()
            os.fsync(output.fileno())
        pending.chmod(0o600)
        pending.replace(INITIAL)
        directory = os.open(INITIAL.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    request('/api/collections/_superusers/records',
            {**credentials, 'passwordConfirm': credentials['password'], 'mediadockSetupRequired': True}, temporary_token)
    SETUP.unlink(missing_ok=True)
    return {'status': 'created', **credentials}


def show_initial(result):
    print('\n初始管理员账号已自动生成。请勿将以下内容发到公开聊天或截图。')
    print('管理员邮箱  ' + result['email'])
    print('初始随机密码  ' + result['password'])
    print('打开 MediaDock 网页，用以上邮箱和密码登录，首次登录需改成自己的邮箱和新密码。')
    print('完成修改前，可重新运行 mediadock users 查看相同的初始账号，不会重复创建。')


def create_member(token):
    name = member_name()
    secret = secrets.token_urlsafe(18)
    request('/api/collections/members/records',
            {'username': name, 'password': secret, 'passwordConfirm': secret, 'enabled': True, 'mustChange': True}, token)
    print(f'\n成员 {name} 已创建并启用。首次登录必须修改密码。')
    print('初始密码只在此处显示，请单独私下交付  ' + secret)


def administrators():
    database = INITIAL.parent / 'data.db'
    if not database.is_file():
        raise AccountError('没有找到账号数据库，请先完成安装。')
    with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True) as connection:
        records = connection.execute('SELECT id, email FROM _superusers ORDER BY email, id').fetchall()
    if not records:
        raise AccountError('尚未创建管理员，请运行 mediadock users 完成首次设置。')
    return [{'id': record[0], 'email': record[1]} for record in records]


def reset_administrator(record, secret):
    """Use PocketBase's record API, keeping the password out of argv and logs."""
    with TemporaryDirectory(prefix='mediadock-admin-reset-') as directory:
        payload = Path(directory) / 'request.json'
        with os.fdopen(os.open(payload, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as output:
            json.dump({**record, 'password': secret}, output)
        command = [BINARY, 'mediadock-reset-admin', str(payload), f'--dir={INITIAL.parent}',
                   f'--hooksDir={HOOKS}', f'--migrationsDir={MIGRATIONS}', '--automigrate=false']
        try:
            result = subprocess.run(command, capture_output=True, timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise AccountError('未能确认密码重置成功。请尝试用新密码登录，或检查账号服务后重新运行 mediadock reset-admin。') from error
        if result.returncode:
            # PocketBase errors may contain record validation details. Never echo them.
            raise AccountError('密码重置未完成。账号可能已被其他管理员修改，请重新运行 mediadock reset-admin 选择账号后重试。')
    if INITIAL.exists():
        try:
            pending = json.loads(INITIAL.read_text())
            if isinstance(pending, dict) and pending.get('email') == record['email']:
                INITIAL.unlink()
        except (ValueError, OSError):
            pass


def reset_admin():
    os.umask(0o077)
    print('\nMediaDock 管理员密码重置')
    print('仅限服务器管理者在服务器终端操作，无需原密码。成员账号、额度和文件保持不变。')
    with (INITIAL.parent / '.mediadock-bootstrap.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        records = administrators()
        for index, record in enumerate(records, 1):
            print(f'{index}  {record["email"]}')
        while True:
            default = ' [1]' if len(records) == 1 else ''
            choice = input('选择需要重置的管理员，输入 0 取消' + default + '  ').strip()
            choice = choice or ('1' if len(records) == 1 else '')
            if choice == '0':
                print('已取消，账号保持不变。')
                return
            if choice.isascii() and choice.isdigit() and 1 <= int(choice) <= len(records):
                record = records[int(choice) - 1]
                break
            print('请选择列表中的管理员编号。')
        print('即将重置管理员  ' + record['email'])
        print('该管理员的旧登录会立即失效，之后请用重设的密码登录。其他账号保持不变。')
        if input('输入 1 继续，直接回车取消  ').strip() != '1':
            print('已取消，账号保持不变。')
            return
        secret = password('新的管理员密码')
        reset_administrator(record, secret)
    print('管理员密码已重置，请用上面显示的邮箱和新密码登录网页。')
    print('忘记邮箱时，可在这里查看管理员列表。登录后仍可在“账号设置”修改邮箱和密码。')


def main():
    print('\nMediaDock 本机账号管理\n密码只通过当前终端输入，不写入命令行参数、项目配置或容器日志。')
    initial = bootstrap()
    if initial['status'] != 'existing':
        show_initial(initial)
        return
    print('忘记管理员邮箱或密码时，按 Ctrl+C 退出，再运行 mediadock reset-admin。')
    print('请用 PocketBase 超级管理员邮箱和密码验证身份。')
    email = input('超级管理员邮箱  ').strip()
    secret = password('超级管理员密码', confirm=False)
    result = authenticate(email, secret)
    while not result:
        print('管理员邮箱或密码不正确，请重新输入。')
        email = input('超级管理员邮箱  ').strip()
        secret = password('超级管理员密码', confirm=False)
        result = authenticate(email, secret)
    token = result['token']
    if result['record'].get('mediadockSetupRequired'):
        raise AccountError('请先登录 MediaDock 网页完成初始邮箱和密码修改，再管理成员。')
    print('\n1 创建成员  2 重置成员密码  3 停用成员  4 启用成员  5 列出成员  0 退出')
    action = input('选择 [1]  ').strip() or '1'
    if action == '1':
        create_member(token)
    elif action == '5':
        result = request('/api/collections/members/records?perPage=100&sort=username', token=token)
        for member in result['items']:
            print(member['username'], '已启用' if member['enabled'] else '已停用')
        if result.get('totalPages', 1) > 1:
            print('仅显示前 100 个成员，更多记录可在 PocketBase 高级后台查看。')
    elif action in ('2', '3', '4'):
        name = member_name()
        result = request('/api/collections/members/records?filter=' + quote(f'username="{name}"'), token=token)
        if len(result['items']) != 1:
            raise AccountError('没有找到该成员。')
        member = result['items'][0]
        if action == '2':
            secret = password('新的成员密码')
            data = {'password': secret, 'passwordConfirm': secret, 'mustChange': True}
        else:
            data = {'enabled': action == '4'}
        request('/api/collections/members/records/' + member['id'], data, token, method='PATCH')
        print('成员账号已更新。停用或改密后，成员的旧登录将失效。')
    elif action != '0':
        raise AccountError('请选择菜单中的数字。')


if __name__ == '__main__':
    try:
        if sys.argv[1:] == ['bootstrap']:
            print(json.dumps(bootstrap()))
        elif sys.argv[1:] == ['reset-admin']:
            reset_admin()
        elif not sys.argv[1:]:
            main()
        else:
            raise AccountError('未知账号管理命令。')
    except (AccountError, EOFError, KeyboardInterrupt, OSError, ValueError, KeyError, sqlite3.Error) as error:
        print(f'\n{error or "输入已取消，请重新运行 mediadock users。"}', file=sys.stderr)
        raise SystemExit(1)
