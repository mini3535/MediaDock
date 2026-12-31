#!/bin/sh
# Standalone bootstrap for MediaDock hosted edition.
set -eu
case "${1:-}" in
    -h|--help)
        printf '%s\n' '用法  sh mediadock-install.sh [安装目录]' '自动 HTTPS  sh mediadock-install.sh --https [域名[:端口]] [安装目录]' '例如  sh mediadock-install.sh --https media.example.com:18443' '快捷模式首次安装默认在 ~/mediadock，已有项目会复用原位置。' '不指定目录时自动识别已有安装。首次安装可交互选择任意目录，建议值为 ~/mediadock。' '更新和重试可在任意目录重新运行本脚本，无需先 cd。'
        exit 0 ;;
    --https)
        [ "$#" -le 3 ] || { printf '%s\n' '用法  sh mediadock-install.sh --https [域名[:端口]] [安装目录]' >&2; exit 1; } ;;
    *) [ "$#" -le 1 ] || { printf '%s\n' '只需提供一个安装目录。' >&2; exit 1; } ;;
esac
[ "$(uname -s)" = Linux ] || { printf '%s\n' '快速部署请在 Linux 服务器上运行。' >&2; exit 1; }
case "$(uname -m)" in
    x86_64|aarch64|arm64) ;;
    *) printf '%s\n' '快速部署支持 Linux amd64 和 arm64。' >&2; exit 1 ;;
esac
for dependency in git docker python3; do
    command -v "$dependency" >/dev/null 2>&1 || { printf '缺少 %s，请先安装。详见仓库 hosted/README.md。\n' "$dependency" >&2; exit 1; }
done
docker info >/dev/null 2>&1 || { printf '%s\n' '无法连接 Docker。请检查服务状态及当前账号的 Docker 权限。' >&2; exit 1; }

# Preserve the caller's input for the wizard after reading this embedded program.
exec python3 - "$@" 3<&0 <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit('部署向导需要 Python 3.10 或更高版本。')

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile

os.dup2(3, 0)
os.close(3)
sys.stdin = open(0)
os.umask(0o077)
REPOSITORY = 'https://github.com/mini3535/MediaDock.git'
REMOTES = {REPOSITORY, REPOSITORY.removesuffix('.git'), 'git@github.com:mini3535/MediaDock.git'}
state_home = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state').expanduser()
record = state_home / 'mediadock/install.json'


def fail(message):
    raise SystemExit('\n' + message)


def quick_site():
    if len(sys.argv) == 2 and not sys.stdin.isatty():
        fail('请提供公网域名，例如 sh mediadock-install.sh --https media.example.com。')
    while True:
        try:
            value = sys.argv[2] if len(sys.argv) > 2 else input('请输入自己的公网域名，可带网页端口，输入 0 取消  ')
        except (KeyboardInterrupt, EOFError):
            fail('已取消，原有配置和账号保持不变。')
        value = value.strip().lower()
        if value == '0':
            fail('已取消，原有配置和账号保持不变。')
        hostname, colon, number = value.partition(':')
        if (len(hostname) <= 253 and '.' in hostname and not hostname.endswith(('.localhost', '.local'))
                and not re.fullmatch(r'[0-9.]+', hostname)
                and all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in hostname.split('.'))
                and (not colon or (re.fullmatch('[1-9][0-9]{0,4}', number) and int(number) <= 65535 and number != '80'))):
            return value
        message = '请填写自己的公网域名，可加 HTTPS 端口，例如 media.example.com:18443。不要填写 IP、协议或路径。'
        if len(sys.argv) > 2:
            fail(message)
        print(message)


quick = sys.argv[1:2] == ['--https']
site = quick_site() if quick else None
if quick:
    del sys.argv[1:3]
    print(f'自动 HTTPS  {site}。优先免密钥验证，必要时尝试已有网站的临时验证目录。', flush=True)


