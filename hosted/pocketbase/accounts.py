"""Local-only account setup without passwords in arguments or Docker logs."""
from __future__ import annotations

import getpass
import json
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

BASE = 'http://127.0.0.1:8090'
SETUP = Path('/tmp/mediadock-pb-setup')
USERNAME = re.compile(r'[a-z0-9][a-z0-9_.-]{2,31}')


class AccountError(RuntimeError):
    pass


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
        raise AccountError(f'账号操作失败，HTTP {error.code}。请检查管理员密码、用户名是否重复，以及密码是否符合要求。') from error
    except (URLError, ValueError) as error:
        raise AccountError('无法访问本机账号服务，请检查 PocketBase 日志。') from error


def password(prompt='密码', confirm=True):
    value = getpass.getpass(prompt + '（输入不回显）  ')
    if len(value) < 12 or len(value.encode('utf-8')) > 64 or not value.strip():
        raise AccountError('密码至少 12 个字符，最多 64 字节。')
    if confirm and value != getpass.getpass('再次输入密码  '):
        raise AccountError('两次密码不一致，请重新运行 mediadock users。')
    return value


def member_name():
    name = input('成员用户名，3–32 位小写英文字母、数字、点、下划线或连字符  ').strip().lower()
    if not USERNAME.fullmatch(name):
        raise AccountError('用户名格式有误，需要以字母或数字开头。')
    return name


def create_member(token):
    name = member_name()
    secret = password('成员登录密码')
    request('/api/collections/members/records',
            {'username': name, 'password': secret, 'passwordConfirm': secret, 'enabled': True}, token)
    print(f'\n成员 {name} 已创建并启用。使用这个用户名和刚设置的成员密码登录 MediaDock 网页。')


def main():
    print('\nMediaDock 本机账号管理\n密码只通过当前终端输入，不写入命令行参数、项目配置或容器日志。')
    setup = SETUP.read_text().strip() if SETUP.exists() else ''
    token = None
    if setup.startswith('_/#/pbinstall/'):
        temporary_token = setup.rsplit('/', 1)[1]
        # A setup link can remain in the file after the first superuser is created.
        try:
            request('/api/collections/_superusers/auth-refresh', {}, temporary_token)
        except AccountError:
            setup = ''
            print('首次设置链接已失效或已使用。若从未创建管理员，请运行 mediadock restart，再运行 mediadock users。')
        else:
            print('首次使用，先创建 PocketBase 超级管理员。这个邮箱账号用于管理成员。')
            email = input('超级管理员邮箱  ').strip()
            if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
                raise AccountError('请输入有效邮箱地址。')
            secret = password('超级管理员密码')
            request('/api/collections/_superusers/records',
                    {'email': email, 'password': secret, 'passwordConfirm': secret}, temporary_token)
            result = request('/api/collections/_superusers/auth-with-password', {'identity': email, 'password': secret})
            token = result['token']
            SETUP.unlink(missing_ok=True)
            print('超级管理员已创建。接下来创建可登录网页的首个成员，两种账号用途不同。')
            create_member(token)
            return
    print('请用 PocketBase 超级管理员邮箱和密码验证身份。')
    email = input('超级管理员邮箱  ').strip()
    secret = password('超级管理员密码', confirm=False)
    token = request('/api/collections/_superusers/auth-with-password', {'identity': email, 'password': secret})['token']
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
            data = {'password': secret, 'passwordConfirm': secret}
        else:
            data = {'enabled': action == '4'}
        request('/api/collections/members/records/' + member['id'], data, token, method='PATCH')
        print('成员账号已更新。停用或改密后，成员的旧登录将失效。')
    elif action != '0':
        raise AccountError('请选择菜单中的数字。')


if __name__ == '__main__':
    try:
        main()
    except (AccountError, EOFError, KeyboardInterrupt) as error:
        print(f'\n{error or "输入已取消，请重新运行 mediadock users。"}', file=sys.stderr)
        raise SystemExit(1)
