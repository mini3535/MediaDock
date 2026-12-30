"""Validate deployment settings and run a readable terminal wizard."""
from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
from urllib.parse import urlsplit

KEYS = ('MEDIADOCK_MODE', 'MEDIADOCK_ORIGIN', 'MEDIADOCK_HTTP_PORT', 'MEDIADOCK_ADMIN_PORT',
        'MEDIADOCK_TLS_PORT', 'MEDIADOCK_BIND', 'MEDIADOCK_ALLOW_HTTP')
HOST = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')


class DeployError(RuntimeError):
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
    if mode not in ('http', 'proxy', 'tls', 'local'):
        raise DeployError('部署模式无效，请重新配置。')
    numbers = [port(values.get(key, '')) for key in ('MEDIADOCK_HTTP_PORT', 'MEDIADOCK_ADMIN_PORT')]
    if mode == 'tls':
        numbers.append(port(values['MEDIADOCK_TLS_PORT']))
    if len(set(numbers)) != len(numbers):
        raise DeployError('应用、后台和 HTTPS 端口需要使用不同的端口号。')
    if mode == 'http':
        if target.scheme != 'http' or values['MEDIADOCK_BIND'] != '0.0.0.0' or values['MEDIADOCK_ALLOW_HTTP'] != '1':
            raise DeployError('公网 HTTP 模式的绑定或协议配置不匹配。')
        if (target.port or 80) != numbers[0]:
            raise DeployError('浏览器地址中的 HTTP 端口需要与发布端口一致。')
    else:
        if values['MEDIADOCK_BIND'] != '127.0.0.1' or values['MEDIADOCK_ALLOW_HTTP'] != '0':
            raise DeployError('HTTPS 和本机模式的应用端口应仅绑定回环地址。')
        if mode in ('proxy', 'tls') and target.scheme != 'https':
            raise DeployError('HTTPS 模式需要使用 https:// 地址。')
        if mode == 'local' and (target.scheme != 'http' or target.hostname not in ('127.0.0.1', 'localhost') or target.port != numbers[0]):
            raise DeployError('旧版本机配置无效，请重新运行 configure。')
        if mode == 'tls' and (target.port or 443) != numbers[2]:
            raise DeployError('浏览器地址中的 HTTPS 端口需要与发布端口一致。')
    return values


def save_settings(path, values):
    pending = path.with_name(path.name + '.pending')
    pending.write_text(''.join(f'{key}={values[key]}\n' for key in KEYS))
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


def wizard(hosted, available):
    print('\nMediaDock 部署向导\n')
    print('1  IP 或域名 + HTTP 端口直接访问\n   例如 http://203.0.113.10:18115，无需域名和证书，不使用 80/443。')
    print('   HTTP 明文传输账号和密码，建议先用于受信任网络，正式使用可切换 HTTPS。\n')
    print('2  使用已有的 HTTPS 反向代理\n   适合已安装宝塔、Nginx 或 Caddy。填写最终 HTTPS 地址，应用仅监听本机。')
    print('   80/443 已被现有网站占用时，可给原反代增加站点，也可使用原反代支持的其他 HTTPS 端口。\n')
    print('3  自带证书的独立 HTTPS 端口\n   例如 https://media.example.com:18443 或证书覆盖的 IP。')
    print('   需要已有 PEM 证书和私钥，无需占用 80/443，向导会启动独立 TLS 服务。\n')
    def mode_choice(value):
        if value not in ('1', '2', '3'):
            raise DeployError('请选择 1、2 或 3。')
        return value
    choice = ask('选择部署方式', '1', mode_choice)
    values = dict(MEDIADOCK_MODE={'1': 'http', '2': 'proxy', '3': 'tls'}[choice],
                  MEDIADOCK_ALLOW_HTTP='1' if choice == '1' else '0',
                  MEDIADOCK_BIND='0.0.0.0' if choice == '1' else '127.0.0.1', MEDIADOCK_TLS_PORT='18443')
    public_host = None
    if choice in ('1', '3'):
        public_host = ask('输入浏览器访问的服务器公网 IPv4 或已解析域名', suggested_host(), host)
        print('请填写服务器控制台显示的公网 IP。内网 IP 只能在对应内网中访问。')
    else:
        target = ask('浏览器最终访问的 HTTPS 完整地址', validate=lambda value: origin(value.rstrip('/'), 'https').geturl())
        values['MEDIADOCK_ORIGIN'] = target
    used = set()

    def request_port(prompt, default, bind, service):
        def validate(value):
            number = port(value)
            if number in used:
                raise DeployError('此端口已用于本次部署的另一项服务，请换一个。')
            available(bind, number, service)
            return number
        number = ask(prompt, default, validate)
        used.add(number)
        return str(number)

    values['MEDIADOCK_HTTP_PORT'] = request_port(
        '浏览器直接访问的 HTTP 端口' if choice == '1' else '应用本机端口，提供给反代使用',
        18115, values['MEDIADOCK_BIND'], 'mediadock')
    values['MEDIADOCK_ADMIN_PORT'] = request_port('PocketBase 本机管理端口，不对公网开放', 8090, '127.0.0.1', 'pocketbase')
    if choice == '1':
        number = int(values['MEDIADOCK_HTTP_PORT'])
        values['MEDIADOCK_ORIGIN'] = f'http://{public_host}' + (f':{number}' if number != 80 else '')
    elif choice == '3':
        values['MEDIADOCK_TLS_PORT'] = request_port('浏览器访问的 HTTPS 端口，80/443 被占用可用 18443', 18443, '0.0.0.0', 'tls')
        number = int(values['MEDIADOCK_TLS_PORT'])
        values['MEDIADOCK_ORIGIN'] = f'https://{public_host}' + (f':{number}' if number != 443 else '')
        certificate = ask('PEM 完整证书链文件的绝对路径', validate=lambda value: existing_file(value))
        key = ask('PEM 私钥文件的绝对路径', validate=lambda value: existing_file(value))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        try:
            context.load_cert_chain(str(certificate), str(key))
        except (OSError, ssl.SSLError) as error:
            raise DeployError(f'证书或私钥不可用，配置未保存。{error}') from error
        tls = hosted / 'tls'
        tls.mkdir(mode=0o700, exist_ok=True)
        tls.chmod(0o700)
        for source, name in ((certificate, 'cert.pem'), (key, 'key.pem')):
            destination = tls / name
            if source.resolve() != destination.resolve():
                shutil.copyfile(source, destination)
            destination.chmod(0o600)
        (tls / 'Caddyfile').write_text('{\n  admin off\n  auto_https off\n}\n:8443 {\n  tls /certs/cert.pem /certs/key.pem\n  reverse_proxy mediadock:18115\n}\n')
    save_settings(hosted / '.env', values)
    print(f'\n已保存部署配置。浏览器地址为 {values["MEDIADOCK_ORIGIN"]}')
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
            raise DeployError(f'端口 {number} 无法绑定，可能已被占用或权限不足，请换一个端口。') from error
