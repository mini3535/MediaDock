# MediaDock 托管版完整部署指南

管理员创建和停用成员，成员在网页登录、改密码、提交公开视频链接并下载自己的文件。公开页面没有注册入口。原 x-download 本地版独立保留，账号、平台 Cookie 和缓存不会互通。

## 1 准备服务器

- Linux amd64 或 arm64，当前用户可执行 Docker。
- [Docker Engine 28+](https://docs.docker.com/engine/install/) 和 [Docker Compose 插件 2.24+](https://docs.docker.com/compose/install/linux/)。旧版 Docker 的回环端口隔离行为见 [官方说明](https://docs.docker.com/engine/network/port-publishing/)。
- Python 3.10+、Git 和 curl。Python 用于标准库部署向导，应用依赖都放在镜像里。Ubuntu/Debian 缺少工具时可先执行 `sudo apt-get update && sudo apt-get install -y python3 git curl`。
- 出站网络能访问 GitHub、GHCR 镜像仓库和目标视频平台。源码构建还需 Docker Hub 和 PyPI。
- 预留镜像和下载缓存空间，建议至少 3 GiB 可用空间。

以下步骤中的终端命令在服务器执行。浏览器地址在自己的电脑或手机打开。示例 IP `203.0.113.10` 和域名 `media.example.com` 都需要换成自己的。当前向导支持 IPv4 和域名。

## 2 安装并选择访问方式

~~~bash
curl -fsSL https://raw.githubusercontent.com/mini3535/MediaDock/main/hosted/install.sh -o mediadock-install.sh && sh mediadock-install.sh
~~~

安装目录可以自行选择。首次安装会询问目录，建议值为 `~/mediadock`，也可以明确指定自己的目录。下面只是自定义路径的示例。

~~~bash
sh mediadock-install.sh /opt/apps/my-media
~~~

重新运行时，可在任意当前目录执行公开安装命令，无需先 `cd`。安装器先识别已有容器的安装位置，包括已停止的容器，再通过安装位置记录、管理快捷命令、当前 Git 仓库和主目录中的旧版默认目录识别已有项目。识别成功后显示真实目录，再执行 Git 快进更新。安装中断后也会保留位置记录和已创建的管理快捷命令，方便重试。

无法自动识别时，向导会提示填写原目录或选择首次安装目录。找到多个项目目录时需要明确选择。在无法交互的环境中，可像上面一样显式传入目录。安装器不会扫描整块磁盘。历史安装使用了自定义路径，且尚未创建容器、快捷命令或位置记录时，请填写该原路径。

位置记录保存在当前用户的 `~/.local/state/`mediadock/install.json``，设置了 `XDG_STATE_HOME` 时使用该目录下的 `mediadock/install.json`。该文件只记录项目路径，不包含账号或密码。下载仓库后、进入端口和账号配置前便会保存记录。

一个 Docker 主机上的快速部署使用固定的 `mediadock-hosted` 项目。已有容器时会继续维护对应目录，传入冲突目录会显示原位置并停止，不会创建第二套安装。本入口不负责迁移已有安装位置。检测到本地代码修改或 Git 历史分叉也会停止，配置和账号卷会保留。

向导提供下面三个选项。端口被占用时会提示更换，应用、后台和独立 HTTPS 端口应互不相同。

### 选项 1 直接用 IP 或域名加 HTTP 端口

无需证书，不占用 80/443，适合先完成部署或在受信任网络中使用。

1. 选择 `1`。
2. 填服务器控制台显示的公网 IPv4，或已解析到该服务器的域名。不要填协议、端口或路径。
3. HTTP 端口可用默认 `18115`，也可改成 `19115` 等空闲端口。
4. PocketBase 本机管理端口默认 `8090`，被占用可改 `9090`。后台不会对公网开放。
5. 等待镜像拉取和服务启动。

如果输入公网 IP `203.0.113.10`、HTTP 端口 `18115`，最后浏览器访问 `http://203.0.113.10:18115`。域名也可以带同样的端口访问，但浏览器地址必须与向导中填写的地址一致。若要从 IP 切换成域名，运行 `mediadock configure` 修改。

**HTTP 会明文传输账号、密码和会话，不能提供 HTTPS 的传输保密性。正式向公网成员开放时建议选择 HTTPS。**

### 选项 2 使用已有的 HTTPS 反向代理

适合已经使用宝塔、Nginx 或 Caddy 的服务器。80/443 已由现有反代占用时，可在同一反代新增域名站点。

1. 给域名配置 A 记录，指向服务器公网 IPv4。若有 AAAA 记录，也需要正确的 IPv6 服务，否则应移除错误记录。
2. 选择 `2`，输入最终浏览器地址，例如 `https://media.example.com`，或者已有反代监听的 `https://media.example.com:19443`。
3. 选择应用本机端口，例如 `18115`，此端口只绑定 `127.0.0.1`。
4. 在原反代中配置证书及该站点，将请求转发到 `http://127.0.0.1:18115`，保留原始 Host 和 Origin 请求头。
5. 反代配置完成，并放行最终访问端口后，再用浏览器访问输入的地址。

向导不会接管现有反代或修改其他网站。这个模式中，显示的站点地址需要原反代配置完成后才可从外部打开。

Nginx 示例片段放在对应 HTTPS 站点的 `server` 中。证书和 `listen` 端口在原站点配置，后端端口按实际选择修改。

~~~nginx
location / {
    client_max_body_size 8k;
    proxy_pass http://127.0.0.1:18115;
    proxy_set_header Host $http_host;
    proxy_set_header Origin $http_origin;
    proxy_read_timeout 600s;
}
~~~

已有 Caddy 时可新增以下站点。使用默认 HTTPS 端口时，浏览器地址填 `https://media.example.com`。证书申请仍需要符合 Caddy 的域名验证条件。

~~~caddyfile
media.example.com {
    request_body {
        max_size 8KB
    }
    reverse_proxy 127.0.0.1:18115 {
        stream_timeout 10m
    }
}
~~~

如果反代本身运行在容器中，其 `127.0.0.1` 指向反代容器。这些示例适用于宿主机上的反代，容器反代需要另行配置与应用共享网络或使用可访问的宿主机地址。

### 选项 3 已有证书，使用独立 HTTPS 端口

适合 80/443 已被其他服务占用，希望使用 `https://域名:18443` 的情况。

1. 准备 PEM 完整证书链和未加密 PEM 私钥，证书必须未过期并覆盖要访问的域名。使用 IP 时，证书的 SAN 必须包含该 IP。浏览器无警告访问还需要证书链被浏览器信任。
2. 域名 A 记录指向服务器公网 IP。
3. 选择 `3`，填写域名或证书覆盖的 IP。
4. 选择应用本机端口和 PocketBase 本机管理端口。它们只绑定回环地址。
5. HTTPS 访问端口可用默认 `18443`，也可选择其他空闲端口。
6. 填入证书链和私钥在服务器上的绝对路径。向导会验证证书与私钥能否加载，并复制到私有的 `hosted/tls/`。
7. 向导启动独立 Caddy TLS 服务，只占用所选 HTTPS 端口。此模式关闭自动证书申请及 HTTP 跳转，不使用 80/443。

完成后浏览器访问 `https://media.example.com:18443`。证书更新后运行 `mediadock configure` 重新导入并应用。向导不会自动续期证书。没有证书时可先选择 1，或在已有反代中办理证书后选 2。无法开放 80/443 时，可通过证书服务商的 DNS 验证方式获取证书，具体按对应服务商的要求操作。

## 3 放行访问端口

以选项 1 的 `18115` 或选项 3 的 `18443` 为例。

1. 在云服务器控制台的安全组/云防火墙中，添加所选端口的 TCP 入站规则。可按需要限制允许访问的来源 IP。
2. 若本机启用了 UFW 或 firewalld，向导会询问是否放行这个端口。需要管理员权限，未自动放行时可手动处理。
3. 不需要对公网放行 PocketBase 管理端口，也不需要为选项 1 和 3 额外开放 80/443。

UFW 示例使用所选端口替换 `18115`。

~~~bash
sudo ufw allow 18115/tcp
~~~

firewalld 示例。

~~~bash
sudo firewall-cmd --permanent --add-port=18115/tcp
sudo firewall-cmd --reload
~~~

本机页面检查通过只能证明服务在服务器上可用。外部访问还受云安全组、路由、域名解析、运营商限制和已有反代影响。向导会显示最终浏览器地址，请从自己的设备打开验证。

## 4 自动生成管理员，网页登录后修改账号

首次安装且数据库中没有管理员时，安装器会自动生成一个随机管理员邮箱和随机密码，显示在当前服务器终端。无需在终端手动设置管理员密码。

1. 等待安装器显示最终浏览器地址、管理员邮箱和初始随机密码。请私下保存，不要把含密码的截图发到公开聊天。
2. 在自己的浏览器打开站点，用生成的**管理员邮箱和初始密码**登录。
3. 首次登录直接显示“完善管理员账号”。填写自己的邮箱、当前初始密码、新密码及确认密码。新密码至少 12 个字符、最多 64 字节，需要与初始密码不同。
4. 保存后，初始账号凭据和旧登录立即失效。使用修改后的邮箱和密码重新登录。邮箱用于登录身份，当前流程不发送邮箱验证或找回邮件。
5. 进入“成员管理”创建成员，私下发送成员用户名和初始密码。也可以在页面停用、启用成员或重置成员密码。
6. 成员用用户名登录下载工作台，在右上角“账号设置”修改自己的密码。管理员控制台和成员下载工作台分开使用。

初始随机邮箱使用 `mediadock.invalid` 占位域名，首次设置需要换成自己的邮箱。完成修改后，管理员可随时在右上角“账号设置”再次修改邮箱和密码，保存时需要验证当前密码。

**密码要求会在输入前显示。** 网页校验失败会保留当前表单，终端输入过短、超过字节限制或两次密码不一致时，会在当前密码步骤重试，不需要重新填写邮箱或用户名。Ctrl+C 仍可主动取消操作。

### 初始账号丢失或安装中断

尚未完成首次网页设置时，可在服务器重新运行下面的命令查看相同的初始账号，不会重复创建管理员。

~~~bash
mediadock users
~~~

初始凭据暂存于 PocketBase 私有数据卷内的 `mediadock-initial-admin.json`，权限为 `0600`。它不写入 Git、项目 `.env`、命令参数或 Docker 日志。完成网页修改后会删除该文件。首次设置前的账号备份也可能包含该凭据，备份应妥善保管。

已有管理员的安装不会重新生成或覆盖邮箱和密码，直接用原管理员邮箱和密码登录 MediaDock 网页即可。若首次设置链接过期且管理员尚未创建，按提示运行 `mediadock restart` 后再运行 `mediadock users`。

### 保留终端成员管理和高级后台

完成首次设置后，仍可运行 `mediadock users`，输入当前管理员邮箱和密码，在终端创建成员、重置密码、停用、启用或查看成员。快捷命令不可用时，在项目目录运行 `sh hosted/manage.sh users`。

PocketBase 高级后台和原始管理 API 继续只绑定本机，公开网页仅提供限定的账号与成员管理功能。需要高级后台时，在自己电脑通过 SSH 转发管理端口，替换下面的 SSH 登录信息。

~~~bash
ssh -N -L 127.0.0.1:8090:127.0.0.1:8090 admin@YOUR_SERVER_IP
~~~

然后在自己电脑打开 `http://127.0.0.1:8090/_/`。自定义管理端口时相应修改。普通的首次设置和成员管理可直接在 MediaDock 网页完成，无需这一步。

## 5 已有安装失败或从旧版本迁移

安装或更新途中失败时，在服务器的任意目录重新运行下面这一条命令。它会重新下载最新安装器，识别已有项目目录并继续安装，保留已有配置和账号卷。

~~~bash
curl -fsSL https://raw.githubusercontent.com/mini3535/MediaDock/main/hosted/install.sh -o mediadock-install.sh && sh mediadock-install.sh
~~~

如果提示无法自动识别，填写原安装目录。也可以显式传入原路径，例如 `sh mediadock-install.sh /opt/apps/my-media`。请以自己的实际位置为准，无需创建 `/mediadock` 或将现有项目搬到该路径。完整安装后，日常更新也可在任意目录运行 `mediadock update`。

旧版只有 SSH 本机访问或反代配置时，新安装向导会明确让你重新选择访问方式。旧配置备份到 `hosted/.env.previous`。已经使用新向导配置过的安装会沿用配置，更改访问模式或端口请运行 `mediadock configure`。

报错 `fatal: not a git repository` 表示当前目录不是 Git 仓库，`cannot open hosted/manage.sh` 表示相对路径下没有该脚本。这两种情况可直接使用上面的公开安装入口解决，无需猜测项目路径。安装器也会显示带真实绝对路径的完整管理命令，包含空格的路径会自动引用。

请勿运行 `docker compose down -v`，该命令会删除数据卷。如果容器记录的原目录已经被删除或无法挂载，安装器会显示该目录并停止，请先恢复仓库和配置，保留现有数据卷。

## 6 网络和 DNS 排查

默认部署从 GHCR 拉取预构建的 amd64/arm64 镜像，PocketBase 和应用依赖已包含在镜像内。镜像拉取失败时，Linux 源码构建使用宿主机网络，避免默认构建桥接网络的 DNS 故障。两种方法都保留 HTTPS 和 PocketBase 固定 SHA-256 校验，不使用未经校验的镜像站。

~~~bash
mediadock doctor
~~~

该命令区分宿主机 DNS、容器外网 DNS 和服务状态。`Temporary failure in name resolution` 表示对应环境无法解析域名，重复重试不能修复持续 DNS 故障。

- 宿主机正常但构建容器解析失败时，默认预构建镜像或宿主机网络构建可避开该构建网络路径。
- 视频平台仍需要运行中的容器能够解析外网域名。向导会检测容器 DNS，失败时可为本项目设置可用 DNS。也可以运行 `mediadock dns`，输入服务器网络实际允许的 DNS 地址，多个地址用英文逗号分隔。
- 项目 DNS 保存在被 Git 忽略的 `hosted/compose.dns.yaml`，不修改 `/etc/resolv.conf` 或 Docker 全局配置。设置后会重新应用服务。
- GHCR 拉取使用 Docker 守护进程的网络。宿主机和守护进程都无法联网时，仍需修复服务器的 DNS、代理、证书或出站规则。
- 源码构建 PocketBase 使用 30 秒网络超时，临时网络失败最多尝试 4 次，先校验官方包再解压。

需要明确选择源码构建时运行 `mediadock build`。源码构建需安装 Docker Buildx，脚本只为本次构建授予 `network.host` 权限。默认 `mediadock start` 会优先拉取镜像。

## 7 管理和账号备份

| 命令 | 用途 |
|---|---|
| `mediadock` | 显示维护菜单 |
| `mediadock info` | 显示浏览器地址、当前访问方式和下一步 |
| `mediadock users` | 首次设置前查看生成的账号，完成设置后管理成员 |
| `mediadock configure` | 更换访问方式、站点、端口或证书并重新应用 |
| `mediadock status` | 查看服务状态 |
| `mediadock logs` | 持续查看日志，Ctrl+C 退出 |
| `mediadock doctor` | 诊断宿主机、容器 DNS 和服务 |
| `mediadock dns` | 设置本项目的容器 DNS |
| `mediadock start` | 获取镜像并启动，等待健康检查 |
| `mediadock restart` | 重启服务并检查网页 |
| `mediadock stop` | 停止服务，保留数据卷 |
| `mediadock update` | 拉取代码、获取镜像、备份账号并应用更新 |
| `mediadock backup` | 短暂停服备份 PocketBase，然后恢复原先运行的服务 |
| `mediadock build` | 使用宿主机网络源码构建并启动 |

root 快捷命令位于 `/usr/local/bin/mediadock`，其他用户位于 `~/.local/bin/mediadock`。快捷命令未加入 PATH 或已被占用时，使用安装器显示的完整脚本路径。

配置位于 `hosted/.env`，账号卷为 `mediadock-hosted_pocketbase`，下载缓存卷为 `mediadock-hosted_cache`。镜像重建、切换端口和更新会保留账号卷。更新、重建或重启应用会清除网页会话和临时任务，成员需要重新登录。

备份保存在安装目录的 `backups/pocketbase-时间-进程号.tar.gz`。备份包含账号数据库，请加密复制到其他位置。同机备份无法覆盖整台服务器磁盘损坏。恢复备份需要先停止服务，将冷备份还原到空的 PocketBase 数据卷，保留文件所有者 `10001:10001` 后再启动。请先在测试环境验证恢复流程。

## 下载范围与安全边界

支持提交 YouTube、Bilibili、抖音、TikTok、X 和 Instagram 的公开视频链接，仅保存源站提供的单文件 HTTPS MP4。平台验证、地区限制或缺少兼容格式都可能导致个别视频失败。托管版不导入平台 Cookie，不处理直播、图集或分轨合并。请只下载自己拥有权利或已获授权的内容。

每个文件最多 128 MiB，全站最多 2 个同时处理的任务，每个成员同时 1 个任务。处理超过 4 分钟会终止，任务文件通常在完成 30 分钟后清理。应用保持单 worker。共享服务器上还应设置磁盘配额及出站网络限制，阻止访问内网和云元数据。

## 开发验证

应用运行需要 Python 3.12+，宿主机部署向导只需标准库 Python 3.10+。在 `hosted/` 创建应用虚拟环境并安装 `requirements.txt` 后，设置本地 PocketBase 0.40.6 路径运行测试。

~~~bash
POCKETBASE_BIN=/absolute/path/to/pocketbase .venv/bin/python -m unittest discover -s tests -v
~~~

GitHub Actions 分别验证 Linux amd64、arm64 的完整安装，覆盖安装位置自动识别、任意当前目录恢复安装、自定义目录、自动生成管理员、网页首次修改邮箱和密码、网页与终端成员管理、密码输错原地重试、公网 HTTP、登录、后台回环绑定、端口冲突、更换端口、80/443 被占用时独立 HTTPS、已有 HTTPS 反代、重启和冷备份。发布多架构镜像后，再用无 GHCR 登录凭据的全新主机重复部署并验证更新保留账号。`tests/smoke_compose.py` 只允许在全新可丢弃环境设置 `MEDIADOCK_DISPOSABLE_TEST=1` 后运行，不能用于日常部署。

参考 [PocketBase 部署说明](https://pocketbase.io/docs/going-to-production/)、[Caddy TLS 说明](https://caddyserver.com/docs/caddyfile/directives/tls) 和 [Docker Compose 构建网络说明](https://docs.docker.com/reference/compose-file/build/#network)。
