# MediaDock 托管版

适合自己部署，再给朋友或团队成员开账号。管理员在 PocketBase 建立和停用账号，成员在 MediaDock 登录、改密码、提交视频链接和下载自己的文件。公开页面没有注册入口。托管版和仓库里的 x-download 本地版可以分别运行，账号、平台 Cookie 和缓存不会互通。

## 在本机试用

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
| `MEDIADOCK_POCKETBASE` | `http://127.0.0.1:8090` | PocketBase 本机 HTTP 地址和端口 |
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

参考 [PocketBase 部署文档](https://pocketbase.io/docs/going-to-production/) 和 [Caddy 反向代理文档](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)。请只下载你拥有权利或已获许可的内容。
