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

from .config import DeployError, ask, check_port, read_settings, wizard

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
            if labels.get('com.docker.compose.service') != service:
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
        for service in ('pocketbase', 'mediadock'):
            arguments = ['docker', 'buildx', 'build', '--allow', 'network.host', '--network', 'host',
                         '--load', '--progress', 'plain', '--target', service,
                         '--tag', configuration['services'][service]['image']]
            if refresh:
                arguments.append('--pull')
            if run([*arguments, self.hosted], check=False, stdout=sys.stderr).returncode:
                raise DeployError('镜像获取失败。请确认已安装 Docker Buildx，运行 mediadock doctor 检查 DNS 和出站网络。配置与账号数据已保留。')

    def launch(self):
        if self.values['MEDIADOCK_MODE'] != 'tls':
            # Explicitly remove an old TLS listener after changing modes. Volumes are retained.
            self.compose('--profile', 'tls', 'rm', '-sf', 'tls')
        if self.compose('up', '-d', '--no-build', '--wait', '--wait-timeout', '150', check=False).returncode:
            self.compose('ps', '-a', check=False)
            self.compose('logs', '--tail', '40', check=False)
            raise DeployError('服务启动或健康检查失败。请查看以上日志。端口冲突可运行 mediadock configure 更换端口，网络错误可运行 mediadock doctor。')
        for attempt in range(10):
            try:
                self.verify_local()
                break
            except ssl.SSLCertVerificationError as error:
                raise DeployError('HTTPS 证书检查失败，请确认有效期、完整证书链及证书覆盖的域名或 IP 与浏览器地址一致。') from error
            except (OSError, http.client.HTTPException) as error:
                if attempt == 9:
                    raise DeployError('服务已启动，但网页仍无法连接。请运行 mediadock logs 检查应用和 TLS 服务。') from error
                time.sleep(1)

    def verify_local(self):
        target = urlsplit(self.values['MEDIADOCK_ORIGIN'])
        if self.values['MEDIADOCK_MODE'] == 'tls':
            context = ssl.create_default_context(cafile=str(self.hosted / 'tls/cert.pem'))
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
            address = 'http://127.0.0.1:' + self.values['MEDIADOCK_HTTP_PORT']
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
        content = 'services:\n' + ''.join(f'  {service}:\n    dns: {json.dumps(addresses)}\n' for service in ('mediadock', 'pocketbase', 'tls'))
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
        if mode in ('local', 'proxy'):
            return
        number = self.values['MEDIADOCK_TLS_PORT' if mode == 'tls' else 'MEDIADOCK_HTTP_PORT']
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
        if v['MEDIADOCK_MODE'] == 'http':
            print('访问方式为 HTTP 明文。发送密码前请确认网络可信，正式使用建议切换 HTTPS。')
        elif v['MEDIADOCK_MODE'] == 'proxy':
            print(f'需要在已有反代中配置 HTTPS 站点，后端地址为 http://127.0.0.1:{v["MEDIADOCK_HTTP_PORT"]}')
            print('请保留 Host 和 Origin 请求头。反代配置好后浏览器才能访问以上地址。')
            print('如原有 443 已服务其他域名，可在同一反代增加站点。如使用其他 HTTPS 端口，站点地址也需要带端口。')
        elif v['MEDIADOCK_MODE'] == 'tls':
            print('独立 HTTPS 服务已启用，证书已复制到 hosted/tls。证书续期后运行 mediadock configure 重新导入。')
        else:
            print('当前保留旧版 SSH 本机模式。需要公网 IP+端口直连时，运行 mediadock configure 后选择 1。')
        print('\n首次开户或成员管理  mediadock users\n运行诊断  mediadock doctor\n更换地址或端口  mediadock configure\n完整更新  mediadock update\n账号备份  mediadock backup')
        print('管理员用邮箱登录网页，首次登录修改邮箱和密码。成员用管理员创建的用户名登录。')
        print(f'PocketBase 高级后台仅限本机  http://127.0.0.1:{v["MEDIADOCK_ADMIN_PORT"]}/_/')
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
        self.launch()
        self.runtime_dns()


def main():
    os.umask(0o077)
    action = sys.argv[1] if len(sys.argv) == 2 else 'menu' if len(sys.argv) == 1 else ''
    actions = ('install', 'menu', 'info', 'status', 'logs', 'start', 'restart', 'stop', 'update', 'backup',
               'configure', 'users', 'setup', 'doctor', 'dns', 'build')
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
        if action == 'configure' or (action == 'install' and (not deployment.settings.exists() or legacy)):
            deployment.configure()
        deployment.load()
        deployment.existing()
        if action == 'menu':
            deployment.info()
            print('\n1 查看状态  2 查看日志  3 启动  4 重启  5 更新\n6 账号管理  7 更换部署方式或端口  8 备份  9 网络诊断  0 退出')
            choice = ask('选择', '0')
            action = {'1': 'status', '2': 'logs', '3': 'start', '4': 'restart', '5': 'update', '6': 'users',
                      '7': 'configure', '8': 'backup', '9': 'doctor', '0': 'info'}.get(choice)
            if not action:
                raise DeployError('请选择菜单中的数字。')
            if action == 'configure':
                deployment.configure()
        if action in ('install', 'start', 'build', 'configure'):
            deployment.start(source=action == 'build' or os.getenv('MEDIADOCK_BUILD_FROM_SOURCE') == '1')
            if action == 'install':
                deployment.initial_admin()
            deployment.firewall()
            deployment.info()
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
    except KeyboardInterrupt:
        raise SystemExit('\n操作已取消，现有配置和账号卷会保留。')
    except (DeployError, OSError, ValueError, ssl.SSLError) as error:
        print(f'\n{error}', file=sys.stderr)
        raise SystemExit(1)
