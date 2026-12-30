#!/bin/sh
# Install and maintain one hosted deployment on the current Docker host.
set -eu
umask 077

script=$(readlink -f "$0")
root=$(CDPATH='' cd -- "$(dirname -- "$script")/.." && pwd -P)
hosted="$root/hosted"
settings="$hosted/.env"

fail() {
    printf '\n%s\n' "$*" >&2
    exit 1
}

check_runtime() {
    [ "$(uname -s)" = Linux ] || fail '快速部署请在 Linux 服务器上运行。'
    command -v docker >/dev/null 2>&1 || fail '请先安装 Docker Engine 和 Docker Compose 插件。'
    engine=$(docker version --format '{{.Server.Version}}') || fail '无法连接 Docker，请检查服务和当前账号的权限。'
    if ! printf '%s\n' "$engine" | awk -F. '{ exit !($1 >= 28) }'; then
        fail '需要 Docker Engine 28.0.0 或更高版本，以确保本机端口绑定的隔离行为。'
    fi
    plugin=$(docker compose version --short) || fail '请先安装 Docker Compose 插件 2.24.0 或更高版本。'
    if ! printf '%s\n' "$plugin" | awk -F. '{ sub(/^v/, "", $1); exit !($1 > 2 || ($1 == 2 && $2 >= 24)) }'; then
        fail '需要 Docker Compose 插件 2.24.0 或更高版本。'
    fi
}

valid_port() {
    printf '%s\n' "$1" | LC_ALL=C grep -Eq '^[1-9][0-9]{0,4}$' && [ "$1" -le 65535 ]
}

valid_https() {
    printf '%s\n' "$1" | LC_ALL=C grep -Eq '^https://([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z0-9]([a-z0-9-]*[a-z0-9])?(:[1-9][0-9]{0,4})?$' || return 1
    case "${1#https://}" in
        *:*) port=${1##*:}; valid_port "$port" && [ "$port" -ne 443 ] ;;
        *) return 0 ;;
    esac
}

load_settings() {
    [ -f "$settings" ] || fail '尚未配置。请运行本脚本 install。'
    site=$(sed -n 's/^MEDIADOCK_ORIGIN=//p' "$settings")
    http_port=$(sed -n 's/^MEDIADOCK_HTTP_PORT=//p' "$settings")
    admin_port=$(sed -n 's/^MEDIADOCK_ADMIN_PORT=//p' "$settings")
    valid_port "$http_port" && valid_port "$admin_port" && [ "$http_port" != "$admin_port" ] || fail '配置中的端口无效，请运行 mediadock configure。'
    [ "$site" = "http://127.0.0.1:$http_port" ] || valid_https "$site" || fail '站点地址无效，请运行 mediadock configure。'
}

compose() {
    env -u MEDIADOCK_ORIGIN -u MEDIADOCK_HTTP_PORT -u MEDIADOCK_ADMIN_PORT \
        docker compose --project-name mediadock-hosted --project-directory "$hosted" \
        --env-file "$settings" --file "$hosted/compose.yaml" "$@"
}

configure() {
    printf '\n选择访问方式\n  1  本机或 SSH 隧道，适合先试用\n  2  已有 HTTPS 反代，适合给朋友或团队使用\n选择 [1]  '
    IFS= read -r mode || mode=''
    mode=${mode:-1}
    case "$mode" in
        1) ;;
        2)
            printf '浏览器中的完整 HTTPS 站点地址，例如 https://media.example.com  '
            IFS= read -r site || site=''
            site=${site%/}
            valid_https "$site" || fail '请输入小写域名的 HTTPS 地址，不含路径。默认 443 端口无需填写。'
            ;;
        *) fail '请选择 1 或 2。' ;;
    esac
    printf 'MediaDock 本机端口 [18115]  '
    IFS= read -r http_port || http_port=''
    http_port=${http_port:-18115}
    printf 'PocketBase 本机管理端口 [8090]  '
    IFS= read -r admin_port || admin_port=''
    admin_port=${admin_port:-8090}
    valid_port "$http_port" && valid_port "$admin_port" && [ "$http_port" != "$admin_port" ] || fail '请输入 1–65535 内的两个不同端口。'
    [ "$mode" != 1 ] || site="http://127.0.0.1:$http_port"
    [ ! -f "$settings" ] || cp "$settings" "$settings.previous"
    pending=$(mktemp "$hosted/.env.XXXXXX")
    printf 'MEDIADOCK_ORIGIN=%s\nMEDIADOCK_HTTP_PORT=%s\nMEDIADOCK_ADMIN_PORT=%s\n' \
        "$site" "$http_port" "$admin_port" > "$pending"
    mv "$pending" "$settings"
}

