#!/bin/sh
# Standalone bootstrap for MediaDock hosted edition.
set -eu

repository=https://github.com/mini3535/MediaDock.git

fail() {
    printf '\n%s\n' "$*" >&2
    exit 1
}

case "${1:-}" in
    -h|--help)
        printf '用法  sh mediadock-install.sh [安装目录]\n默认目录  %s/mediadock\n' "$HOME"
        exit 0
        ;;
esac
[ "$#" -le 1 ] || fail '只需提供一个安装目录。'
[ "$(uname -s)" = Linux ] || fail '快速部署请在 Linux 服务器上运行。'
case "$(uname -m)" in
    x86_64|aarch64|arm64) ;;
    *) fail '快速部署支持 Linux amd64 和 arm64。' ;;
esac
for dependency in git docker; do
    command -v "$dependency" >/dev/null 2>&1 || fail "缺少 $dependency，请先安装。详见仓库 hosted/README.md。"
done
docker info >/dev/null 2>&1 || fail '无法连接 Docker。请检查服务状态及当前账号的 Docker 权限。'

destination=${1:-"$HOME/mediadock"}
case "$destination" in
    /*) ;;
    *) destination="$PWD/$destination" ;;
esac
if [ -d "$destination/.git" ]; then
    remote=$(git -C "$destination" config --get remote.origin.url)
    case "$remote" in
        "$repository"|https://github.com/mini3535/MediaDock|git@github.com:mini3535/MediaDock.git) ;;
        *) fail '此目录属于其他仓库，请换一个安装目录。' ;;
    esac
    [ -f "$destination/hosted/manage.sh" ] || fail '此目录尚无快速部署脚本，请先在仓库目录执行 git pull --ff-only。'
    printf '检测到已有安装，将保留配置和数据。更新代码请使用 mediadock update。\n'
else
    [ ! -e "$destination" ] || [ -d "$destination" ] || fail '安装位置已被文件占用。'
    if [ -d "$destination" ] && [ -n "$(ls -A "$destination")" ]; then
        fail '安装目录非空，请选择空目录。'
    fi
    mkdir -p "$(dirname "$destination")"
    git clone --branch main --single-branch "$repository" "$destination"
fi
exec sh "$destination/hosted/manage.sh" install
