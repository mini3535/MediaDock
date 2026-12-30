"""Configure Caddy automatic HTTPS without putting DNS credentials into Compose."""
from __future__ import annotations

import getpass
import json
from pathlib import Path
import re
import shutil
import socket
import sys

from .config import DeployError, ask, host, selection

PROVIDERS = {
    '1': ('cloudflare', (('CF_API_TOKEN', 'Cloudflare API Token，需指定域的 Zone Read 和 DNS Edit 权限'),)),
    '2': ('alidns', (('ALIYUN_ACCESS_KEY_ID', '阿里云 RAM AccessKey ID'),
                     ('ALIYUN_ACCESS_KEY_SECRET', '阿里云 RAM AccessKey Secret'))),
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
        value = getpass.getpass(prompt + '  ').strip()
        if value and len(value) <= 4096 and not any(ord(char) < 33 or ord(char) == 127 for char in value):
            return value
        print('密钥不能为空、含空白或控制字符，最长 4096 个字符。')


def dns_hints(hostname):
    try:
        addresses = sorted({str(item[4][0]) for item in socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)})
        print('当前服务器解析该域名得到  ' + ', '.join(addresses))
        print('请与服务器公网地址核对，同时检查 A 和 AAAA 记录。以上检查不代表公网可达。')
    except OSError:
        print('当前无法解析该域名。请先完成 DNS 解析，否则证书申请或浏览器访问可能失败。')


def configure(hosted, values, request_port, report):
    hostname = ask('自动 HTTPS 的公网域名，不含协议和端口', validate=domain)
    dns_hints(hostname)
    print('\n证书验证方式')
    print('1  HTTP 验证，需要公网 TCP 80 可达，网页 HTTPS 端口可以自选。')
    print('2  TLS 验证，需要公网 TCP 443 可达，网页同时使用 443。')
    print('3  DNS 验证，适合 80/443 被占用，需要域名解析服务商 API 密钥。')
    preferred = '1' if report['ports'][80] else '2' if report['ports'][443] else '3'
    def validate_method(value):
        choice(value, ('1', '2', '3'))
        required = {'1': 80, '2': 443}.get(value)
        if required and not report['ports'][required]:
            raise DeployError(f'端口 {required} 当前不可用，请选择 DNS 验证或返回使用已有反代。')
        return value
    method = ask('选择证书验证方式，输入 0 返回', preferred, validate_method)
    values['MEDIADOCK_ACME_METHOD'] = {'1': 'http', '2': 'tls', '3': 'dns'}[method]
    values['MEDIADOCK_ACME_PROVIDER'] = 'none'
    credentials = {}
    if method == '1':
        request_port('HTTP 验证必须使用公网端口，请回车确认 80', 80, '0.0.0.0', 'autohttps', exact=80)
    values['MEDIADOCK_TLS_PORT'] = request_port(
        '浏览器访问的 HTTPS 端口' + ('，TLS 验证必须使用 443' if method == '2' else '，可用 18443 等其他端口'),
        443 if report['ports'][443] else 18443, '0.0.0.0', 'autohttps', exact=443 if method == '2' else None)
    if method == '3':
        print('DNS 服务商  1 Cloudflare  2 阿里云 DNS  3 腾讯云 DNSPod')
        provider, fields = PROVIDERS[ask('选择 DNS 服务商', validate=lambda value: choice(value, ('1', '2', '3')))]
        print('请使用仅授权所需域名和 DNS 记录管理权限的密钥。密钥仅写入服务器私有文件。')
        for name, prompt in fields:
            credentials[name] = secret(prompt)
        values['MEDIADOCK_ACME_PROVIDER'] = provider
    number = int(values['MEDIADOCK_TLS_PORT'])
    values['MEDIADOCK_ORIGIN'] = 'https://' + hostname + (f':{number}' if number != 443 else '')
    directory = Path(hosted) / 'acme'
    directory.mkdir(mode=0o700, exist_ok=True)
    directory.chmod(0o700)
    secrets = directory / 'secrets'
    shutil.rmtree(secrets, ignore_errors=True)
    secrets.mkdir(mode=0o700)
    for name, value in credentials.items():
        target = secrets / name
        target.write_text(value)
        target.chmod(0o600)
    (directory / 'Caddyfile').write_text(caddyfile(values))
    (directory / 'Caddyfile').chmod(0o600)
    bindings = [f'0.0.0.0:{number}:8443']
    if method == '1':
        bindings.append('0.0.0.0:80:8080')
    (Path(hosted) / 'compose.auto.yaml').write_text(json.dumps({'services': {'autohttps': {'ports': bindings}}}, indent=2) + '\n')
    print('证书将由 Caddy 申请并持续自动续期。申请期间请保持验证端口或 DNS API 权限可用。')


def choice(value, choices):
    return selection(value, choices)


def caddyfile(values):
    hostname = domain(values['MEDIADOCK_ORIGIN'].split('://', 1)[1].split(':', 1)[0])
    method, provider = values['MEDIADOCK_ACME_METHOD'], values['MEDIADOCK_ACME_PROVIDER']
    lines = ['{', '  admin off', '  persist_config off', '  auto_https disable_redirects',
             '  http_port 8080', '  https_port 8443', '  servers {', '    protocols h1 h2', '  }', '}',
             f'https://{hostname}:8443 {{', '  tls {', '    issuer acme {']
    if method != 'http':
        lines.append('      disable_http_challenge')
    if method != 'tls':
        lines.append('      disable_tlsalpn_challenge')
    if method == 'dns':
        if provider == 'cloudflare':
            lines.append('      dns cloudflare {env.CF_API_TOKEN}')
        elif provider == 'alidns':
            lines += ['      dns alidns {', '        access_key_id {env.ALIYUN_ACCESS_KEY_ID}',
                      '        access_key_secret {env.ALIYUN_ACCESS_KEY_SECRET}', '      }']
        elif provider == 'tencentcloud':
            lines += ['      dns tencentcloud {', '        secret_id {env.TENCENTCLOUD_SECRET_ID}',
                      '        secret_key {env.TENCENTCLOUD_SECRET_KEY}', '      }']
        else:
            raise DeployError('DNS 服务商无效。')
    lines += ['    }', '  }', '  reverse_proxy mediadock:18115', '}', '']
    return '\n'.join(lines)