check_project() {
    # Prevent another checkout from reusing this deployment's containers and volumes.
    container=$(compose ps -a -q pocketbase)
    if [ -n "$container" ]; then
        directory=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$container")
        [ "$directory" = "$hosted" ] || fail "此 Docker 主机已有 MediaDock 安装，目录为 $directory。请在原目录管理。"
    fi
}

build_services() {
    compose config --quiet
    # Keep download errors visible even when installation stdout is redirected.
    if ! compose --progress plain build "$@" >&2; then
        fail "镜像构建失败，尚未进入服务启动和健康检查。请检查上方下载或构建错误。
修复后在安装目录运行  sh hosted/manage.sh $command"
    fi
}

launch_services() {
    compose config --quiet
    if ! compose up -d --no-build --wait --wait-timeout 120; then
        compose ps -a >&2 || true
        compose logs --tail 40 >&2 || true
        fail '服务启动或健康检查失败。请检查上述状态和日志，修复后在安装目录运行 sh hosted/manage.sh start。'
    fi
}

start_services() {
    build_services
    launch_services
}

show_info() {
    printf '\nMediaDock 站点  %s\nPocketBase 管理后台  http://127.0.0.1:%s/_/\n' "$site" "$admin_port"
    printf '\n在自己的电脑终端建立 SSH 隧道，将 admin@YOUR_SERVER_IP 替换成服务器登录信息。\n'
    if [ "$site" = "http://127.0.0.1:$http_port" ]; then
        printf 'ssh -N -L 127.0.0.1:%s:127.0.0.1:%s -L 127.0.0.1:%s:127.0.0.1:%s admin@YOUR_SERVER_IP\n' \
            "$http_port" "$http_port" "$admin_port" "$admin_port"
        printf '保持隧道终端打开，然后用自己电脑的浏览器访问上面的两个地址。\n'
    else
        printf 'ssh -N -L 127.0.0.1:%s:127.0.0.1:%s admin@YOUR_SERVER_IP\n' "$admin_port" "$admin_port"
        printf '\nHTTPS 反代的目标  http://127.0.0.1:%s\n保留 Host 和 Origin 请求头。PocketBase 后台通过上述 SSH 隧道访问。\n' "$http_port"
    fi
    printf '\n首次创建管理员  mediadock setup\n管理菜单  mediadock\n查看状态  mediadock status\n查看日志  mediadock logs\n重新启动  mediadock restart\n完整更新  mediadock update\n账号备份  mediadock backup\n'
    printf '\n脚本的完整路径  %s\n' "$script"
}

show_setup() {
    if link=$(compose exec -T pocketbase cat /tmp/mediadock-pb-setup 2>/dev/null) && [ -n "$link" ]; then
        printf '\n请通过 SSH 隧道在自己的浏览器打开首次设置链接，有效期约 30 分钟。\n'
        printf 'http://127.0.0.1:%s/%s\n' "$admin_port" "$link"
        printf '在页面中设置超级管理员邮箱和密码，再到 members 创建并启用成员账号。请私下保管此链接。\n'
    else
        printf '\n没有待使用的首次设置链接。已创建管理员时，直接在后台登录。\n如果还未创建管理员，运行 mediadock restart 后再运行 mediadock setup。\n'
    fi
}

install_shortcut() {
    if [ "$(id -u)" -eq 0 ]; then
        bin_dir=/usr/local/bin
    else
        bin_dir="$HOME/.local/bin"
    fi
    shortcut="$bin_dir/mediadock"
    if [ -L "$shortcut" ] && [ "$(readlink -f "$shortcut")" = "$script" ]; then
        return
    fi
    if [ -e "$shortcut" ] || [ -L "$shortcut" ] || command -v mediadock >/dev/null 2>&1; then
        printf '\nmediadock 命令已被占用。请使用完整脚本路径管理。\n'
        return
    fi
    if mkdir -p "$bin_dir" && ln -s "$script" "$shortcut"; then
        printf '\n已安装管理命令  %s\n' "$shortcut"
        case ":$PATH:" in
            *":$bin_dir:"*) ;;
            *) printf '此目录还未加入 PATH，当前请使用 %s。\n' "$shortcut" ;;
        esac
    else
        printf '\n快捷命令安装失败，仍可使用完整脚本路径管理。\n'
    fi
}

