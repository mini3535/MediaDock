"""Read-only installation hints. Never stop or rewrite an existing proxy."""
from pathlib import Path
import shutil
import subprocess

from .config import DeployError


def detect(available):
    tools = [name for name in ('nginx', 'caddy') if shutil.which(name)]
    if Path('/www/server/panel').is_dir():
        tools.append('宝塔面板')
    if Path('/opt/1panel').is_dir():
        tools.append('1Panel')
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
    for number, service in ((80, 'autohttps'), (443, 'autohttps'), (8443, 'tls'), (18115, 'mediadock')):
        try:
            available('0.0.0.0', number, service)
            ports[number] = True
        except DeployError:
            ports[number] = False
    return {'tools': tools, 'active': sorted(active), 'ports': ports}


def show(report, *, quick=False):
    print('\n正在检测服务器环境，已有服务和配置保持不变。')
    for name in report['tools']:
        print('  已安装  ' + name)
    for name in report['active']:
        print('  正在运行  ' + name)
    for number, free in report['ports'].items():
        print(f'  TCP {number}  ' + ('可用' if free else '已占用或当前无法绑定'))
    if quick:
        return
    print('优先免密钥部署，只有选择 DNS 自动验证才需要首次授权。')
    if report['active']:
        print('已有网站可选 2。希望自动申请证书并用独立端口时选 3。')
    if report['ports'][80] or report['ports'][443]:
        print('有域名时建议选择 3 独立 HTTPS，随后仍需核对域名解析和云安全组。')
    else:
        print('80 和 443 都已占用或不可用。选 3 可自动检查已有网站能否代为验证，无需密钥。DNS 验证仅在手动选择时需要授权。')
    return '2' if report['active'] else '3'
