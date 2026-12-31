"""Validate deployment settings and run a readable terminal wizard."""
from __future__ import annotations

import errno
import ipaddress
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
from urllib.parse import urlsplit

KEYS = ('MEDIADOCK_MODE', 'MEDIADOCK_ORIGIN', 'MEDIADOCK_HTTP_PORT', 'MEDIADOCK_ADMIN_PORT',
        'MEDIADOCK_TLS_PORT', 'MEDIADOCK_BIND', 'MEDIADOCK_ALLOW_HTTP',
        'MEDIADOCK_ACME_METHOD', 'MEDIADOCK_ACME_PROVIDER')
HOST = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')


class DeployError(RuntimeError):
    pass


class LoopbackMismatch(DeployError):
    """An old HTTP installation saved an external URL with a loopback listener."""
    def __init__(self, values):
        self.values = values
        super().__init__('旧版设置的网址与访问范围不一致。当前仅监听本机，无法分享这个地址。请运行 mediadock configure 重新选择访问范围。')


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
        address = ipaddress.ip_address(bind_address(values['MEDIADOCK_BIND']))
        if (target.port or 80) != numbers[0]:
            raise DeployError('浏览器地址中的 HTTP 端口需要与发布端口一致。')
        if address.is_loopback and target.hostname not in (str(address), 'localhost'):
            raise LoopbackMismatch(values)
    else:
        if values['MEDIADOCK_BIND'] != '127.0.0.1' or values['MEDIADOCK_ALLOW_HTTP'] != '0':
            raise DeployError('HTTPS 和本机模式的应用端口应仅绑定回环地址。')
        if mode in ('proxy', 'tls', 'auto') and target.scheme != 'https':
            raise DeployError('HTTPS 模式需要使用 https:// 地址。')
        if mode == 'local' and (target.scheme != 'http' or target.hostname not in ('127.0.0.1', 'localhost') or (target.port or 80) != numbers[0]):
            raise DeployError('旧版本机配置无效，请重新运行 configure。')
        if mode in ('tls', 'auto') and (target.port or 443) != numbers[2]:
            raise DeployError('浏览器地址中的 HTTPS 端口需要与发布端口一致。')
    if mode == 'auto':
        from .acme import domain
        domain(target.hostname)
        method = values.get('MEDIADOCK_ACME_METHOD')
        provider = values.get('MEDIADOCK_ACME_PROVIDER')
        if method not in ('http', 'tls', 'dns', 'both', 'webroot'):
            raise DeployError('自动 HTTPS 验证方式无效。')
        if method in ('tls', 'both') and numbers[2] != 443:
            raise DeployError('TLS 验证需要公网 HTTPS 端口 443。')
        if method in ('http', 'both', 'webroot') and 80 in numbers:
            raise DeployError('HTTP 验证需要使用公网端口 80，请为项目的其他服务更换端口。')
        if (method == 'dns' and provider not in ('cloudflare', 'alidns', 'tencentcloud', 'huaweicloud')) or (method != 'dns' and provider != 'none'):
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
    if value not in tuple(choices):
        raise DeployError('请选择 ' + '、'.join(choices) + '，输入 0 返回。')
    return value


def wizard(hosted, available, edit=None, *, automatic=None):
    from .wizard import configure
    return configure(hosted, available, edit, automatic=automatic)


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
