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

from .config import Cancelled, DeployError, LoopbackMismatch, ask, check_port, read_settings, wizard
from .snapshots import Snapshot, configuration_lock
from .database import verify
from . import health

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
        self.checked = False
        self.proxy_verified = False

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

    def configure(self, edit=None, *, automatic=None):
        self.existing()
        self.values = wizard(self.hosted, self.available, edit, automatic=automatic)

    def acquire(self, source=False, refresh=False):
        health.public_directory(self)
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
            method = self.values.get('MEDIADOCK_ACME_METHOD')
            extra = '正在等待 DNS 验证记录生效。' if method == 'dns' else '无需 DNS 密钥。'
            print('正在自动申请证书并检查 HTTPS，最长约 3 分钟。' + extra, flush=True)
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
                    advice = {'http': '检查公网 TCP 80 是否能直达本机。',
                              'both': '检查公网 TCP 80 或 443 是否能直达本机。',
                              'tls': '检查公网 TCP 443 是否直达本机，避免 CDN 代答。',
                              'webroot': '检查原网站的公网 80 端口能否访问 /.well-known/acme-challenge/ 下的文件。',
                              'dns': '检查 DNS 授权和 TXT 记录是否生效。'}
                    step = advice.get(self.values.get('MEDIADOCK_ACME_METHOD'), '请检查网页端口和证书。')
                    raise DeployError('网页或证书暂未就绪。请核对域名解析和云安全组。' + step +
                                      '运行 mediadock logs 查看详情，或用 mediadock configure 改用其他方式。') from error
                time.sleep(2 if self.values['MEDIADOCK_MODE'] == 'auto' else 1)

    def verify_local(self):
        target = urlsplit(self.values['MEDIADOCK_ORIGIN'])
        if self.values['MEDIADOCK_MODE'] in ('tls', 'auto'):
            context = ssl.create_default_context(cafile=str(self.hosted / 'tls/cert.pem')) if self.values['MEDIADOCK_MODE'] == 'tls' else ssl.create_default_context()
            connection = socket.create_connection(('127.0.0.1', int(self.values['MEDIADOCK_TLS_PORT'])), timeout=8)
            try:
                with context.wrap_socket(connection, server_hostname=target.hostname) as secured:
                    if self.values['MEDIADOCK_MODE'] == 'tls':
                        pem = (self.hosted / 'tls/cert.pem').read_text()
                        leaf = pem[:pem.index('-----END CERTIFICATE-----') + len('-----END CERTIFICATE-----')]
                        if secured.getpeercert(binary_form=True) != ssl.PEM_cert_to_DER_cert(leaf.strip()):
                            raise DeployError('服务仍在使用旧证书，未应用本次换证。')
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
        self.checked = True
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

    @configuration_lock
    def accounts(self, *, reset=False):
        args = ['exec']
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            args.append('-T')
        if reset:
            self.compose(*args, 'pocketbase', 'python', 'accounts.py', 'reset-admin')
            return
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

    @configuration_lock
    def manual_backup(self):
        return self.backup()

    def backup(self, *, restart=True):
        print('即将短暂停服备份账号，登录会失效，临时任务会清理。请先保存下载文件。', flush=True)
        directory = self.root / 'backups'
        directory.mkdir(mode=0o700, exist_ok=True)
        archive = directory / (time.strftime('pocketbase-%Y%m%dT%H%M%SZ-', time.gmtime()) + str(time.time_ns()) + '.tar.gz')
        running = self.compose('ps', '--status', 'running', '--services', capture=True).stdout.split()
        complete = False
        partial = archive.with_suffix('.gz.partial')
        try:
            self.compose('stop')
            with partial.open('xb') as output:
                # Binary tar output must never pass through text-mode decoding.
                self.compose('run', '--rm', '--no-deps', '-T', '--entrypoint', 'tar', 'pocketbase',
                             '-czf', '-', '-C', '/data', '.', stdout=output)
            partial.chmod(0o600)
            count = verify(partial)
            partial.replace(archive)
            complete = True
            print(f'账号备份已保存到 {archive}，已在副本中校验数据库，共 {count} 位成员。')
        finally:
            partial.unlink(missing_ok=True)
            if running and (restart or not complete):
                self.compose('start', *running)
        self.summary()
        return archive

    def backup_before_upgrade(self):
        if self.compose('ps', '-a', '-q', 'pocketbase', capture=True).stdout.strip():
            print('检测到已有账号服务，先备份并校验账号，再应用更新。')
            self.backup()
        else:
            volumes = run(['docker', 'volume', 'ls', '-q', '--filter', f'name={PROJECT}_pocketbase'], capture=True)
            if f'{PROJECT}_pocketbase' in volumes.stdout.split():
                # Compose may have created empty volumes while validating a new HTTPS listener.
                result = self.compose('run', '--rm', '--no-deps', '-T', '--entrypoint', 'python', 'pocketbase',
                                      '-c', "from pathlib import Path; print('existing' if any(Path('/data').iterdir()) else 'empty')",
                                      capture=True)
                if result.stdout.strip() == 'empty':
                    print('检测到空账号卷，继续首次安装。')
                    return
                print('检测到已有账号数据卷，先检查备份。')
                self.backup()
            else:
                print('尚无账号数据，继续首次安装。')

    @configuration_lock
    def restore_accounts(self):
        from .health import archives
        files = archives(self)
        if not files:
            raise DeployError('没有找到本机账号备份。先用 mediadock backup 保存账号。')
        print('恢复会覆盖整个账号库，包括管理员、密码和使用记录。网址、证书和其他网站不变。')
        for i, file in enumerate(files, 1):
            print(f'{i}  {file.name}  {file.stat().st_size:,} 字节')
        def index(value):
            if not value.isdecimal() or int(value) > len(files):
                raise DeployError('请输入列表中的备份编号。')
            return int(value)
        choice = ask('输入要检查的备份编号，0 退出', '0', index)
        if not choice:
            return
        archive = files[choice - 1]
        count = verify(archive)
        print(f'{archive.name} 已在副本中校验，共 {count} 位成员。之后的账号变动会被覆盖。')
        if ask('将先备份当前账号。确认停服并恢复请输入 RESTORE，回车取消', '取消') != 'RESTORE':
            return
        safety = self.backup(restart=False)

        def replace(source):
            with source.open('rb') as stream:
                self.compose('run', '--rm', '--no-deps', '-T', '--entrypoint', 'python', 'pocketbase', 'database.py', stdin=stream)
            self.launch()
        try:
            replace(archive)
        except (Exception, KeyboardInterrupt) as original:
            print(f'恢复失败，正尝试还原开始前的账号。安全备份保存在 {safety}')
            self.compose('stop')
            replace(safety)
            raise DeployError('恢复未完成，已还原操作前的账号。') from original
        print(f'账号已恢复，请重新登录。操作前的备份保存在 {safety}')

    @configuration_lock
    def update(self):
        if run(['git', '-C', self.root, 'status', '--porcelain', '--untracked-files=no'], capture=True).stdout.strip():
            raise DeployError('仓库有本地代码修改，请先保存修改后更新。')
        before = run(['git', '-C', self.root, 'rev-parse', 'HEAD'], capture=True).stdout
        run(['git', '-C', self.root, 'fetch', 'origin', 'main'])
        run(['git', '-C', self.root, 'merge', '--ff-only', 'origin/main'])
        if before != run(['git', '-C', self.root, 'rev-parse', 'HEAD'], capture=True).stdout:
            # Run the new version's validation, migration and backup logic exactly once.
            print('已获取新版，继续使用新版安装器检查配置并备份账号。', flush=True)
            os.execv(sys.executable, [sys.executable, str(self.hosted / 'manage.py'), 'install'])
        self.start(upgrade=True, refresh=True)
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
        if mode == 'http' and self.values['MEDIADOCK_BIND'] != '0.0.0.0':
            print('仅允许可信内网设备访问，请勿在云平台向公网放行。')
            return
        numbers = [self.values['MEDIADOCK_TLS_PORT' if mode in ('tls', 'auto') else 'MEDIADOCK_HTTP_PORT']]
        if mode == 'auto' and self.values['MEDIADOCK_ACME_METHOD'] in ('http', 'both'):
            numbers.append('80')
        if mode == 'auto' and self.values['MEDIADOCK_ACME_METHOD'] == 'webroot':
            print('请保持原网站的公网 TCP 80 可访问，供自动申请和续期验证使用。本项目不接管此端口。')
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

    def summary(self, *, refresh=False):
        try:
            if refresh:
                health.check(self)
            else:
                health.publish(self)
        except OSError:
            print('无法写入管理页状态，请检查 hosted/state 目录权限。服务和账号不受影响。')

    def info(self):
        v = self.values
        mode, bind = v['MEDIADOCK_MODE'], v['MEDIADOCK_BIND']
        target = urlsplit(v['MEDIADOCK_ORIGIN'])
        number = target.port or (443 if target.scheme == 'https' else 80)
        local = mode == 'local' or (mode == 'http' and bind.startswith('127.'))
        lan = mode == 'http' and not local and bind != '0.0.0.0'
        if self.checked:
            self.summary(refresh=True)
        else:
            self.summary()
        print('\n── MediaDock 访问说明 ──')
        print('浏览器访问地址  ' + target.geturl())
        print('服务器网页检查  ' + ('通过' if self.checked else '本次未检测，可运行 mediadock proxy-check'))
        if local:
            print('仅限本机，不能发给朋友。远程试用请在自己电脑执行以下命令并保持连接。')
            print(f'ssh -N -L 127.0.0.1:{number}:127.0.0.1:{number} 用户名@服务器IP')
        elif lan:
            print('仅绑定内网 IP。请在同一可信网络打开上面的地址。HTTP 为明文，请勿转发到公网。')
        else:
            if mode == 'proxy':
                print('已有网站转发检查  ' + ('通过' if self.proxy_verified else '待确认'))
                print(f'请先在原网站面板配置 HTTPS 端口 {number}，转发到 http://127.0.0.1:{v["MEDIADOCK_HTTP_PORT"]}。')
                print('保留完整 Host 和 Origin。运行 mediadock proxy 查看模板，配好后执行 mediadock proxy-check。')
            if mode == 'http':
                print('临时 HTTP 对外开放。密码和会话会明文传输，分享账号前建议切换 HTTPS。')
            if mode == 'auto':
                from .wizard import EXPLANATIONS
                print('自动续期  ' + EXPLANATIONS[v['MEDIADOCK_ACME_METHOD']])
            print(f'外网访问  待确认。请在云安全组和防火墙放行所需来源的 TCP {number}，用手机流量打开上面的地址。')
        print('管理员用邮箱登录，成员用用户名登录。初次登录请按网页提示改密。')
        print('管理菜单  mediadock    改网址  mediadock access    查看初始账号  mediadock users')
        print(f'安装目录  {self.root}\n完整管理命令  sh {shlex.quote(str(self.hosted / "manage.sh"))}')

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

    @configuration_lock
    def resume(self, source=False):
        self.start(source=source, upgrade=True)

    def start(self, source=False, *, upgrade=False, refresh=False):
        self.acquire(source=source, refresh=refresh)
        self.validate_configuration()
        if upgrade:
            self.backup_before_upgrade()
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
    def apply_configuration(self, *, restore=False, install=False, edit=None, automatic=None):
        previous = self.hosted / 'state/configuration/previous'
        if restore and not (previous / '.env').is_file():
            raise DeployError('未找到可恢复的上一次配置。')
        if restore:
            self.existing()
        self.checked = self.proxy_verified = False
        snapshot = Snapshot(self.hosted)
        had_settings = self.settings.is_file()
        applied = False
        try:
            if restore:
                Snapshot.restore(self.hosted, previous)
            else:
                if automatic is not None:
                    self.configure(automatic=automatic)
                elif edit:
                    self.configure(edit)
                else:
                    self.configure()
            self.load()
            if self.values['MEDIADOCK_MODE'] == 'proxy':
                from .proxy import generate
                generate(self.hosted, self.values)
            self.acquire(source=os.getenv('MEDIADOCK_BUILD_FROM_SOURCE') == '1')
            self.validate_configuration()
            if install:
                self.backup_before_upgrade()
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
                try:
                    self.load()
                except LoopbackMismatch as error:
                    # Restore the previous private listener only, never infer public consent.
                    self.values = error.values
                    print('原来的服务仍限制在本机。请重新运行安装器选择访问范围。')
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
            try:
                read_settings(snapshot.directory / '.env')
            except DeployError:
                # An invalid legacy URL must not displace the last restorable settings.
                saved = snapshot.state / ('before-repair-' + snapshot.directory.name.removeprefix('transaction-'))
                snapshot.directory.replace(saved)
                print(f'已单独保存修复前的旧设置到 {saved}，可恢复的历史配置保持不变。')
            else:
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
            self.proxy_verified = True
            print('服务器访问该 HTTPS 地址及登录接口检查通过。请再从自己的浏览器验证公网连接。')
        finally:
            connection.close()

    def certificate_status(self):
        return health.check(self)

    @configuration_lock
    def certificate_check(self):
        failed = False
        if self.values['MEDIADOCK_MODE'] == 'tls':
            try:
                self._sync_certificate()
            except health.CHECK_ERRORS:
                failed = True
                print('同步未通过，请检查源文件。继续核对当前服务证书。')
        report = health.check(self, scheduled=True, sync_failed=failed)
        if report['status'] == 'error':
            raise DeployError('证书或网页异常，请按上方说明处理。')

    def edit(self, action):
        if action == 'certificate' and self.values['MEDIADOCK_MODE'] == 'tls':
            from .wizard import pair
            self.sync_certificate(new_pair=pair(self.hosted, urlsplit(self.values['MEDIADOCK_ORIGIN']).hostname))
        else:
            self.apply_configuration(edit=action)

    @configuration_lock
    def sync_certificate(self, *, new_pair=None):
        self._sync_certificate(new_pair=new_pair)
        self.certificate_status()

    def _sync_certificate(self, *, new_pair=None):
        if self.values['MEDIADOCK_MODE'] != 'tls':
            print('当前未使用自备证书模式，无需同步。自动 HTTPS 模式由 Caddy 自行续期。')
            return
        from .certificates import inspect_certificate, replace_file, save_pair
        directory = self.hosted / 'tls'
        if new_pair:
            certificate, key = new_pair
        else:
            try:
                sources = json.loads((directory / 'sources.json').read_text())
                certificate, key = Path(sources['certificate']), Path(sources['key'])
            except (OSError, ValueError, TypeError, KeyError) as error:
                raise DeployError('旧安装未记录证书源路径，请运行 mediadock certificate 重新导入一次。') from error
        inspect_certificate(certificate, urlsplit(self.values['MEDIADOCK_ORIGIN']).hostname, key)
        changed = any(source.read_bytes() != (directory / name).read_bytes() for source, name in ((certificate, 'cert.pem'), (key, 'key.pem')))
        if not changed and not new_pair:
            print('证书未变化，无需重载。')
            return
        running = self.compose('ps', '--status', 'running', '--services', capture=True).stdout.split()
        if 'tls' not in running:
            print('HTTPS 服务已停止，保留当前运行状态。启动后请再次同步。')
            return
        snapshot = Snapshot(self.hosted)
        reloaded = False
        try:
            save_pair(directory, certificate, key)
            inspect_certificate(directory / 'cert.pem', urlsplit(self.values['MEDIADOCK_ORIGIN']).hostname, directory / 'key.pem')
            self.validate_configuration()
            reloaded = True
            self.reload_tls()
        except (Exception, KeyboardInterrupt):
            # Keep the bind-mounted directory inode. Only replace the changed files.
            for name in ('cert.pem', 'key.pem', 'sources.json', 'Caddyfile'):
                previous = snapshot.directory / 'tls' / name
                if previous.is_file():
                    replace_file(directory / name, previous.read_bytes())
            if reloaded:
                try:
                    self.reload_tls()
                except health.CHECK_ERRORS as error:
                    raise DeployError(f'证书文件已恢复，但 HTTPS 服务恢复失败。备份保留在 {snapshot.directory}。') from error
            snapshot.discard()
            raise
        snapshot.commit()
        print('续期证书已重新加载，应用和账号数据保持不变。')

    def reload_tls(self):
        self.compose('exec', '-T', 'tls', 'caddy', 'reload', '--force', '--config', '/etc/caddy/Caddyfile', '--adapter', 'caddyfile', timeout=255)
        self.wait_for_page()

    def watch_certificate(self):
        from .timers import MARKER, units
        if self.values['MEDIADOCK_MODE'] not in health.ADVICE:
            raise DeployError('当前为 HTTP，切换 HTTPS 后再启用证书检查。')
        if os.geteuid() != 0 or not shutil.which('systemctl'):
            raise DeployError('安装定时同步需要 root 和 systemd。也可以把 mediadock cert-sync 放入你现有 ACME 客户端的续期部署钩子。')
        run(['systemctl', 'show', '--property=Version', '--value'], capture=True)
        directory = Path('/etc/systemd/system')
        configuration = units(self.hosted)
        for name in configuration:
            target = directory / name
            if target.exists() and not target.read_text().startswith(MARKER):
                raise DeployError(f'{target} 已存在且不属于本项目，未覆盖。可使用现有续期钩子执行 mediadock cert-sync。')
        for name, content in configuration.items():
            (directory / name).write_text(content)
            (directory / name).chmod(0o644)
        run(['systemctl', 'daemon-reload'])
        run(['systemctl', 'enable', '--now', 'mediadock-cert-sync.timer'])
        print('已启用每小时证书和网页检查。自备证书会自动同步。通过 mediadock notify 配置提醒邮箱。')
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
            print('\n1 切换访问方式    2 查看网站转发步骤    3 检测当前地址\n4 同步续期证书    5 恢复上次访问配置（不恢复账号）    6 开启每小时证书检查\n7 只改网页端口    8 只改域名    9 更换证书或验证授权\n10 设置邮件提醒    11 测试通知    12 立即检查证书和续期\n0 返回')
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
                elif choice in ('7', '8', '9'):
                    self.edit({'7': 'port', '8': 'domain', '9': 'certificate'}[choice])
                elif choice in ('10', '11'):
                    health.configure_mail(self, test=choice == '11')
                elif choice == '12':
                    self.certificate_check()
                else:
                    print('请选择菜单中的数字。')
            except (Cancelled, *health.CHECK_ERRORS) as error:
                print(str(error))
                self.load()


