"""Validate deployment settings and run a readable terminal wizard."""
from __future__ import annotations

import errno
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
from urllib.parse import urlsplit

KEYS = ('MEDIADOCK_MODE', 'MEDIADOCK_ORIGIN', 'MEDIADOCK_HTTP_PORT', 'MEDIADOCK_ADMIN_PORT',
        'MEDIADOCK_TLS_PORT', 'MEDIADOCK_BIND', 'MEDIADOCK_ALLOW_HTTP',
        'MEDIADOCK_ACME_METHOD', 'MEDIADOCK_ACME_PROVIDER')
HOST = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')


class DeployError(RuntimeError):
    pass


class Cancelled(Exception):
    pass


def port(value):
    if not re.fullmatch(r'[1-9][0-9]{0,4}', str(value)) or int(value) > 65535:
        raise DeployError('端口需要是 1–65535 内的整数。')
    return int(value)


def host(value):
    value = value.strip().lower()
    if len(value) > 253 or not HOST.fullmatch(value):
        raise DeployError('请输入 IPv4 地址或域名，不要填写协议、端口或路径。目前部署向导不支持 IPv6 地址。')
    if re.fullmatch(r'[0-9.]+', value):
        try:
            ipaddress.IPv4Address(value)
        except ValueError as error:
            raise DeployError('IPv4 地址格式有误。') from error
    return value


def origin(value, scheme=None):
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ('http', 'https') or (scheme and parsed.scheme != scheme) or
                not parsed.hostname or parsed.username is not None or parsed.password is not None or
                parsed.path or parsed.query or parsed.fragment):
            raise ValueError
        hostname = host(parsed.hostname)
        number = port(parsed.port or (443 if parsed.scheme == 'https' else 80))
        suffix = '' if number == (443 if parsed.scheme == 'https' else 80) else f':{number}'
        if value != f'{parsed.scheme}://{hostname}{suffix}':
            raise ValueError
        return parsed
    except (ValueError, DeployError) as error:
        raise DeployError('请输入完整站点地址，例如 https://media.example.com 或 https://media.example.com:18443，不含路径。') from error


def read_settings(path):
    if not path.is_file():
        raise DeployError('尚未配置，请运行 sh hosted/manage.sh install。')
    values = {}
    for line in path.read_text().splitlines():
        if line and not line.startswith('#'):
            key, separator, value = line.partition('=')
            if not separator or key in values or key not in KEYS:
                raise DeployError('hosted/.env 含有未知、重复或无效配置。请运行 sh hosted/manage.sh configure。')
            values[key] = value
    target = origin(values.get('MEDIADOCK_ORIGIN', ''))
    # Migrate the previous loopback-only format without exposing it.
    values.setdefault('MEDIADOCK_MODE', 'local' if target.scheme == 'http' else 'proxy')
    values.setdefault('MEDIADOCK_BIND', '127.0.0.1')
    values.setdefault('MEDIADOCK_ALLOW_HTTP', '0')
    values.setdefault('MEDIADOCK_TLS_PORT', '18443')
    mode = values['MEDIADOCK_MODE']
    if mode not in ('http', 'proxy', 'tls', 'auto', 'local'):
        raise DeployError('部署模式无效，请重新配置。')
    numbers = [port(values.get(key, '')) for key in ('MEDIADOCK_HTTP_PORT', 'MEDIADOCK_ADMIN_PORT')]
    if mode in ('tls', 'auto'):
        numbers.append(port(values['MEDIADOCK_TLS_PORT']))
    if len(set(numbers)) != len(numbers):
        raise DeployError('应用、后台和 HTTPS 端口需要使用不同的端口号。')
    if mode == 'http':
        if target.scheme != 'http' or values['MEDIADOCK_ALLOW_HTTP'] != '1':
            raise DeployError('公网 HTTP 模式的绑定或协议配置不匹配。')
        bind_address(values['MEDIADOCK_BIND'])
        if (target.port or 80) != numbers[0]:
            raise DeployError('浏览器地址中的 HTTP 端口需要与发布端口一致。')
    else:
        if values['MEDIADOCK_BIND'] != '127.0.0.1' or values['MEDIADOCK_ALLOW_HTTP'] != '0':
            raise DeployError('HTTPS 和本机模式的应用端口应仅绑定回环地址。')
        if mode in ('proxy', 'tls', 'auto') and target.scheme != 'https':
            raise DeployError('HTTPS 模式需要使用 https:// 地址。')
        if mode == 'local' and (target.scheme != 'http' or target.hostname not in ('127.0.0.1', 'localhost') or target.port != numbers[0]):
            raise DeployError('旧版本机配置无效，请重新运行 configure。')
        if mode in ('tls', 'auto') and (target.port or 443) != numbers[2]:
            raise DeployError('浏览器地址中的 HTTPS 端口需要与发布端口一致。')
    if mode == 'auto':
        from .acme import domain
        domain(target.hostname)
        method = values.get('MEDIADOCK_ACME_METHOD')
        provider = values.get('MEDIADOCK_ACME_PROVIDER')
        if method not in ('http', 'tls', 'dns'):
            raise DeployError('自动 HTTPS 验证方式无效。')
        if method == 'tls' and numbers[2] != 443:
            raise DeployError('TLS 验证需要公网 HTTPS 端口 443。')
        if method == 'http' and 80 in numbers:
            raise DeployError('HTTP 验证需要独占公网端口 80，请为其他服务更换端口。')
        if (method == 'dns' and provider not in ('cloudflare', 'alidns', 'tencentcloud')) or (method != 'dns' and provider != 'none'):
            raise DeployError('DNS 验证服务商无效。')
    return values