def run(*args, check=True):
    result = subprocess.run([str(arg) for arg in args], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if check and result.returncode:
        fail(result.stderr.strip() or f'命令执行失败，退出码 {result.returncode}。')
    return result


def path(value):
    if not value or any(ord(char) < 32 or ord(char) == 127 for char in str(value)):
        fail('安装目录不能为空或包含控制字符。')
    return Path(value).expanduser().resolve()


def is_repository(root):
    return ((root / '.git').exists() and (root / 'hosted/manage.sh').is_file()
            and run('git', '-C', root, 'config', '--get', 'remote.origin.url', check=False).stdout.strip() in REMOTES)


def managed_directory():
    ids = run('docker', 'ps', '-aq', '--filter', 'label=com.docker.compose.project=mediadock-hosted').stdout.split()
    if not ids:
        return None
    containers = json.loads(run('docker', 'inspect', *ids).stdout)
    roots = set()
    for container in containers:
        working = container.get('Config', {}).get('Labels', {}).get('com.docker.compose.project.working_dir')
        if not working or not Path(working).is_absolute() or Path(working).name != 'hosted':
            fail('已有 MediaDock 容器缺少有效安装目录记录。请先核查 docker inspect 的 Compose 标签，当前未修改容器或数据卷。')
        roots.add(path(working).parent)
    if len(roots) != 1:
        fail('已有 MediaDock 容器记录了多个目录，请先核查。当前未修改容器或数据卷。\n' + '\n'.join(map(str, sorted(roots))))
    root = roots.pop()
    if not is_repository(root):
        fail(f'已有 MediaDock 容器记录的项目目录为 {root}，但原仓库不可用。请先恢复原目录或核查挂载情况。当前未新建安装，也未修改容器或数据卷。')
    return root


def discover():
    candidates = []

    def add(value):
        if value:
            root = path(value)
            if is_repository(root) and not any(root.samefile(item) for item in candidates):
                candidates.append(root)

    try:
        add(json.loads(record.read_text())['root'])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    for shortcut in (shutil.which('mediadock'), '/usr/local/bin/mediadock', Path.home() / '.local/bin/mediadock'):
        if shortcut:
            target = Path(shortcut).resolve()
            if target.name == 'manage.sh' and target.parent.name == 'hosted':
                add(target.parent.parent)
    add(run('git', '-C', Path.cwd(), 'rev-parse', '--show-toplevel', check=False).stdout.strip())
    add(Path.home() / 'mediadock')
    add(Path.home() / 'MediaDock')
    return candidates


def choose_directory():
    active = managed_directory()
    if len(sys.argv) == 2:
        selected = path(sys.argv[1])
        if active and selected != active:
            fail(f'检测到已有安装位于 {active}。当前不会新建第二套安装。\n继续维护可运行 sh mediadock-install.sh {shlex.quote(str(active))}')
        return selected
    if active:
        print(f'从已有容器识别到安装目录  {active}', flush=True)
        return active
    candidates = discover()
    if len(candidates) == 1:
        print(f'识别到已有项目目录  {candidates[0]}', flush=True)
        return candidates[0]
    if quick and not candidates:
        return path(Path.home() / 'mediadock')
    if candidates:
        print('检测到多个项目目录，请指定需要维护的原目录。', flush=True)
        for candidate in candidates:
            print(f'  {candidate}', flush=True)
    else:
        print('未自动识别到已有安装。曾经安装过时，请填写原安装目录以继续。首次安装可选择任意空目录。', flush=True)
    if not sys.stdin.isatty():
        fail('请在交互终端运行，或显式指定目录，例如 sh mediadock-install.sh "$HOME/mediadock"。已有安装请填写原目录。')
    while True:
        default = '' if candidates else str(Path.home() / 'mediadock')
        text = input('请输入安装目录' + (f' [首次安装建议 {default}]' if default else '') + '  ').strip()
        if text or default:
            return path(text or default)
        print('请输入要维护的完整项目目录。', flush=True)


def save_location(root):
    temporary = None
    try:
        record.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w', dir=record.parent, delete=False) as output:
            temporary = Path(output.name)
            json.dump({'root': str(root)}, output, ensure_ascii=False)
            output.write('\n')
        temporary.replace(record)
        temporary = None
    except OSError as error:
        print(f'无法保存安装位置记录，可用上方完整命令继续维护。{error}', file=sys.stderr, flush=True)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


try:
    destination = choose_directory()
    print(f'本次安装或维护目录  {destination}', flush=True)
    print('此目录可自选，后续更新会继续使用已有安装位置。', flush=True)
    retry = f'--https {site} ' if quick else ''
    print(f'重试本次安装  sh mediadock-install.sh {retry}{shlex.quote(str(destination))}', flush=True)
    if (destination / '.git').exists():
        if not is_repository(destination):
            fail('此目录未包含有效的 MediaDock 仓库，请核查原安装位置。')
        if run('git', '-C', destination, 'status', '--porcelain', '--untracked-files=no').stdout.strip():
            fail('安装目录有本地代码修改，请先保存修改后重试。配置和账号数据不会删除。')
        print('检测到已有项目，先更新管理脚本。已有账号库将在应用更新前停服备份并校验，临时下载会清理，请先保存。', flush=True)
        run('git', '-C', destination, 'fetch', 'origin', 'main')
        run('git', '-C', destination, 'merge', '--ff-only', 'origin/main')
    else:
        if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
            fail('安装目录非空或被文件占用，请填写原 MediaDock 仓库目录或选择空目录。')
        destination.parent.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(['git', 'clone', '--branch', 'main', '--single-branch', REPOSITORY, str(destination)])
        if result.returncode:
            fail('仓库下载失败，请查看上方错误。')
    if not is_repository(destination):
        fail('未找到有效的 MediaDock 管理入口，请检查仓库是否下载完整。')
    save_location(destination)
    manager = destination / 'hosted/manage.sh'
    print(f'完整管理命令  sh {shlex.quote(str(manager))}', flush=True)
    os.execv('/bin/sh', ['sh', str(manager), 'install', *(['--https', site] if quick else [])])
except KeyboardInterrupt:
    fail('操作已取消，已有配置和账号卷会保留。')
except (OSError, ValueError, TypeError) as error:
    fail(str(error))
PY