def main():
    os.umask(0o077)
    action = sys.argv[1] if len(sys.argv) == 2 else 'menu' if len(sys.argv) == 1 else ''
    automatic = None
    if len(sys.argv) == 4 and sys.argv[1:3] == ['install', '--https']:
        action, automatic = 'install', sys.argv[3]
    elif len(sys.argv) == 3 and sys.argv[1] == 'https':
        action, automatic = 'https', sys.argv[2]
    actions = ('install', 'https', 'menu', 'info', 'status', 'logs', 'start', 'restart', 'stop', 'update', 'backup',
               'configure', 'users', 'setup', 'doctor', 'dns', 'build', 'access', 'restore', 'proxy', 'proxy-check', 'cert-status', 'cert-sync', 'cert-watch',
               'cert-check', 'notify', 'notify-test', 'domain', 'port', 'certificate', 'restore-accounts', 'reset-admin')
    if action in ('help', '--help', '-h'):
        print('用法  mediadock [' + '|'.join(actions) + ']')
        print('自动申请并续期  mediadock https media.example.com[:端口]')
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
        if action == 'https' and automatic is None:
            automatic = ask('填写自己的公网域名，可带网页端口，输入 0 取消')
            if automatic == '0':
                return
        if automatic is not None:
            deployment.apply_configuration(install=True, automatic=automatic)
            return
        legacy = deployment.settings.exists() and 'MEDIADOCK_MODE=' not in deployment.settings.read_text()
        if action in ('configure', 'restore') or (action == 'install' and (not deployment.settings.exists() or legacy)):
            deployment.apply_configuration(restore=action == 'restore', install=action == 'install')
            return
        try:
            deployment.load()
        except LoopbackMismatch:
            if action != 'install':
                raise
            deployment.apply_configuration(install=True)
            return
        deployment.existing()
        while action == 'menu':
            deployment.info()
            print('\n1 查看状态  2 查看日志  3 启动  4 重启  5 更新\n6 账号管理  7 网址和证书  8 账号备份  9 网络诊断  10 从备份恢复账号  11 重置管理员密码  0 退出')
            choice = ask('选择', '0')
            if choice == '0':
                return
            if choice == '7':
                deployment.access()
                continue
            action = {'1': 'status', '2': 'logs', '3': 'start', '4': 'restart', '5': 'update', '6': 'users',
                      '8': 'backup', '9': 'doctor', '10': 'restore-accounts', '11': 'reset-admin'}.get(choice)
            if not action:
                print('请选择菜单中的数字。')
                action = 'menu'
        if action in ('install', 'start', 'build'):
            source = action == 'build' or os.getenv('MEDIADOCK_BUILD_FROM_SOURCE') == '1'
            if action == 'install':
                deployment.resume(source=source)
                deployment.initial_admin()
            else:
                deployment.start(source=source)
            if deployment.values['MEDIADOCK_MODE'] != 'auto':
                deployment.firewall()
            deployment.info()
        elif action in ('port', 'domain', 'certificate'):
            deployment.edit(action)
        elif action == 'cert-check':
            deployment.certificate_check()
        elif action in ('notify', 'notify-test'):
            health.configure_mail(deployment, test=action == 'notify-test')
        elif action == 'restore-accounts':
            deployment.restore_accounts()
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
            deployment.manual_backup()
        elif action in ('users', 'setup'):
            deployment.accounts()
        elif action == 'reset-admin':
            deployment.accounts(reset=True)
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
    except health.CHECK_ERRORS as error:
        print(f'\n{error}', file=sys.stderr)
        raise SystemExit(1)
