"""Check an existing local site's HTTP-01 directory without editing its server configuration."""
from __future__ import annotations

from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import stat
import subprocess
from urllib.parse import urlsplit

from .config import DeployError

SUFFIX = Path('.well-known/acme-challenge')
MOUNT = '/run/mediadock-challenge'


def previous_root(hosted):
    """Recover the path from the managed overlay, including after a backup restore."""
    try:
        service = json.loads((hosted / 'compose.auto.yaml').read_text())['services']['autohttps']
        for mount in service.get('volumes', []):
            if isinstance(mount, dict) and mount.get('type') == 'bind' and mount.get('target') == MOUNT:
                directory = Path(mount['source'])
                if directory.is_absolute() and directory.parts[-2:] == SUFFIX.parts:
                    return directory.parent.parent
    except (ValueError, TypeError, KeyError, OSError, AttributeError):
        pass
    return None


def container_roots():
    """Consider only known public bind mounts of running HTTP servers. Never read their environment."""
    try:
        servers = subprocess.run(['docker', 'ps', '--format', '{{.ID}}|{{.Image}}|{{.Ports}}'],
                                 capture_output=True, text=True, timeout=4, check=True)
        ids = []
        for line in servers.stdout.splitlines():
            container, image, ports = line.split('|', 2)
            if ':80->' in ports and any(name in image.lower() for name in ('nginx', 'openresty', 'caddy', 'httpd', 'apache')):
                ids.append(container)
        if not ids:
            return
        mounts = subprocess.run(['docker', 'inspect', '--format', '{{json .Mounts}}', *ids[:8]],
                                capture_output=True, text=True, timeout=4, check=True)
        for line in mounts.stdout.splitlines():
            for mount in json.loads(line):
                if mount['Type'] == 'bind' and mount['Destination'] in (
                    '/usr/share/nginx/html', '/usr/share/caddy', '/var/www/certbot', '/var/www/html',
                    '/usr/local/apache2/htdocs', '/var/lib/letsencrypt', '/usr/local/openresty/nginx/html'
                ):
                    yield Path(mount['Source'])
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return


def nginx_roots(hostname):
    """Read only domain-specific site files. The HTTP check decides whether a root works."""
    for prefix in ('/etc/nginx/sites-enabled', '/etc/nginx/conf.d', '/www/server/panel/vhost/nginx',
                   '/opt/1panel/apps/openresty/openresty/conf/conf.d'):
        for filename in (hostname + '.conf', hostname):
            path = Path(prefix) / filename
            try:
                if not path.is_file() or path.stat().st_size > 256 * 1024:
                    continue
                # Avoid guessing from unrelated sites or resolving Nginx variables.
                text = re.sub(r'#.*', '', path.read_text(errors='replace'))
                names = re.findall(r'\bserver_name\s+([^;{}]+);', text)
                if not names or not all(hostname in nameset.split() for nameset in names):
                    continue
                for value in re.findall(r'\broot\s+(/[^;{}$\s]+)\s*;', text)[:4]:
                    yield Path(value)
            except OSError:
                continue


def candidates(hosted, hostname):
    old = previous_root(hosted)
    if old:
        yield old
    yield from nginx_roots(hostname)
    for root in (f'/www/wwwroot/{hostname}', f'/var/www/{hostname}/public_html', f'/var/www/{hostname}/public',
                 f'/var/www/{hostname}/html', f'/var/www/{hostname}', f'/opt/1panel/www/sites/{hostname}/index',
                 '/var/www/certbot', '/var/lib/letsencrypt', '/var/www/html', '/usr/share/nginx/html',
                 '/usr/share/caddy', '/usr/local/nginx/html', '/www/server/nginx/html', '/www/wwwroot/default'):
        yield Path(root)
    yield from container_roots()


def valid_root(path):
    # Compose interpolates dollar signs even in JSON. Avoid ambiguous or redirected mounts.
    try:
        return (path.is_absolute() and path != Path('/') and '$' not in str(path)
                and not any(ord(c) < 32 or ord(c) == 127 for c in str(path))
                and path.resolve(strict=True) == path and path.is_dir())
    except (OSError, ValueError, RuntimeError):
        return False


def mount(root):
    if not root or not valid_root(root / SUFFIX):
        raise DeployError('网站验证目录不存在或路径已改变。运行 mediadock configure 重新检测。')
    return {'type': 'bind', 'source': str(root / SUFFIX), 'target': MOUNT, 'bind': {'create_host_path': False}}


@contextmanager
def challenge_directory(root):
    """Create only the two public ACME directories. Roll back empty ones on a miss."""
    descriptors, created = [], []
    try:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        descriptors.append(os.open(root, flags))
        for name in SUFFIX.parts:
            parent = descriptors[-1]
            try:
                os.mkdir(name, mode=0o755, dir_fd=parent)
            except FileExistsError:
                new = False
            else:
                new = True
            child = os.open(name, flags, dir_fd=parent)
            descriptors.append(child)
            if new:
                created.append((parent, name, os.fstat(child)))
                os.fchmod(child, 0o755)  # The installer normally uses umask 077.
        yield descriptors[-1]
        created.clear()
    finally:
        for parent, name, identity in reversed(created):
            try:
                if os.path.samestat(identity, os.stat(name, dir_fd=parent, follow_symlinks=False)):
                    os.rmdir(name, dir_fd=parent)
            except OSError:
                pass  # Never remove other files, even on failure.
        for fd in reversed(descriptors):
            os.close(fd)


def served(hostname, name, expected, port=80):
    """Read back the exact random content at loopback. Never follow off-site redirects."""
    path = f'/{SUFFIX}/{name}'
    for secure in (False, True):
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
        try:
            if secure:
                # Respect SNI on sites redirecting HTTP to the same hostname on 443.
                with socket.create_connection(('127.0.0.1', 443), timeout=2) as raw:
                    connection.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=hostname)
            connection.request('GET', path, headers={'Host': hostname, 'Cache-Control': 'no-cache'})
            response = connection.getresponse()
            if response.status == 200:
                return response.read(len(expected) + 1) == expected
            target = urlsplit(response.getheader('Location', ''))
            if (secure or response.status not in (301, 302, 303, 307, 308) or target.scheme != 'https'
                    or target.netloc not in (hostname, hostname + ':443') or target.path != path or target.query or target.fragment):
                return False
        finally:
            connection.close()
    return False


def probe(root, hostname):
    if not valid_root(root):
        return False
    name = secrets.token_urlsafe(32)
    expected = secrets.token_urlsafe(32).encode('ascii')
    try:
        with challenge_directory(root) as directory:
            flags = os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY
            with os.fdopen(os.open(name, flags, 0o600, dir_fd=directory), 'wb') as file:
                try:
                    file.write(expected)
                    file.flush()
                    os.fchmod(file.fileno(), 0o644)
                    if not served(hostname, name, expected):
                        raise DeployError('本机未读到验证文件。')
                finally:
                    current = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if stat.S_ISREG(current.st_mode) and os.path.samestat(os.fstat(file.fileno()), current):
                        os.unlink(name, dir_fd=directory)
        return True
    except (OSError, http.client.HTTPException, ValueError, DeployError):
        return False


def discover(hosted, hostname):
    print('正在检查已有网站能否提供域名验证。只临时写入随机验证文件，不修改网站配置。', flush=True)
    tried = set()
    for root in candidates(hosted, hostname):
        if root not in tried and probe(root, hostname):
            return root
        tried.add(root)
    return None