backup_accounts() (
    mkdir -p "$root/backups"
    archive="$root/backups/pocketbase-$(date -u +%Y%m%dT%H%M%SZ)-$$.tar.gz"
    running=$(compose ps --status running --services)
    # shellcheck disable=SC2329
    resume() {
        result=$?
        trap - 0
        if [ -n "$running" ]; then
            # Compose returns only fixed service names here.
            # shellcheck disable=SC2086
            if ! compose start $running; then
                printf '备份后启动服务失败，请运行 mediadock start。\n' >&2
                result=1
            fi
        fi
        rm -f "$archive.partial"
        exit "$result"
    }
    trap resume 0
    trap 'exit 130' INT
    trap 'exit 143' TERM
    compose stop
    compose run --rm --no-deps -T --entrypoint tar pocketbase -czf - -C /data . > "$archive.partial"
    mv "$archive.partial" "$archive"
    printf '\n账号备份已保存  %s\n请将备份加密存放到其他位置。\n' "$archive"
)

update_project() {
    command -v git >/dev/null 2>&1 || fail '更新需要 Git。'
    [ -z "$(git -C "$root" status --porcelain --untracked-files=no)" ] || fail '仓库中有本地代码修改。请先提交或保存修改，再更新。'
    previous=$(git -C "$root" rev-parse HEAD)
    git -C "$root" fetch origin main
    git -C "$root" merge-base --is-ancestor HEAD origin/main || fail '本地历史与远端有分叉，请先处理本地提交。'
    git -C "$root" merge --ff-only origin/main
    build_services --pull
    if [ -n "$(compose ps -a -q pocketbase)" ]; then
        backup_accounts
    fi
    launch_services
    printf '\n更新完成。更新前的代码版本  %s\n配置和账号数据已保留，浏览器需要重新登录。\n' "$previous"
    show_info
}

menu() {
    show_info
    while :; do
        printf '\n1 查看入口    2 查看状态    3 查看日志\n4 启动服务    5 重新启动    6 完整更新\n7 账号备份    8 修改访问配置    9 停止服务\n0 退出\n选择  '
        IFS= read -r action || return 0
        case "$action" in
            1) show_info; show_setup ;;
            2) compose ps ;;
            3) compose logs --tail 100 ;;
            4) start_services ;;
            5) compose restart; compose up -d --wait --wait-timeout 120 ;;
            6) update_project ;;
            7) backup_accounts ;;
            8) configure; load_settings; start_services; show_info ;;
            9) compose stop ;;
            0|'') return 0 ;;
            *) printf '请输入菜单中的数字。\n' ;;
        esac
    done
}

command=${1:-menu}
case "$command" in
    -h|--help|help)
        printf '用法  mediadock [menu|info|setup|status|logs|start|restart|stop|update|backup|configure]\n'
        exit 0
        ;;
    install|menu|info|setup|status|logs|start|restart|stop|update|backup|configure) ;;
    *) fail '未知命令。运行 mediadock --help 查看用法。' ;;
esac
[ "$#" -le 1 ] || fail '每次只需提供一个管理命令。'
check_runtime
if [ "$command" = install ] && [ ! -f "$settings" ]; then
    configure
fi
if [ "$command" = configure ]; then
    configure
fi
load_settings
check_project
case "$command" in
    install) start_services; install_shortcut; show_info; show_setup ;;
    menu) menu ;;
    info) show_info ;;
    setup) show_setup ;;
    status) compose ps ;;
    logs) compose logs --tail 100 --follow ;;
    start) start_services; show_info ;;
    restart) compose restart; compose up -d --wait --wait-timeout 120; show_info ;;
    stop) compose stop ;;
    update) update_project ;;
    backup) backup_accounts ;;
    configure) start_services; show_info ;;
esac