def save_settings(path, values):
    pending = path.with_name(path.name + '.pending')
    pending.write_text(''.join(f'{key}={values[key]}\n' for key in KEYS if key in values))
    pending.chmod(0o600)
    try:
        read_settings(pending)
        if path.exists():
            shutil.copyfile(path, path.with_name(path.name + '.previous'))
            path.with_name(path.name + '.previous').chmod(0o600)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def ask(prompt, default=None, validate=lambda value: value):
    while True:
        suffix = f' [{default}]' if default is not None else ''
        try:
            answer = input(f'{prompt}{suffix}  ').strip()
        except EOFError as error:
            raise DeployError('输入已结束，配置未完成。请在交互终端重新运行安装命令。') from error
        answer = answer or (str(default) if default is not None else '')
        try:
            return validate(answer)
        except (DeployError, ValueError) as error:
            print(error)


def suggested_host():
    addresses = os.getenv('SSH_CONNECTION', '').split()
    if len(addresses) == 4:
        try:
            address = ipaddress.ip_address(addresses[2])
            if address.version == 4 and address.is_global:
                return str(address)
        except ValueError:
            pass
    return None


def bind_address(value):
    try:
        address = ipaddress.IPv4Address(value)
        if address.is_multicast or address == ipaddress.IPv4Address('255.255.255.255'):
            raise ValueError
        return str(address)
    except ValueError as error:
        raise DeployError('请输入有效的本机监听 IPv4，例如 127.0.0.1、0.0.0.0 或本机局域网 IP。') from error


def selection(value, choices):
    if value == '0':
        raise Cancelled('已返回，当前配置保持不变。')
    if value not in choices:
        raise DeployError('请选择 ' + '、'.join(choices) + '，输入 0 返回。')
    return value


