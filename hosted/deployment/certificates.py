"""Certificate identity and validity checks using the host OpenSSL utility."""
from __future__ import annotations

import datetime
import ipaddress
import json
import tempfile
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import time

from .config import DeployError


def inspect_certificate(certificate, hostname=None, key=None):
    certificate = Path(certificate)
    if key is not None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        try:
            context.load_cert_chain(str(certificate), str(key), password=b'')
        except (OSError, ssl.SSLError) as error:
            raise DeployError('证书链和私钥无法加载或不匹配，请检查 PEM 文件。') from error
    if not shutil.which('openssl'):
        raise DeployError('检查证书需要 OpenSSL。Ubuntu/Debian 可运行 apt-get install -y openssl。')
    result = subprocess.run(['openssl', 'x509', '-in', str(certificate), '-noout', '-dates', '-issuer', '-text'],
                            capture_output=True, text=True, timeout=15)
    if result.returncode:
        raise DeployError('无法读取 PEM 证书的有效期和 subjectAltName。')
    text = result.stdout
    try:
        beginning = ssl.cert_time_to_seconds(re.search(r'^notBefore=(.+)$', text, re.M)[1])
        ending = ssl.cert_time_to_seconds(re.search(r'^notAfter=(.+)$', text, re.M)[1])
    except (TypeError, ValueError) as error:
        raise DeployError('无法读取证书有效期。') from error
    if time.time() < beginning:
        raise DeployError('证书尚未生效，请检查服务器时间和证书。')
    if time.time() >= ending:
        raise DeployError('证书已过期，请提供续期后的证书。')
    if hostname:
        try:
            address = ipaddress.ip_address(hostname)
        except ValueError:
            names = re.findall(r'DNS:([^,\s]+)', text)
            matched = any(name.lower() == hostname.lower() or
                          (name.startswith('*.') and hostname.count('.') == name.count('.')
                           and hostname.lower().endswith(name[1:].lower())) for name in names)
        else:
            names = re.findall(r'IP Address:([^,\s]+)', text)
            matched = any(ipaddress.ip_address(name) == address for name in names)
        if not matched:
            raise DeployError(f'证书的 subjectAltName 未覆盖访问地址 {hostname}，配置未应用。')
    issuer = re.search(r'^issuer=\s*(.+)$', text, re.M)
    return {'issuer': issuer[1][:180] if issuer else '未知', 'expires_at': int(ending),
            'expires': datetime.datetime.fromtimestamp(ending, datetime.timezone.utc).strftime('%Y-%m-%d UTC'),
            'days': max(0, int((ending - time.time()) // 86400))}


def replace_file(target, content):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as output:
        pending = Path(output.name)
        try:
            output.write(content)
            output.flush()
            pending.replace(target)
        finally:
            pending.unlink(missing_ok=True)


def save_pair(directory, certificate, key):
    directory.mkdir(mode=0o700, exist_ok=True)
    directory.chmod(0o700)
    for source, name in ((certificate, 'cert.pem'), (key, 'key.pem')):
        replace_file(directory / name, source.read_bytes())
    replace_file(directory / 'sources.json', json.dumps({'certificate': str(certificate), 'key': str(key)}).encode())
    replace_file(directory / 'Caddyfile', (Path(__file__).resolve().parents[1] / 'caddy/manual.Caddyfile').read_bytes())
