"""Read-only installation hints. Never stop or rewrite an existing proxy."""
from pathlib import Path
import shutil
import subprocess

from .config import DeployError


def detect(available):
    tools = [name for name in ('nginx', 'caddy') if shutil.which(name)]
    if Path('/www/server/panel').is_dir():
        tools.append('宝塔面板')
    active = set()
    for entry in Path('/proc').glob('[0-9]*/comm'):
        try:
            name = entry.read_text().strip()
            cgroup = (entry.parent / 'cgroup').read_text()
            if any(marker in cgroup for marker in ('docker', 'containerd', 'kubepods')):
                continue
            if name in ('nginx', 'caddy', 'traefik'):
                active.add(name)
        except OSError:
            pass
    try:
        result = subprocess.run(['docker', 'ps', '--format', '{{.Label "com.docker.compose.project"}}|{{.Image}} {{.Names}}'],
                                capture_output=True, text=True, timeout=5)
        for line in result.stdout.splitlines():
            project, _, description = line.partition('|')
            if project == 'mediadock-hosted':
                continue
            for name in ('nginx', 'caddy', 'traefik'):
                if name in description.lower():
                    active.add(name + ' 容器')
    except (OSError, subprocess.TimeoutExpired):
        pass
    ports = {}
    for number, service in ((80, 'autohttps'), (443, 'autohttps'), (18115, 'mediadock'), (18443, 'tls')):
        try:
            available('0.0.0.0', number, service)
            ports[number] = True
        except DeployError:
            ports[number] = False
    return {'tools': tools, 'active': sorted(active), 'ports': ports}


def show(report):
    print('\n正在检测服务器环境，已有服务和配置保持不变。')
    for name in report['tools']:
        print('  已安装  ' + name)
    for name in report['active']:
        print('  正在运行  ' + name)
    for number, free in report['ports'].items():
        print(f'  TCP {number}  ' + ('可用' if free else '已占用或当前无法绑定'))
    if report['active']:
        print('建议选择 2，复用已有 HTTPS 反向代理。请确认对应服务确实负责你的域名。')
        return '2'
    if report['ports'][80] or report['ports'][443]:
        print('有域名时建议选择 3 独立 HTTPS，随后仍需核对域名解析和云安全组。')
    else:
        print('80/443 当前不可用。有域名和 DNS API 权限时可选 3 的 DNS 验证，也可选 2 复用已有网站或在 3 中导入证书。')
    return '3'