def wizard(hosted, available):
    from .environment import detect, show
    print('\nMediaDock 部署向导')
    report = detect(available)
    preferred = show(report)
    print('\n请选择服务访问方式')
    print('1  自动配置 HTTPS，有域名时推荐\n   自动申请和续期证书。支持 DNS 验证及其他 HTTPS 端口。\n   例如 https://media.example.com 或 https://media.example.com:18443\n')
    print('2  使用已有 HTTPS 反向代理\n   适合已有宝塔、Nginx、Caddy 的服务器，可复用现有 443。\n   例如 https://media.example.com，安装后提供配置模板。\n')
    print('3  自备证书的独立 HTTPS\n   提供 PEM 证书和私钥，端口可自选，不要求占用 80/443。\n   例如 https://media.example.com:18443\n')
    print('4  HTTP 直接访问，仅供可信网络或临时测试\n   无需域名和证书，账号密码以明文传输。默认仅监听本机。\n   例如 http://127.0.0.1:18115，开放公网需明确确认。\n')
    print('0  返回，保留当前配置\n')
    choice = ask('选择部署方式', preferred, lambda value: selection(value, ('1', '2', '3', '4')))
    values = dict(MEDIADOCK_MODE={'1': 'auto', '2': 'proxy', '3': 'tls', '4': 'http'}[choice],
                  MEDIADOCK_ALLOW_HTTP='1' if choice == '4' else '0',
                  MEDIADOCK_BIND='127.0.0.1', MEDIADOCK_TLS_PORT='18443')
    public_host = None
    if choice in ('3', '4'):
        public_host = ask('浏览器访问的 IPv4 或已解析域名，不含协议和端口', '127.0.0.1' if choice == '4' else suggested_host(), host)
        if choice == '4':
            print('127.0.0.1 仅本机访问。局域网可填写本机内网 IP。0.0.0.0 将允许所有网卡接收连接。')
            values['MEDIADOCK_BIND'] = ask('应用监听 IPv4', '127.0.0.1', bind_address)
    elif choice == '2':
        values['MEDIADOCK_ORIGIN'] = ask('浏览器最终访问的 HTTPS 完整地址', validate=lambda value: origin(value.rstrip('/'), 'https').geturl())
    used = set()

    def request_port(prompt, default, bind, service, exact=None):
        def validate(value):
            if value == '0':
                raise Cancelled('已返回，当前配置保持不变。')
            number = port(value)
            if exact is not None and number != exact:
                raise DeployError(f'此验证方式必须使用公网端口 {exact}。其他端口请返回选择 DNS 验证。')
            if number in used:
                raise DeployError('此端口已用于本次部署的另一项服务，请换一个。')
            available(bind, number, service)
            return number
        if exact is None:
            for candidate in (int(default), int(default) + 1, 19115, 19443):
                try:
                    validate(str(candidate))
                    if candidate != int(default):
                        print(f'默认端口 {default} 当前不可用，建议使用 {candidate}，也可填写其他空闲端口。')
                    default = candidate
                    break
                except DeployError:
                    continue
        number = ask(prompt + '，输入 0 返回', default, validate)
        used.add(number)
        return str(number)

    values['MEDIADOCK_HTTP_PORT'] = request_port(
        '浏览器直接访问的 HTTP 端口' if choice == '4' else '应用本机后端端口',
        18115, values['MEDIADOCK_BIND'], 'mediadock')
    values['MEDIADOCK_ADMIN_PORT'] = request_port('PocketBase 本机管理端口，无需对公网放行', 8090, '127.0.0.1', 'pocketbase')
    if choice == '4':
        number = int(values['MEDIADOCK_HTTP_PORT'])
        values['MEDIADOCK_ORIGIN'] = f'http://{public_host}' + (f':{number}' if number != 80 else '')
        if not ipaddress.ip_address(values['MEDIADOCK_BIND']).is_loopback:
            print('警告，HTTP 会明文传输账号、密码和会话。正式公网使用请返回选择 HTTPS。')
            ask('确认仍开放 HTTP 时请输入 HTTP，输入 0 返回', validate=lambda value: selection(value, ('HTTP',)))
        else:
            print('当前仅监听本机，远程浏览器需要 SSH 转发。选择 HTTPS 或重新配置监听地址后才能直接远程访问。')
    elif choice == '3':
        from .certificates import inspect_certificate
        values['MEDIADOCK_TLS_PORT'] = request_port('浏览器访问的 HTTPS 端口', 18443, '0.0.0.0', 'tls')
        number = int(values['MEDIADOCK_TLS_PORT'])
        values['MEDIADOCK_ORIGIN'] = f'https://{public_host}' + (f':{number}' if number != 443 else '')
        tls = hosted / 'tls'
        defaults = {}
        try:
            defaults = json.loads((tls / 'sources.json').read_text())
        except (OSError, ValueError):
            pass
        while True:
            certificate = ask('PEM 完整证书链文件的绝对路径', defaults.get('certificate') or (str(tls / 'cert.pem') if (tls / 'cert.pem').is_file() else None), existing_file)
            key = ask('PEM 私钥文件的绝对路径', defaults.get('key') or (str(tls / 'key.pem') if (tls / 'key.pem').is_file() else None), existing_file)
            try:
                metadata = inspect_certificate(certificate, public_host, key)
                break
            except DeployError as error:
                print(str(error) + ' 请重新选择文件，或按 Ctrl+C 返回。')
        print(f'证书有效期至 {metadata["expires"]}，剩余 {metadata["days"]} 天。')
        if metadata['days'] < 30:
            print('证书将在 30 天内到期，请安排续期。自动管理证书可选择部署方式 1。')
        tls.mkdir(mode=0o700, exist_ok=True)
        tls.chmod(0o700)
        for source, name in ((certificate, 'cert.pem'), (key, 'key.pem')):
            destination = tls / name
            if source.resolve() != destination.resolve():
                shutil.copyfile(source, destination)
            destination.chmod(0o600)
        (tls / 'sources.json').write_text(json.dumps({'certificate': str(certificate), 'key': str(key)}))
        (tls / 'sources.json').chmod(0o600)
        (tls / 'Caddyfile').write_text('{\n  admin off\n  auto_https off\n}\n:8443 {\n  tls /certs/cert.pem /certs/key.pem\n  reverse_proxy mediadock:18115\n}\n')
    elif choice == '1':
        from .acme import configure
        configure(hosted, values, request_port, report)
    save_settings(hosted / '.env', values)
    print(f'\n已保存待应用配置。浏览器地址为 {values["MEDIADOCK_ORIGIN"]}，验证成功后才会确认应用。')
    return values


def existing_file(value):
    path = Path(value).expanduser()
    if not path.is_absolute() or not path.is_file():
        raise DeployError('请输入已存在的文件的绝对路径。')
    return path


def check_port(bind, number):
    with socket.socket() as probe:
        try:
            probe.bind((bind, number))
        except OSError as error:
            if error.errno == errno.EACCES and number < 1024:
                # Docker publishes privileged ports using its daemon. The SSH user
                # may lack direct bind permission even when Docker can bind them.
                readable = False
                busy = False
                for name in ('/proc/net/tcp', '/proc/net/tcp6'):
                    try:
                        lines = Path(name).read_text().splitlines()[1:]
                        readable = True
                        busy |= any(len(parts := line.split()) > 3 and parts[3] == '0A'
                                    and int(parts[1].rsplit(':', 1)[1], 16) == number for line in lines)
                    except (OSError, ValueError):
                        continue
                try:
                    published = subprocess.run(['docker', 'ps', '--format', '{{.Ports}}'], capture_output=True, text=True, timeout=5)
                    busy |= f':{number}->' in published.stdout
                    if readable and not busy and published.returncode == 0:
                        return
                except (OSError, subprocess.TimeoutExpired):
                    pass
            raise DeployError(f'端口 {number} 无法绑定，可能已被占用或权限不足，请换一个端口。') from error
