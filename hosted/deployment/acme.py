"""Configure Caddy automatic HTTPS without putting DNS credentials into Compose."""
from __future__ import annotations

import getpass
import json
from pathlib import Path
import re
import shutil
import socket
import sys

from . import cloudflare, webroot
from .config import Cancelled, DeployError, ask, host, selection

PROVIDERS = {
    '1': ('cloudflare', (('CF_API_TOKEN', 'Cloudflare API Token，需指定域的 Zone Read 和 DNS Edit 权限'),)),
    '2': ('alidns', (('ALIYUN_ACCESS_KEY_ID', '阿里云 RAM AccessKey ID'),
                     ('ALIYUN_ACCESS_KEY_SECRET', '阿里云 RAM AccessKey Secret'))),
    '4': ('huaweicloud', (('HUAWEICLOUD_ACCESS_KEY_ID', '华为云 Access Key ID'),
                         ('HUAWEICLOUD_SECRET_ACCESS_KEY', '华为云 Secret Access Key'))),
    '3': ('tencentcloud', (('TENCENTCLOUD_SECRET_ID', '腾讯云 DNSPod SecretId'),
                           ('TENCENTCLOUD_SECRET_KEY', '腾讯云 DNSPod SecretKey'))),
}


def domain(value):
    value = host(value)
    if '.' not in value or re.fullmatch(r'[0-9.]+', value) or value.endswith(('.localhost', '.local')):
        raise DeployError('自动 HTTPS 请输入自己拥有的公网域名。仅有 IP 时可选择 HTTP 测试或自备含 IP 的证书。')
    return value


def secret(prompt):
    if not sys.stdin.isatty():
        raise DeployError('DNS 密钥必须在交互终端隐藏输入，请通过 SSH 登录服务器后运行向导。请勿把密钥发到聊天中。')
    while True:
        value = getpass.getpass(prompt + '（隐藏输入，无密钥请直接回车或输入 0 返回）  ').strip()
        if value in ('', '0'):
            raise Cancelled('已返回验证方式选择，域名和端口已保留。')
        if len(value) <= 4096 and not any(ord(char) < 33 or ord(char) == 127 for char in value):
            return value
        print('密钥不能含空白或控制字符，最长 4096 个字符。可直接回车返回。')


def dns_hints(hostname):
    try:
        addresses = sorted({str(item[4][0]) for item in socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)})
        print('当前服务器解析该域名得到  ' + ', '.join(addresses))
        print('请与服务器公网地址核对，同时检查 A 和 AAAA 记录。以上检查不代表公网可达。')
    except OSError:
        print('当前无法解析该域名。请先完成 DNS 解析，否则证书申请或浏览器访问可能失败。')


def has_credentials(hosted, provider):
    for name, fields in PROVIDERS.values():
        if provider == name:
            return all((hosted / 'acme/secrets' / field).is_file() and
                       (hosted / 'acme/secrets' / field).stat().st_size for field, _ in fields)
    return False


def choose_provider(hosted, previous=None, replace=False, *, hostname=None):
    print('域名解析服务商  1 Cloudflare  2 阿里云 DNS  3 腾讯云 DNSPod  4 华为云 DNS')
    default = next((k for k, (name, _) in PROVIDERS.items() if name == previous), None)
    provider, fields = PROVIDERS[ask('选择 DNS 服务商，输入 0 返回', default, lambda v: selection(v, PROVIDERS))]
    if not replace and previous == provider and has_credentials(hosted, provider):
        print('沿用已保存的 DNS 授权。更换授权可使用 mediadock certificate。')
        return provider, None
    print('请使用仅授权所需域名和 DNS 记录管理权限的密钥，密钥只写入服务器私有文件。')
    if provider == 'cloudflare':
        cloudflare.authorization_help(hostname)
    return provider, {name: secret(prompt) for name, prompt in fields}


def save_automatic(hosted, values, credentials=None, *, root=None):
    number = int(values['MEDIADOCK_TLS_PORT'])
    method = values['MEDIADOCK_ACME_METHOD']
    service = {'ports': [f'0.0.0.0:{number}:8443']}
    if method in ('http', 'both'):
        service['ports'].append('0.0.0.0:80:8080')
    if method == 'webroot':
        service['volumes'] = [webroot.mount(root)]
    directory = Path(hosted) / 'acme'
    directory.mkdir(mode=0o700, exist_ok=True)
    directory.chmod(0o700)
    secrets = directory / 'secrets'
    if credentials is not None or method != 'dns':
        if secrets.exists():
            shutil.rmtree(secrets)
        secrets.mkdir(mode=0o700)
    for name, value in (credentials or {}).items():
        target = secrets / name
        target.write_text(value)
        target.chmod(0o600)
    (directory / 'Caddyfile').write_text(caddyfile(values))
    (directory / 'Caddyfile').chmod(0o600)
    (Path(hosted) / 'compose.auto.yaml').write_text(json.dumps({'services': {'autohttps': service}}, indent=2) + '\n')
    print('MediaDock 将自动申请并续期证书。请保持域名解析和验证方式长期可用。')


def caddyfile(values):
    hostname = domain(values['MEDIADOCK_ORIGIN'].split('://', 1)[1].split(':', 1)[0])
    method, provider = values['MEDIADOCK_ACME_METHOD'], values['MEDIADOCK_ACME_PROVIDER']
    lines = ['{', '  admin off', '  persist_config off', '  auto_https disable_redirects',
             '  http_port 8080', '  https_port 8443', '  servers {', '    protocols h1 h2', '  }', '}',
             f'https://{hostname}:8443 {{', '  tls {', '    issuer acme {']
    if method == 'webroot':
        lines.insert(1, f'  storage mediadock_webroot {hostname} {webroot.MOUNT}')
    if method not in ('http', 'both', 'webroot'):
        lines.append('      disable_http_challenge')
    if method not in ('tls', 'both'):
        lines.append('      disable_tlsalpn_challenge')
    if method == 'dns':
        if provider == 'cloudflare':
            lines.append('      dns cloudflare {env.CF_API_TOKEN}')
        elif provider == 'alidns':
            lines += ['      dns alidns {', '        access_key_id {env.ALIYUN_ACCESS_KEY_ID}',
                      '        access_key_secret {env.ALIYUN_ACCESS_KEY_SECRET}', '      }']
        elif provider == 'huaweicloud':
            lines += ['      dns huaweicloud {', '        access_key_id {env.HUAWEICLOUD_ACCESS_KEY_ID}',
                      '        secret_access_key {env.HUAWEICLOUD_SECRET_ACCESS_KEY}', '      }']
        elif provider == 'tencentcloud':
            lines += ['      dns tencentcloud {', '        secret_id {env.TENCENTCLOUD_SECRET_ID}',
                      '        secret_key {env.TENCENTCLOUD_SECRET_KEY}', '      }']
        else:
            raise DeployError('DNS 服务商无效。')
    lines += ['    }', '  }', '  reverse_proxy mediadock:18115', '}', '']
    return '\n'.join(lines)
