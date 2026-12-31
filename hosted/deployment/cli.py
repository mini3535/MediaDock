"""Install, diagnose and maintain one MediaDock deployment."""
from __future__ import annotations

import http.client
import ipaddress
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import time
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from .config import Cancelled, DeployError, ask, check_port, read_settings, wizard
from .snapshots import Snapshot, configuration_lock

HOSTED = Path(__file__).resolve().parents[1]
PROJECT = 'mediadock-hosted'


def run(arguments, *, capture=False, check=True, timeout=None, **kwargs):
    output = kwargs.pop('stdout', subprocess.PIPE if capture else None)
    result = subprocess.run([str(item) for item in arguments], text=True,
                            stdout=output,
                            check=False, timeout=timeout, **kwargs)
    if check and result.returncode:
        raise DeployError(f'命令执行失败，退出码 {result.returncode}。请查看上方具体错误。')
    return result


def environment():
    # The selected .env is authoritative, including when the caller exported old settings.
    values = {key: value for key, value in os.environ.items() if not key.startswith('MEDIADOCK_')}
    values.update(MEDIADOCK_TLS_UID=str(os.getuid()), MEDIADOCK_TLS_GID=str(os.getgid()))
    return values


class Deployment:
    def __init__(self, hosted=HOSTED):
        self.hosted = Path(hosted).resolve()
        self.root = self.hosted.parent
        self.settings = self.hosted / '.env'
        self.values = None

    def load(self):
        self.values = read_settings(self.settings)
        return self.values

    def compose(self, *arguments, **kwargs):
        command = ['docker', 'compose', '--project-name', PROJECT, '--project-directory', self.hosted,
                   '--env-file', self.settings, '--file', self.hosted / 'compose.yaml']
        if (self.hosted / 'compose.dns.yaml').exists():
            command += ['--file', self.hosted / 'compose.dns.yaml']
        if self.values and self.values['MEDIADOCK_MODE'] == 'tls':
            command += ['--profile', 'tls']
        if self.values and self.values['MEDIADOCK_MODE'] == 'auto':
            command += ['--file', self.hosted / 'compose.auto.yaml', '--profile', 'auto']
        return run([*command, *arguments], env=environment(), **kwargs)

    def runtime(self):
        if platform.system() != 'Linux':
            raise DeployError('快速部署请在 Linux 服务器上运行。')
        if not shutil.which('docker'):
            raise DeployError('需要 Docker Engine 28+ 和 Compose 2.24+。安装步骤见 hosted/README.md。')
        engine = run(['docker', 'version', '--format', '{{.Server.Version}}'], capture=True).stdout.strip()
        plugin = run(['docker', 'compose', 'version', '--short'], capture=True).stdout.strip()
        if not re.match(r'^\d+\.', engine) or int(engine.split('.')[0]) < 28:
            raise DeployError('需要 Docker Engine 28+，以确保 PocketBase 回环端口的隔离行为。')
        version = re.match(r'^v?(\d+)\.(\d+)', plugin)
        if not version or tuple(map(int, version.groups())) < (2, 24):
            raise DeployError('需要 Docker Compose 插件 2.24 或更高版本。')

    def existing(self):
        result = run(['docker', 'ps', '-aq', '--filter', f'label=com.docker.compose.project={PROJECT}'], capture=True)
        ids = result.stdout.split()
        if not ids:
            return []
        containers = json.loads(run(['docker', 'inspect', *ids], capture=True).stdout)
        for container in containers:
            directory = container['Config']['Labels'].get('com.docker.compose.project.working_dir')
            if not directory or Path(directory).resolve() != self.hosted:
                command = 'sh ' + shlex.quote(str(Path(directory) / 'manage.sh')) if directory else '重新运行公开安装脚本'
                raise DeployError(f'此主机已有 MediaDock 安装，其管理目录为 {directory}。可在任意目录运行 {command} 继续维护。当前未修改配置和数据卷。')
        return containers

    def available(self, bind, number, service):
        for container in self.existing():
            labels = container['Config']['Labels']
            owner = labels.get('com.docker.compose.service')
            if owner != service and {owner, service} != {'tls', 'autohttps'}:
                continue
            for bindings in (container.get('NetworkSettings', {}).get('Ports') or {}).values():
                if any(item.get('HostPort') == str(number) for item in bindings or []):
                    return
        check_port(bind, number)

    def configure(self):
        self.existing()
        self.values = wizard(self.hosted, self.available)

    def acquire(self, source=False, refresh=False):
        self.compose('config', '--quiet')
        if not source:
            print('\n正在拉取预构建镜像，服务器无需在构建容器中下载 PocketBase 或安装 Python 依赖。', flush=True)
            if self.compose('pull', check=False).returncode == 0:
                return
            print('\n镜像拉取失败，将尝试使用宿主机网络从源码构建，不修改 Docker 全局 DNS。', flush=True)
        configuration = json.loads(self.compose('config', '--format', 'json', capture=True).stdout)
        services = ['pocketbase', 'mediadock'] + (['autohttps'] if self.values['MEDIADOCK_MODE'] == 'auto' else [])
        for service in services:
            arguments = ['docker', 'buildx', 'build', '--allow', 'network.host', '--network', 'host',
                         '--load', '--progress', 'plain', '--target', service,
                         '--tag', configuration['services'][service]['image']]
            if refresh:
                arguments.append('--pull')
            if run([*arguments, self.hosted], check=False, stdout=sys.stderr).returncode:
                raise DeployError('镜像获取失败。请确认已安装 Docker Buildx，运行 mediadock doctor 检查 DNS 和出站网络。配置与账号数据已保留。')

    def launch(self):
        # Recreate HTTPS listeners so changed bind-mounted configuration, secrets
        # and restored files are loaded even when the Compose model is unchanged.
        # Certificate, application and account volumes are retained.
        self.compose('--profile', 'tls', '--profile', 'auto', 'rm', '-sf', 'tls', 'autohttps')
        if self.compose('up', '-d', '--no-build', '--wait', '--wait-timeout', '150', check=False).returncode:
            self.compose('ps', '-a', check=False)
            self.compose('logs', '--tail', '40', check=False)
            raise DeployError('服务启动或健康检查失败。请查看以上日志。端口冲突可运行 mediadock configure 更换端口，网络错误可运行 mediadock doctor。')
        self.wait_for_page()

    def wait_for_page(self):
        deadline = time.monotonic() + 180
        attempts = 90 if self.values['MEDIADOCK_MODE'] == 'auto' else 10
        if self.values['MEDIADOCK_MODE'] == 'auto':
            print('正在等待证书申请和 HTTPS 检查，最长约 3 分钟。DNS 验证还需要 TXT 记录传播。', flush=True)
        for attempt in range(attempts):
            try:
                self.verify_local()
                break
            except ssl.SSLCertVerificationError as error:
                if self.values['MEDIADOCK_MODE'] != 'auto' or (attempt == attempts - 1 or time.monotonic() >= deadline):
                    if self.values['MEDIADOCK_MODE'] == 'auto':
                        self.compose('logs', '--tail', '40', 'autohttps', check=False)
                    raise DeployError('HTTPS 证书检查失败，请确认有效期、完整证书链及证书覆盖的域名或 IP 与浏览器地址一致。') from error
                time.sleep(2)
            except (OSError, http.client.HTTPException) as error:
                if (attempt == attempts - 1 or time.monotonic() >= deadline):
                    if self.values['MEDIADOCK_MODE'] == 'auto':
                        self.compose('logs', '--tail', '40', 'autohttps', check=False)
                    raise DeployError('服务已启动，但网页仍无法连接或证书尚未申请成功。请检查域名 A/AAAA、云安全组、验证端口或 DNS API 权限，再运行 mediadock logs。') from error
                time.sleep(2 if self.values['MEDIADOCK_MODE'] == 'auto' else 1)

    def verify_local(self):
        target = urlsplit(self.values['MEDIADOCK_ORIGIN'])
        if self.values['MEDIADOCK_MODE'] in ('tls', 'auto'):
            context = ssl.create_default_context(cafile=str(self.hosted / 'tls/cert.pem')) if self.values['MEDIADOCK_MODE'] == 'tls' else ssl.create_default_context()
            connection = socket.create_connection(('127.0.0.1', int(self.values['MEDIADOCK_TLS_PORT'])), timeout=8)
            try:
                with context.wrap_socket(connection, server_hostname=target.hostname) as secured:
                    secured.sendall(f'GET / HTTP/1.1\r\nHost: {target.netloc}\r\nConnection: close\r\n\r\n'.encode('ascii'))
                    response = http.client.HTTPResponse(secured)
                    response.begin()
                    if response.status != 200 or b'MediaDock' not in response.read(65536):
                        raise DeployError('HTTPS 页面检查失败，请检查证书、域名和端口配置。')
            finally:
                connection.close()
        else:
            bind = self.values['MEDIADOCK_BIND']
            address = 'http://' + ('127.0.0.1' if bind == '0.0.0.0' else bind) + ':' + self.values['MEDIADOCK_HTTP_PORT']
            request = Request(address, headers={'Host': target.netloc})
            with build_opener(ProxyHandler({})).open(request, timeout=8) as response:
                if response.status != 200 or b'MediaDock' not in response.read(65536):
                    raise DeployError('本机网页检查失败，请检查应用日志。')
        print('\n应用网页本机检查通过。')

    def runtime_dns(self, *, diagnose=False):
        code = "import socket; socket.setdefaulttimeout(4); print(socket.getaddrinfo('github.com', 443, type=socket.SOCK_STREAM)[0][4][0])"
        try:
            result = self.compose('exec', '-T', 'mediadock', 'python', '-c', code, capture=True, check=False, timeout=20, stderr=subprocess.PIPE)
            good = result.returncode == 0
        except subprocess.TimeoutExpired:
            good = False
        print('容器外网 DNS 检查通过。' if good else '容器外网 DNS 检查失败，视频平台域名也可能无法解析。')
        if not good and not diagnose and sys.stdin.isatty():
            print('可为本项目指定 DNS，不会修改 Docker 或服务器的全局设置。')
            current = []
            for path in ('/run/systemd/resolve/resolv.conf', '/etc/resolv.conf'):
                try:
                    for line in Path(path).read_text().splitlines():
                        parts = line.split()
                        if len(parts) >= 2 and parts[0] == 'nameserver':
                            address = ipaddress.ip_address(parts[1])
                            if not address.is_loopback and not address.is_link_local and str(address) not in current:
                                current.append(str(address))
                except (OSError, ValueError):
                    pass
            choice = ask('输入可用 DNS，多个地址用英文逗号分隔，输入 skip 暂不设置', ','.join(current[:2]) or '223.5.5.5,1.1.1.1')
            if choice != 'skip':
                self.set_dns(choice)
                self.launch()
                good = self.runtime_dns(diagnose=True)
        return good

    def set_dns(self, text):
        try:
            addresses = [str(ipaddress.ip_address(value.strip())) for value in text.split(',')]
            if not 1 <= len(addresses) <= 3 or any(
                ipaddress.ip_address(value).is_loopback or ipaddress.ip_address(value).is_unspecified
                or ipaddress.ip_address(value).is_multicast for value in addresses
            ):
                raise ValueError
        except ValueError as error:
            raise DeployError('请输入 1–3 个可从容器访问的 DNS IP 地址，不能使用 127.0.0.1 等回环地址。') from error
        content = 'services:\n' + ''.join(f'  {service}:\n    dns: {json.dumps(addresses)}\n' for service in ('mediadock', 'pocketbase', 'tls', 'autohttps'))
        (self.hosted / 'compose.dns.yaml').write_text(content)
        print('本项目 DNS 已保存。')

    def accounts(self):
        args = ['exec']
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            args.append('-T')
        self.compose(*args, 'pocketbase', 'python', 'accounts.py')

    def initial_admin(self):
        result = self.compose('exec', '-T', 'pocketbase', 'python', 'accounts.py', 'bootstrap', capture=True)
        try:
            account = json.loads(result.stdout)
            if account['status'] == 'existing':
                print('已有管理员账号，保持原邮箱和密码不变。可直接登录 MediaDock 网页。')
                return
            if account['status'] not in ('created', 'pending'):
                raise ValueError
            print('\n初始管理员账号已自动生成，请私下保存以下内容。')
            print('管理员邮箱  ' + account['email'])
            print('初始随机密码  ' + account['password'])
            print('打开 MediaDock 网页，用以上邮箱和密码登录，首次登录需修改邮箱和密码。')
            print('修改前可运行 mediadock users 再次查看初始账号，不会重复创建。')
        except (ValueError, KeyError, TypeError) as error:
            raise DeployError('无法读取初始账号状态，请运行 mediadock users 重试。') from error

    def backup(self):
        directory = self.root / 'backups'
        directory.mkdir(mode=0o700, exist_ok=True)
        archive = directory / (time.strftime('pocketbase-%Y%m%dT%H%M%SZ-', time.gmtime()) + str(os.getpid()) + '.tar.gz')
        running = self.compose('ps', '--status', 'running', '--services', capture=True).stdout.split()
        self.compose('stop')
        partial = archive.with_suffix('.gz.partial')
        try:
            with partial.open('wb') as output:
                # Binary tar output must never pass through text-mode decoding.
                self.compose('run', '--rm', '--no-deps', '-T', '--entrypoint', 'tar', 'pocketbase',
                             '-czf', '-', '-C', '/data', '.', stdout=output)
            partial.replace(archive)
            print(f'账号备份已保存到 {archive}')
        finally:
            partial.unlink(missing_ok=True)
            if running:
                self.compose('start', *running)
        return archive

    @configuration_lock
    def update(self):
        if run(['git', '-C', self.root, 'status', '--porcelain', '--untracked-files=no'], capture=True).stdout.strip():
            raise DeployError('仓库有本地代码修改，请先保存修改后更新。')
        run(['git', '-C', self.root, 'fetch', 'origin', 'main'])
        run(['git', '-C', self.root, 'merge', '--ff-only', 'origin/main'])
        self.acquire(refresh=True)
        if self.compose('ps', '-a', '-q', 'pocketbase', capture=True).stdout.strip():
            self.backup()
        self.launch()
        print('更新完成，配置和账号数据已保留。浏览器需重新登录。')
        self.info()

    def shortcut(self):
        directory = Path('/usr/local/bin') if os.geteuid() == 0 else Path.home() / '.local/bin'
        destination = directory / 'mediadock'
        script = self.hosted / 'manage.sh'
        if destination.is_symlink() and destination.resolve() == script:
            return
        if destination.exists() or destination.is_symlink() or shutil.which('mediadock'):
            print(f'快捷命令已被占用，可使用 sh {shlex.quote(str(script))} 管理。')
            return
        try:
            directory.mkdir(parents=True, exist_ok=True)
            destination.symlink_to(script)
            print(f'管理命令已安装到 {destination}')
            if str(directory) not in os.get_exec_path():
                print(f'该目录未加入 PATH，请使用 {destination}。')
        except OSError:
            print(f'快捷命令安装失败，可使用 sh {shlex.quote(str(script))} 管理。')

    def firewall(self):
        mode = self.values['MEDIADOCK_MODE']
        if mode in ('local', 'proxy') or (mode == 'http' and self.values['MEDIADOCK_BIND'].startswith('127.')):
            return
        numbers = [self.values['MEDIADOCK_TLS_PORT' if mode in ('tls', 'auto') else 'MEDIADOCK_HTTP_PORT']]
        if mode == 'auto' and self.values['MEDIADOCK_ACME_METHOD'] == 'http':
            numbers.append('80')
        for number in numbers:
            self.firewall_port(number)

    def firewall_port(self, number):
        print(f'\n公网需要放行 TCP {number}。请同时检查云服务器控制台的安全组/防火墙入站规则。')
        print('PocketBase 管理端口仅供本机使用，无需对公网放行。')
        if not sys.stdin.isatty():
            return
        command = None
        if shutil.which('ufw') and 'Status: active' in run(['ufw', 'status'], capture=True, check=False).stdout:
            command = ['ufw', 'allow', f'{number}/tcp']
        elif shutil.which('firewall-cmd') and run(['firewall-cmd', '--state'], capture=True, check=False).returncode == 0:
            command = ['firewall-cmd', '--permanent', f'--add-port={number}/tcp']
        if command:
            answer = ask(f'检测到本机防火墙，是否放行 TCP {number}？输入 y 或 n', 'y')
            if answer.lower() == 'y':
                run(command)
                if command[0] == 'firewall-cmd':
                    run(['firewall-cmd', '--reload'])

    def info(self):
        v = self.values
        print(f'\n浏览器访问地址  {v["MEDIADOCK_ORIGIN"]}')
        print('当前访问方式  ' + {'auto': '自动 HTTPS', 'proxy': '已有 HTTPS 反向代理', 'tls': '自备证书 HTTPS',
                                'http': 'HTTP 直接访问', 'local': '本机访问'}[v['MEDIADOCK_MODE']])
        if v['MEDIADOCK_MODE'] == 'http':
            print('访问方式为 HTTP 明文。发送密码前请确认网络可信，正式使用建议切换 HTTPS。')
            print(f'应用监听地址  {v["MEDIADOCK_BIND"]}:{v["MEDIADOCK_HTTP_PORT"]}')
            if v['MEDIADOCK_BIND'].startswith('127.'):
                print('当前仅本机可连接。远程访问需要 SSH 转发，或运行 mediadock configure 改用 HTTPS。')
        elif v['MEDIADOCK_MODE'] == 'proxy':
            print(f'已有 HTTPS 反代应指向本机后端 http://127.0.0.1:{v["MEDIADOCK_HTTP_PORT"]}')
            print('请保留 Host 和 Origin 请求头。运行 mediadock proxy-check 检查当前对外地址。')
            print('如原有 443 已服务其他域名，可在同一反代增加站点。如使用其他 HTTPS 端口，站点地址也需要带端口。')
        elif v['MEDIADOCK_MODE'] == 'auto':
            print('已启用自动 HTTPS，Caddy 持续管理和续期证书。')
            method = v['MEDIADOCK_ACME_METHOD']
            print('验证方式  ' + {'http': 'HTTP 验证，公网 80', 'tls': 'TLS 验证，公网 443',
                                 'dns': 'DNS 验证，服务商 ' + v['MEDIADOCK_ACME_PROVIDER']}[method])
            print('证书保存在独立 certificates 数据卷，更新和重启会保留。请保持验证条件长期可用。')
        elif v['MEDIADOCK_MODE'] == 'tls':
            print('独立 HTTPS 服务已启用。原证书续期后可运行 mediadock cert-sync 检查并重载，无需重启应用。')
        else:
            print('当前保留旧版 SSH 本机模式。需要公网 IP+端口直连时，运行 mediadock configure 后选择 4，并明确确认 HTTP 风险。')
        print('\n首次开户或成员管理  mediadock users\n运行诊断  mediadock doctor\n更换地址或端口  mediadock configure\n完整更新  mediadock update\n账号备份  mediadock backup')
        print('管理员用邮箱登录网页，首次登录修改邮箱和密码。成员用管理员创建的用户名登录。')
        print(f'PocketBase 高级后台仅限本机  http://127.0.0.1:{v["MEDIADOCK_ADMIN_PORT"]}/_/')
        if v['MEDIADOCK_MODE'] == 'proxy':
            print(f'反代配置示例目录  {self.hosted / "proxy"}，运行 mediadock proxy 查看说明。')
            print('反代配置后运行 mediadock proxy-check 验证。')
        print('访问方式管理  mediadock access\n恢复上一次配置  mediadock restore\n证书状态  mediadock cert-status')
        print(f'项目安装目录  {self.root}')
        print(f'完整管理命令  sh {shlex.quote(str(self.hosted / "manage.sh"))}')
        print('外部连通性仍需从自己的浏览器确认，尤其是云安全组、域名解析和已有反代。')

    def doctor(self):
        print('\n网络与部署诊断，不会更改服务器或 Docker 全局配置。')
        for name in ('ghcr.io', 'github.com', 'release-assets.githubusercontent.com', 'pypi.org'):
            try:
                address = socket.getaddrinfo(name, 443, type=socket.SOCK_STREAM)[0][4][0]
                print(f'宿主机 DNS 正常  {name} -> {address}')
            except OSError as error:
                print(f'宿主机 DNS 失败  {name} ({error})')
        self.compose('ps', '-a', check=False)
        self.runtime_dns(diagnose=True)
        print('容器 DNS 失败时运行 mediadock dns，输入服务器网络实际可用的 DNS。')
        print('镜像拉取使用 Docker 守护进程网络。ghcr.io 拉取失败会尝试宿主机网络构建。')
        self.info()

    def start(self, source=False):
        self.acquire(source=source)
        self.validate_configuration()
        if self.values['MEDIADOCK_MODE'] == 'auto':
            self.firewall()
        self.launch()
        self.runtime_dns()


    def validate_configuration(self):
        mode = self.values['MEDIADOCK_MODE']
        if mode in ('tls', 'auto'):
            service = 'tls' if mode == 'tls' else 'autohttps'
            configuration = '/etc/caddy/Caddyfile' if mode == 'tls' else '/etc/mediadock/Caddyfile'
            executable = ['caddy'] if mode == 'tls' else []
            self.compose('run', '--rm', '--no-deps', '-T', service, *executable, 'validate', '--config', configuration, '--adapter', 'caddyfile')

    @configuration_lock
    def apply_configuration(self, *, restore=False, install=False):
        previous = self.hosted / 'state/configuration/previous'
        if restore and not (previous / '.env').is_file():
            raise DeployError('未找到可恢复的上一次配置。')
        if restore:
            self.existing()
        snapshot = Snapshot(self.hosted)
        had_settings = self.settings.is_file()
        applied = False
        try:
            if restore:
                Snapshot.restore(self.hosted, previous)
            else:
                self.configure()
            self.load()
            if self.values['MEDIADOCK_MODE'] == 'proxy':
                from .proxy import generate
                generate(self.hosted, self.values)
            self.acquire(source=os.getenv('MEDIADOCK_BUILD_FROM_SOURCE') == '1')
            self.validate_configuration()
            self.firewall()
            applied = True
            self.launch()
        except Cancelled:
            # All cancel prompts precede file writes. Leave live mounts intact.
            snapshot.discard()
            raise
        except (Exception, KeyboardInterrupt) as original:
            if had_settings:
                if applied:
                    # Remove only this project's HTTPS listeners before restoring ports.
                    self.compose('--profile', 'tls', '--profile', 'auto', 'rm', '-sf', 'tls', 'autohttps', check=False)
                Snapshot.restore(self.hosted, snapshot.directory)
                self.load()
                if applied:
                    try:
                        self.launch()
                    except (DeployError, OSError) as rollback_error:
                        raise DeployError(f'新配置失败，原配置文件已恢复，但服务恢复失败。配置备份保留在 {snapshot.directory}。请检查 Docker 和端口。') from rollback_error
                snapshot.discard()
                print('已恢复原部署配置，账号和数据卷保持不变。')
            else:
                # Keep a complete first-install configuration for an immediate retry.
                if not self.settings.is_file():
                    Snapshot.restore(self.hosted, snapshot.directory)
                snapshot.discard()
                print('首次安装尚未完成。已保存的配置和账号卷会保留，可重新运行安装入口继续。')
            raise original
        if had_settings:
            snapshot.commit()
        else:
            snapshot.discard()
        self.runtime_dns()
        if self.values['MEDIADOCK_MODE'] == 'proxy':
            try:
                self.proxy_check()
            except (OSError, DeployError, http.client.HTTPException) as error:
                print(f'本机应用已就绪，外部反代仍需配置或检查。{error}')
        if install:
            self.initial_admin()
        self.info()
        print('本机部署配置已验证并应用。')

    def proxy(self):
        if self.values['MEDIADOCK_MODE'] != 'proxy':
            raise DeployError('当前未选择已有反向代理模式，可运行 mediadock configure 切换。')
        from .proxy import generate
        directory = generate(self.hosted, self.values)
        print((directory / 'README.txt').read_text())
        print(f'配置示例保存于 {directory}')

    def proxy_check(self):
        target = urlsplit(self.values['MEDIADOCK_ORIGIN'])
        if target.scheme != 'https':
            self.verify_local()
            print('当前为 HTTP。请从目标设备的浏览器打开 ' + target.geturl() + ' 确认访问范围。')
            return
        connection = http.client.HTTPSConnection(target.hostname, target.port or 443, timeout=10)
        try:
            connection.request('GET', '/', headers={'Host': target.netloc})
            response = connection.getresponse()
            if response.status != 200 or b'MediaDock' not in response.read(65536):
                raise DeployError('HTTPS 地址未返回 MediaDock，请检查该域名的站点、转发目标和 Host 请求头。')
            connection.request('GET', '/api/me', headers={'Host': target.netloc})
            response = connection.getresponse()
            if response.status != 401:
                raise DeployError('页面可以打开，但登录接口响应异常，请检查 /api/ 的代理规则。')
            print('服务器访问该 HTTPS 地址及登录接口检查通过。请再从自己的浏览器验证公网连接。')
        finally:
            connection.close()

    def certificate_status(self):
        from .certificates import inspect_certificate
        mode = self.values['MEDIADOCK_MODE']
        if mode == 'tls':
            result = inspect_certificate(self.hosted / 'tls/cert.pem', urlsplit(self.values['MEDIADOCK_ORIGIN']).hostname,
                                         self.hosted / 'tls/key.pem')
            print(f'证书有效期至 {result["expires"]}，剩余 {result["days"]} 天。')
            if result['days'] < 30:
                print('到期提醒，请安排续期并运行 mediadock cert-sync。')
        elif mode == 'auto':
            print('证书由 Caddy 自动申请并续期，证书和 ACME 账号存储在 certificates 数据卷。')
            target = urlsplit(self.values['MEDIADOCK_ORIGIN'])
            with socket.create_connection(('127.0.0.1', int(self.values['MEDIADOCK_TLS_PORT'])), timeout=8) as connection:
                with ssl.create_default_context().wrap_socket(connection, server_hostname=target.hostname) as secured:
                    certificate = secured.getpeercert()
                    days = max(0, int((ssl.cert_time_to_seconds(certificate['notAfter']) - time.time()) // 86400))
                    print(f'当前证书有效期至 {certificate["notAfter"]}，剩余 {days} 天。')
                    if days < 30:
                        print('证书有效期不足 30 天，请检查 mediadock logs 中是否有续期错误。')
        elif mode == 'proxy':
            print('证书由已有反向代理负责，请在对应面板检查续期。可运行 mediadock proxy-check 检查当前 HTTPS 连接。')
        else:
            print('当前使用 HTTP，未启用传输加密。')

    @configuration_lock
    def sync_certificate(self):
        if self.values['MEDIADOCK_MODE'] != 'tls':
            print('当前未使用自备证书模式，无需同步。自动 HTTPS 模式由 Caddy 自行续期。')
            return
        from .certificates import inspect_certificate
        directory = self.hosted / 'tls'
        try:
            sources = json.loads((directory / 'sources.json').read_text())
            certificate, key = Path(sources['certificate']), Path(sources['key'])
        except (OSError, ValueError, KeyError) as error:
            raise DeployError('旧安装未记录证书源路径，请运行 mediadock configure 重新导入一次。') from error
        inspect_certificate(certificate, urlsplit(self.values['MEDIADOCK_ORIGIN']).hostname, key)
        changed = any(source.read_bytes() != (directory / name).read_bytes() for source, name in ((certificate, 'cert.pem'), (key, 'key.pem')))
        if not changed:
            print('证书未变化，无需重载。')
            self.certificate_status()
            return
        running = self.compose('ps', '--status', 'running', '--services', capture=True).stdout.split()
        if 'tls' not in running:
            print('HTTPS 服务已停止，保留当前运行状态。启动后请再次同步。')
            return
        snapshot = Snapshot(self.hosted)
        reloaded = False
        try:
            for source, name in ((certificate, 'cert.pem'), (key, 'key.pem')):
                if source.resolve() != (directory / name).resolve():
                    shutil.copyfile(source, directory / name)
                (directory / name).chmod(0o600)
            self.validate_configuration()
            reloaded = True
            self.reload_tls()
        except (Exception, KeyboardInterrupt):
            Snapshot.restore(self.hosted, snapshot.directory)
            if reloaded:
                try:
                    self.reload_tls()
                except (DeployError, OSError) as error:
                    raise DeployError(f'证书文件已恢复，但 HTTPS 服务恢复失败。备份保留在 {snapshot.directory}。') from error
            snapshot.discard()
            raise
        snapshot.commit()
        print('续期证书已重新加载，应用和账号数据保持不变。')
        self.certificate_status()

    def reload_tls(self):
        self.compose('up', '-d', '--no-deps', '--no-build', '--force-recreate', 'tls')
        self.wait_for_page()

    def watch_certificate(self):
        from .timers import MARKER, units
        if self.values['MEDIADOCK_MODE'] != 'tls':
            raise DeployError('定时同步用于自备证书模式。自动 HTTPS 已自带持续续期。')
        if os.geteuid() != 0 or not shutil.which('systemctl'):
            raise DeployError('安装定时同步需要 root 和 systemd。也可以把 mediadock cert-sync 放入你现有 ACME 客户端的续期部署钩子。')
        run(['systemctl', 'show', '--property=Version', '--value'], capture=True)
        directory = Path('/etc/systemd/system')
        configuration = units(self.hosted)
        for name in configuration:
            target = directory / name
            if target.exists() and not target.read_text().startswith(MARKER):
                raise DeployError(f'{target} 已存在且不属于本项目，未覆盖。可使用现有续期钩子执行 mediadock cert-sync。')
        self.sync_certificate()
        for name, content in configuration.items():
            (directory / name).write_text(content)
            (directory / name).chmod(0o644)
        run(['systemctl', 'daemon-reload'])
        run(['systemctl', 'enable', '--now', 'mediadock-cert-sync.timer'])
        print('已启用每小时证书同步。外部续期工具更新原 PEM 文件后，会检查域名、有效期和私钥，再重载 HTTPS 服务。')
        print('查看任务  systemctl list-timers mediadock-cert-sync.timer')
        print('取消任务  systemctl disable --now mediadock-cert-sync.timer')

    def access(self):
        while True:
            self.info()
            self.compose('ps', '-a')
            try:
                self.certificate_status()
            except (DeployError, OSError, ssl.SSLError) as error:
                print(f'证书检查提示  {error}')
            print('\n1 修改访问方式、域名或端口\n2 查看反代配置\n3 检测当前访问地址\n4 同步续期证书\n5 恢复上一次配置\n6 开启自备证书定时同步，需要 root 和 systemd\n0 返回')
            choice = ask('选择', '0')
            if choice == '0':
                return
            try:
                if choice == '1':
                    self.apply_configuration()
                elif choice == '2':
                    self.proxy()
                elif choice == '3':
                    self.proxy_check()
                elif choice == '4':
                    self.sync_certificate()
                elif choice == '5':
                    self.apply_configuration(restore=True)
                elif choice == '6':
                    self.watch_certificate()
                else:
                    print('请选择菜单中的数字。')
            except (Cancelled, DeployError, OSError, http.client.HTTPException) as error:
                print(str(error))
                self.load()


def main():
    os.umask(0o077)
    action = sys.argv[1] if len(sys.argv) == 2 else 'menu' if len(sys.argv) == 1 else ''
    actions = ('install', 'menu', 'info', 'status', 'logs', 'start', 'restart', 'stop', 'update', 'backup',
               'configure', 'users', 'setup', 'doctor', 'dns', 'build', 'access', 'restore', 'proxy', 'proxy-check', 'cert-status', 'cert-sync', 'cert-watch')
    if action in ('help', '--help', '-h'):
        print('用法  mediadock [' + '|'.join(actions) + ']')
        return
    if action not in actions:
        raise SystemExit('未知命令，请运行 mediadock --help。')
    deployment = Deployment()
    try:
        deployment.runtime()
        if action == 'install':
            # Keep the management entry point available even if later setup fails.
            deployment.existing()
            deployment.shortcut()
        legacy = deployment.settings.exists() and 'MEDIADOCK_MODE=' not in deployment.settings.read_text()
        if action in ('configure', 'restore') or (action == 'install' and (not deployment.settings.exists() or legacy)):
            deployment.apply_configuration(restore=action == 'restore', install=action == 'install')
            return
        deployment.load()
        deployment.existing()
        while action == 'menu':
            deployment.info()
            print('\n1 查看状态  2 查看日志  3 启动  4 重启  5 更新\n6 账号管理  7 访问方式管理  8 备份  9 网络诊断  0 退出')
            choice = ask('选择', '0')
            if choice == '0':
                return
            if choice == '7':
                deployment.access()
                continue
            action = {'1': 'status', '2': 'logs', '3': 'start', '4': 'restart', '5': 'update', '6': 'users',
                      '8': 'backup', '9': 'doctor'}.get(choice)
            if not action:
                print('请选择菜单中的数字。')
                action = 'menu'
        if action in ('install', 'start', 'build'):
            deployment.start(source=action == 'build' or os.getenv('MEDIADOCK_BUILD_FROM_SOURCE') == '1')
            if action == 'install':
                deployment.initial_admin()
            if deployment.values['MEDIADOCK_MODE'] != 'auto':
                deployment.firewall()
            deployment.info()
        elif action == 'access':
            deployment.access()
        elif action == 'proxy':
            deployment.proxy()
        elif action == 'proxy-check':
            deployment.proxy_check()
        elif action == 'cert-status':
            deployment.certificate_status()
        elif action == 'cert-sync':
            deployment.sync_certificate()
        elif action == 'cert-watch':
            deployment.watch_certificate()
        elif action == 'restart':
            deployment.compose('restart')
            deployment.launch()
            deployment.info()
        elif action == 'stop':
            deployment.compose('stop')
        elif action == 'status':
            deployment.compose('ps', '-a')
        elif action == 'logs':
            deployment.compose('logs', '--tail', '100', '--follow')
        elif action == 'update':
            deployment.update()
        elif action == 'backup':
            deployment.backup()
        elif action in ('users', 'setup'):
            deployment.accounts()
        elif action == 'doctor':
            deployment.doctor()
        elif action == 'dns':
            deployment.set_dns(ask('输入可用 DNS 地址，多个地址用英文逗号分隔'))
            deployment.launch()
            deployment.runtime_dns(diagnose=True)
        else:
            deployment.info()
    except Cancelled as error:
        print(str(error))
    except KeyboardInterrupt:
        raise SystemExit('\n操作已取消，现有配置和账号卷会保留。')
    except (DeployError, OSError, ValueError, http.client.HTTPException) as error:
        print(f'\n{error}', file=sys.stderr)
        raise SystemExit(1)
