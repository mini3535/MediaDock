# MediaDock 托管版

适合自己部署，再给朋友或团队成员开账号。管理员在 PocketBase 建立和停用账号，成员在 MediaDock 登录、改密码、提交视频链接和下载自己的文件。公开页面没有注册入口。托管版和仓库里的 x-download 本地版可以分别运行，账号、平台 Cookie 和缓存不会互通。

## 快速部署

适用于 Linux amd64 / arm64。服务器需要 [Docker Engine 28.0.0+](https://docs.docker.com/engine/install/)、[Docker Compose 插件 2.24.0+](https://docs.docker.com/compose/install/linux/)、Git 和 curl，当前用户需要有 Docker 权限。Docker 28 起修复了旧版中回环端口可能被同网段访问的问题，见 [官方端口发布说明](https://docs.docker.com/engine/network/port-publishing/)。服务器需能访问 GitHub、Docker Hub、PyPI 和目标视频平台，为镜像和下载缓存预留磁盘空间。无需在宿主机安装 Python 或 PocketBase。

通过 SSH 登录服务器后运行下面的命令。

~~~bash
curl -fsSL https://raw.githubusercontent.com/mini3535/MediaDock/main/hosted/install.sh -o mediadock-install.sh && sh mediadock-install.sh
~~~

默认目录是 `~/mediadock`。要更改目录，可以运行 `sh mediadock-install.sh /opt/mediadock`。安装器会克隆本仓库，首次构建两个容器镜像，并等待服务通过健康检查。重复运行会沿用原配置和账号数据。一个 Docker 主机上的快速部署使用固定的 `mediadock-hosted` 项目，请在原安装目录维护。

### 选择访问方式

- **本机或 SSH 隧道**适合先试用。默认站点为 `http://127.0.0.1:18115`。在自己的电脑运行安装器显示的 SSH 命令，再用浏览器打开站点和后台。隧道终端需要保持打开。
- **已有 HTTPS 反代**适合给朋友或团队使用。填入浏览器会访问的完整地址，例如 `https://media.example.com`。在宝塔、Nginx 或 Caddy 中给该域名配置 HTTPS，反代到 `http://127.0.0.1:18115`，保留 Host 和 Origin 请求头。若端口已被占用，可以在安装时改为其他端口。

两个模式都只把应用和 PocketBase 端口发布到服务器的 `127.0.0.1`。安装器不会申请域名或证书，HTTPS 模式需要你已有可用反代。以下是默认端口的 Nginx 配置片段，将它放入该域名已启用 HTTPS 的 `server` 中。

~~~nginx
location / {
    client_max_body_size 8k;
    proxy_pass http://127.0.0.1:18115;
    proxy_set_header Host $http_host;
    proxy_set_header Origin $http_origin;
    proxy_read_timeout 600s;
}
~~~

反代运行在 Docker 容器中时，容器里的 `127.0.0.1` 指向自身。这份默认配置适用于服务器宿主机上的反代。Caddy 示例见下方「给别人使用」。

### 首次开户

1. 安装结束后，在自己电脑建立终端显示的 SSH 隧道。默认转发应用和后台的命令如下，将登录信息替换成自己的。

   ~~~bash
   ssh -N -L 127.0.0.1:18115:127.0.0.1:18115 -L 127.0.0.1:8090:127.0.0.1:8090 admin@YOUR_SERVER_IP
   ~~~

2. 用自己电脑的浏览器打开安装器显示的首次设置链接，在页面中设置 PocketBase 超级管理员邮箱和密码。该链接约 30 分钟有效，请私下保管。过期且尚未创建管理员时，在服务器运行 `mediadock restart`，再运行 `mediadock setup` 获取新链接。超级管理员密码由你设置，不会生成到项目文件或 Docker 日志中。
3. 在后台打开 `members`，创建成员记录，填写 `username`、密码和确认密码，开启 `enabled` 后保存。用户名用 3–32 位小写英文字母、数字、点、下划线或连字符，以字母或数字开头。初始密码至少 12 个字符、最多 64 字节，邮箱可留空。
4. 把站点地址、成员用户名和初始密码私下交给对应成员。成员在 MediaDock 登录后可以自行改密码。超级管理员用于后台管理，登录 MediaDock 网页使用 `members` 中的成员账号。

以后打开 [默认管理后台](http://127.0.0.1:8090/_/) 时，同样先建立 SSH 隧道。公开反代只转发 MediaDock。

### 管理与更新

安装成功后运行 `mediadock` 打开菜单，也可直接使用以下命令。

| 命令 | 用途 |
|---|---|
| `mediadock info` | 显示站点、后台地址和 SSH 命令 |
| `mediadock setup` | 显示首次创建管理员的临时链接 |
| `mediadock status` | 查看容器状态和健康情况 |
| `mediadock logs` | 查看最近日志并持续跟踪，Ctrl+C 退出 |
| `mediadock start` | 启动服务并等待健康检查 |
| `mediadock restart` | 重启服务 |
| `mediadock stop` | 停止服务，保留账号数据 |
| `mediadock configure` | 重新选择访问方式、站点和端口，然后应用配置 |
| `mediadock backup` | 短暂停服备份 PocketBase，随后恢复原先运行的服务 |
| `mediadock update` | 拉取 main、构建镜像、备份账号数据并启动新版 |

root 用户的快捷命令安装在 `/usr/local/bin/mediadock`，其他用户安装在 `~/.local/bin/mediadock`。若后者尚未加入 PATH，可直接运行 `~/.local/bin/mediadock`。命令被占用时会保留原命令，使用 `~/mediadock/hosted/manage.sh` 管理即可。更改安装目录时，使用安装器实际显示的完整路径。

配置保存在 `hosted/.env`。`configure` 会把旧配置留在 `hosted/.env.previous`。更新使用 Git 快进合并，检测到本地代码修改或历史分叉时会停止，并保留正在运行的容器。构建失败时，可修复网络后重新运行 `mediadock update`。更新服务会清除登录会话和临时下载任务，成员需重新登录。

### 安装失败后重试

若首次安装在构建阶段失败，`mediadock` 快捷命令可能还没有安装。在原安装目录拉取修复后，重新运行完整脚本即可，已有配置和账号卷会保留。下面使用默认安装目录，自定义安装目录请相应替换。

~~~bash
cd ~/mediadock
git pull --ff-only
sh hosted/manage.sh install
~~~

PocketBase 从官方 GitHub Release 下载，使用 30 秒网络超时，临时网络错误最多尝试 4 次，重试间隔为 2、4、8 秒。下载后先核对固定 SHA-256，再解压可执行文件，校验失败时不会使用该文件。构建输出会显示下载地址、尝试次数和原始错误，安装脚本会区分镜像构建失败与服务启动失败。

出现下载错误时，检查 Docker 构建环境能否通过 HTTPS 访问 `github.com` 和重定向后的 `release-assets.githubusercontent.com`，以及服务器时间、DNS、代理和证书配置。持续无法连接时，重试无法代替网络修复。排查时需要保留最早的 `PocketBase download attempt ... failed` 或 `SHA-256 verification failed` 错误，单独截取最后的 `exit code: 1` 无法确定原因。不要关闭证书或文件校验，也不需要删除数据卷。

### 账号数据与备份

账号数据存放在 Docker 命名卷 `mediadock-hosted_pocketbase`，下载缓存存放在 `mediadock-hosted_cache`。重新构建和重建容器会保留这些卷。不要运行 `docker compose down -v` 或删除账号数据卷。快速安装不会导入以前手动部署的 `pb_data`。

`backup` 和更新前的自动备份保存在安装目录的 `backups/pocketbase-时间-进程号.tar.gz`，包含已停止写入的 PocketBase 数据目录。备份包含账号资料，请加密复制到其他位置。同机备份不覆盖服务器磁盘损坏。也可以使用 PocketBase 后台自带的备份功能，后台生成的 ZIP 与此处的冷备份格式不同。恢复冷备份时，应停止两项服务，将对应备份完整解压到空的 PocketBase 数据卷，保留文件所有者 `10001:10001` 后再启动。

### 手动使用 Compose

已经克隆仓库时，也可以从仓库根目录运行以下命令。`.env` 中的站点必须和浏览器地址一致。

~~~bash
cd hosted
cp .env.example .env
# 按需要编辑 .env
docker compose up -d --build --wait --wait-timeout 120
./manage.sh info
./manage.sh setup
~~~

两个容器都以非 root 用户运行，启用只读根文件系统、健康检查和 `unless-stopped` 重启策略。应用保持单 worker。PocketBase 使用已验证兼容的 0.40.6，构建时核对官方发布包的 SHA-256。

## 不使用 Docker，在本机试用

需要 Linux 或 macOS、Python 3.12+、PocketBase 和可用的出站 HTTPS。以下命令从仓库根目录开始。PocketBase 可从 [官方发布页](https://github.com/pocketbase/pocketbase/releases/tag/v0.40.6) 获取，已用 0.40.6 做过集成测试。选择对应系统和架构的文件，核对发布页的 SHA-256，把解压后的可执行文件放到 `hosted/pocketbase/pocketbase`。

1. 安装 Python 依赖。

   ```bash
   cd hosted
   python3.12 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   ```

2. 在 `hosted/` 启动 PocketBase。保持这个终端运行。

   ```bash
   ./pocketbase/pocketbase serve --http=127.0.0.1:8090 \
     --dir=./pocketbase/pb_data --migrationsDir=./pocketbase/migrations \
     --hooksDir=./pocketbase/hooks --hooksWatch=false
   ```

   首次启动时打开终端显示的一次性安装链接，创建 PocketBase 超级管理员。以后使用 [本机管理后台](http://127.0.0.1:8090/_/) 登录。一次性安装链接和超级管理员密码只由管理员保管。

3. 在管理后台选择 `members`，创建一条记录。填写 `username`、密码及确认密码，再打开 `enabled` 并保存。用户名用 3–32 位小写英文字母、数字、点、下划线或连字符，以字母或数字开头。初始密码至少 12 个字符、最多 64 字节，建议用密码管理器生成随机密码。邮箱可留空。

4. 在另一个终端进入同一个 `hosted/` 目录，启动 MediaDock。

   ```bash
   .venv/bin/python -m uvicorn mediadock.app:app --host 127.0.0.1 --port 18115 \
     --workers 1 --limit-concurrency 80 --timeout-graceful-shutdown 20 --no-access-log
   ```

   打开 [MediaDock 本机网页](http://127.0.0.1:18115)，用刚创建的成员账号登录。默认只接受这个站点地址。

## 给别人使用

1. 在 Linux 服务器上由非 root 用户运行上面的两个服务，工作目录设为 `hosted/`。可以分别用 systemd 守护，设置开机启动和失败重启。保持两个端口仅监听回环地址。若机器上有其他不受信任的用户或服务，请另外隔离 PocketBase 端口与数据目录。
2. 给 MediaDock 配置独立域名和 HTTPS。启动 MediaDock 前设好 `MEDIADOCK_ORIGIN=https://media.example.com`。反向代理只转发到 MediaDock，保留浏览器的 Host 和 Origin。下面是 Caddy 示例，部署时替换域名。

   ```caddyfile
   media.example.com {
       request_body {
           max_size 8KB
       }
       reverse_proxy 127.0.0.1:18115 {
           stream_timeout 10m
       }
   }
   ```

3. 管理后台只通过本机或 SSH 隧道访问。可在自己电脑打开下方隧道，再访问 [管理后台](http://127.0.0.1:8090/_/)。不要给代理配置 PocketBase 的 API 或后台路由。

   ```bash
   ssh -N -L 127.0.0.1:8090:127.0.0.1:8090 admin@your-server
   ```

4. 私下把站点链接、用户名和初始密码交给对应成员，提醒首次登录后自行改密码。忘记密码时，由管理员在该成员记录上设置新的临时密码。需要暂停访问时，关闭 `enabled`。再次打开后，成员需要重新登录。停用会阻止后续请求，已经开始传输的文件可能仍会传完。

| 环境变量 | 默认值 | 用途 |
|---|---|---|
| `MEDIADOCK_ORIGIN` | `http://127.0.0.1:18115` | 浏览器中的完整站点地址，末尾不加斜杠。公开部署使用 HTTPS |
| `MEDIADOCK_POCKETBASE` | `http://127.0.0.1:8090` | 手动部署用本机 HTTP 地址。Compose 固定使用内部地址 `http://pocketbase:8090` |
| `MEDIADOCK_DATA` | `state` | 应用可写运行目录。生产建议使用专用目录，只有应用用户可以写入 |

## 下载限制与维护

- 支持提交 YouTube、Bilibili、抖音、TikTok、X 和 Instagram 的公开视频链接。仅保存源站提供的单文件 HTTPS MP4。部分平台或视频会因为验证、地区限制或缺少对应格式而失败。托管版不导入平台 Cookie，不处理直播、图集或分轨合并。清晰度档位表示最高允许高度。
- 每个文件最多 128 MiB，全站最多同时处理 2 个任务，每位成员可同时处理 1 个任务。处理超过 4 分钟会终止。文件通常在任务完成 30 分钟后清理。请为缓存预留至少 3 GiB，并在共享服务器上使用磁盘配额和出站网络规则，限制服务访问内网及云元数据。
- 账号由 PocketBase 持久保存。用 PocketBase 管理后台的备份功能生成备份，并加密存放在独立位置。不要把 `pb_data/`、`state/`、账号密码或 Cookie 加入 Git。重启 MediaDock 会清除登录会话和未过期任务。
- 访问 MediaDock 失败时，核对域名、HTTPS 和 `MEDIADOCK_ORIGIN`。出现账号服务不可用时，从服务器运行 `curl -fsS http://127.0.0.1:8090/api/health`，并检查 PocketBase 启动日志。仅当个别视频失败时，可换一条有权下载的公开视频或试试其他画质。

## 验证

在 `hosted/` 运行以下命令。集成测试用临时 PocketBase 和测试文件，需本机安装 OpenSSL，不会连接外部视频平台。

```bash
POCKETBASE_BIN=./pocketbase/pocketbase .venv/bin/python -m unittest discover -s tests -v
```

GitHub Actions 会分别在临时 Linux amd64 和 arm64 主机上构建 Compose，测试下载重试和错误分类，以及首次创建管理员、成员登录、端口绑定、重启和冷备份。`tests/smoke_compose.py` 会创建测试账号，只适合全新的可丢弃安装，需要显式设置 `MEDIADOCK_DISPOSABLE_TEST=1`。请勿对日常使用的部署运行这个脚本。

参考 [PocketBase 部署文档](https://pocketbase.io/docs/going-to-production/) 和 [Caddy 反向代理文档](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)。请只下载你拥有权利或已获许可的内容。
