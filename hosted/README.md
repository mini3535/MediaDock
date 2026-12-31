# MediaDock 托管版完整部署指南

管理员创建和停用成员，成员在网页登录、改密码、提交公开视频链接并下载自己的文件。公开页面没有注册入口。原 x-download 本地版独立保留，账号、平台 Cookie 和缓存不会互通。

## 1 准备服务器

- Linux amd64 或 arm64，当前用户可执行 Docker。
- [Docker Engine 28+](https://docs.docker.com/engine/install/) 和 [Docker Compose 插件 2.24+](https://docs.docker.com/compose/install/linux/)。旧版 Docker 的回环端口隔离行为见 [官方说明](https://docs.docker.com/engine/network/port-publishing/)。
- Python 3.10+、Git 和 curl。自备证书检查及定时同步还需要 OpenSSL。Python 用于标准库部署向导，应用依赖都放在镜像里。Ubuntu/Debian 缺少工具时可先执行 `sudo apt-get update && sudo apt-get install -y python3 git curl`。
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

位置记录保存在当前用户的 `~/.local/state/mediadock/install.json`，设置了 `XDG_STATE_HOME` 时使用该目录下的 `mediadock/install.json`。该文件只记录项目路径，不包含账号或密码。下载仓库后、进入端口和账号配置前便会保存记录。

一个 Docker 主机上的快速部署使用固定的 `mediadock-hosted` 项目。已有容器时会继续维护对应目录，传入冲突目录会显示原位置并停止，不会创建第二套安装。本入口不负责迁移已有安装位置。检测到本地代码修改或 Git 历史分叉也会停止，配置和账号卷会保留。

向导会先检测已安装和运行的反代程序、80/443 及常用端口，显示推荐方式。推荐只作为提示，不会覆盖现有站点或停止其他服务。端口占用时会建议其他端口，并允许重新输入。输入 0 可返回，Ctrl+C 可取消。

| 新向导选项 | 适用情况 | 浏览器地址示例 |
|---|---|---|
| 1 自动 HTTPS | 有自己的域名，希望自动申请和续期证书 | `https://media.example.com` 或 `https://media.example.com:18443` |
| 2 已有 HTTPS 反向代理 | 已有宝塔、Nginx、Caddy | `https://media.example.com` 或已有反代使用的其他端口 |
| 3 自备证书的独立 HTTPS | 已有 PEM 证书和私钥，端口自选 | `https://media.example.com:18443` |
| 4 HTTP 直接访问 | 可信内网或临时测试，无域名也可用 | `http://127.0.0.1:18115` 或明确开放后的 IP 加端口 |

新版将 HTTP 调整到选项 4。已有安装的配置和端口保持原状，更新后可运行 `mediadock configure` 切换方式。

### 选项 1 自动申请及续期 HTTPS 证书

1. 为自己拥有的域名配置正确的 A 记录。存在 AAAA 记录时，也需要正确的 IPv6 服务。向导会显示当前解析结果，仍需与服务器公网地址核对。
2. 选择 1，填写应用后端和 PocketBase 的本机端口，然后填写不含协议及端口的公网域名。
3. 根据服务器条件选择证书验证方式。仅修改网页端口无法绕过 HTTP 或 TLS 验证的固定公网端口要求。

| 验证方式 | 必须满足的条件 | 可用的网页 HTTPS 端口 |
|---|---|---|
| HTTP 验证 | 公网 TCP 80 可达并由本项目使用 | 443、18443 等可用端口 |
| TLS 验证 | 公网 TCP 443 可达并由本项目使用 | 必须为 443 |
| DNS 验证 | 拥有对应域名的 DNS API 权限，可访问服务商和 ACME 服务 | 18443 等任意空闲端口，无需占用 80/443 |

4. 80/443 都被占用时选择 DNS 验证。当前内置 Cloudflare、阿里云 DNS、腾讯云 DNSPod。DNSPod 使用腾讯云 SecretId 和 SecretKey，不使用旧版 DNSPod ID/Token。
5. 根据所选服务商，在服务器终端隐藏输入密钥。请使用限定所需域名及 DNS 记录操作权限的专用密钥，勿发送到聊天、勿写入命令参数。
6. 按第 3 节放行网页和验证所需的端口。等待镜像获取、配置检查、证书申请及 HTTPS 页面检查。
7. 用安装器显示的最终地址打开网页。自定义端口时地址必须包含端口，例如 `https://media.example.com:18443`。

Caddy 会持续申请和续期证书。请长期保留所需的验证端口、域名解析及 DNS API 权限，保持到 ACME 服务和 DNS 服务商的出站网络可用。证书和 ACME 账号保存在 `mediadock-hosted_certificates` 数据卷，镜像更新和服务重启不会删除它。不要执行带 `--volumes` 或 `-v` 的卸载命令。

DNS 密钥保存在 `hosted/acme/secrets/`，配置回滚备份也可能含有原密钥。请保护这些目录，目录权限为 0700，文件权限为 0600。不会进入 Git、`.env`、Compose 环境变量或命令参数。Caddy 在容器启动后从私有文件读取密钥，不保存展开后的运行配置。Docker 管理员和服务器 root 仍可读取容器进程与这些文件，请保护服务器权限。

使用 CDN 或 DNS 服务商的代理功能时，请确认支持所选 HTTPS 端口。需要通过自选端口直连服务器时，可将该记录设为仅 DNS，并确保解析指向服务器。

其他 DNS 服务商可先通过现有反代管理证书，选择 2，或外部申请证书后选择 3。自动模式目前针对域名，不自动申请 IP 地址证书。

自动证书的镜像标签为 `ghcr.io/mini3535/mediadock-app:v0.4.0-caddy`，包含三个 DNS 插件。默认从公开镜像拉取，失败时可从仓库 Dockerfile 的 autohttps 目标构建。

### 选项 2 使用已有 HTTPS 反向代理

适合已经运行宝塔、Nginx 或 Caddy 的服务器。现有网站已使用 443 时，通常可通过新增域名站点复用该反代。

1. 选择 2，填写最终 HTTPS 地址，例如 `https://media.example.com` 或 `https://media.example.com:19443`。
2. 填写应用本机端口，例如 18115，以及 PocketBase 本机管理端口。两者均绑定 127.0.0.1。
3. 安装器在 `hosted/proxy/` 生成 Nginx、Caddy 的完整站点示例、Docker 反代示例和宝塔操作步骤。
4. 运行 `mediadock proxy` 查看说明。根据实际反代使用对应文件，填写其管理的证书路径，保留完整 Host 和 Origin。
5. Nginx 修改后先执行 `nginx -t`，Caddy 修改后先验证配置，再按原有方式重载。本工具不会自动写入现有反代的配置文件。
6. 运行 `mediadock proxy-check`。它检查 HTTPS 证书、页面和登录接口，然后在自己的浏览器再次验证公网访问。

默认宿主机反代目标是 `http://127.0.0.1:18115`。反代本身在 Docker 中时，127.0.0.1 指向反代容器。可按生成的说明将其接入 `mediadock-hosted_default` 网络，使用 `mediadock:18115`。外部容器网络连接由现有编排持久化，本工具不会接管其他容器。

向导会尝试检查外部 HTTPS 地址。首次配置反代尚未完成时，会明确显示本机应用已就绪及外部配置仍待完成，不会把本机成功误报为公网已可访问。

### 选项 3 自备证书，独立 HTTPS 端口

1. 准备 PEM 完整证书链和未加密 PEM 私钥，证书必须有效且被浏览器信任。使用 IP 访问时，其 subjectAltName 必须包含对应 IP。
2. 选择 3，填写域名或 IP、本机应用和 PocketBase 端口，再填写独立 HTTPS 端口，默认 18443。
3. 填入证书和私钥在服务器上的绝对路径。向导会核对私钥匹配、证书生效时间、到期时间、域名或 IP 覆盖，显示剩余有效天数。
4. 文件复制到私有的 `hosted/tls/`。本模式仅使用所选 HTTPS 端口，不自动申请证书。
5. 浏览器访问例如 `https://media.example.com:18443`，在到期前由现有证书工具续期。

已有证书路径会自动作为下次导入的建议。续期工具更新原 PEM 文件后，可运行下面的命令验证并重载 HTTPS，应用无需重启。

~~~bash
mediadock cert-sync
~~~

需要自动检测外部续期文件时，在 root 且支持 systemd 的服务器运行下面的命令，或从 `mediadock access` 选择开启定时同步。它每小时检查一次原文件，只在证书有效且发生变化时重载 HTTPS。已停止的服务保持停机，重新启动后可再次执行同步。也可以把 `mediadock cert-sync` 配置为现有 ACME 客户端的续期部署钩子。

~~~bash
mediadock cert-watch
systemctl list-timers mediadock-cert-sync.timer
~~~

停止定时任务可执行 `systemctl disable --now mediadock-cert-sync.timer`。该任务负责同步已经续期的证书。自动申请与续期请使用选项 1，或由外部证书工具完成。

### 选项 4 HTTP 直接访问，仅供可信网络测试

1. 选择 4，填写浏览器访问的 IPv4 或域名，默认 127.0.0.1。
2. 选择应用监听 IPv4，默认 127.0.0.1 仅允许服务器本机连接。局域网可填写本机内网地址，所有网卡监听可填 0.0.0.0。
3. 选择 HTTP 端口和 PocketBase 本机管理端口。默认分别为 18115 和 8090，冲突时可换其他端口。
4. 监听地址超出回环地址时，必须输入大写 HTTP 确认明文风险，输入 0 可取消。
5. 明确选择公网监听、填写公网地址并放行端口后，才可从外部打开例如 `http://203.0.113.10:18115`。

**HTTP 会明文传输账号、密码和会话。正式公网使用请优先选择 HTTPS。** 默认回环监听时，远程浏览器可通过 SSH 转发测试，或运行 `mediadock configure` 改用 HTTPS。

## 3 放行访问端口

按当前方式放行对应端口。自动 HTTPS 的验证端口还需要长期可达。

1. 在云服务器控制台的安全组/云防火墙中，添加所选端口的 TCP 入站规则。可按需要限制允许访问的来源 IP。
2. 若本机启用了 UFW 或 firewalld，向导会询问是否放行这个端口。需要管理员权限，未自动放行时可手动处理。
3. 自动 HTTPS 的 HTTP 验证还需放行 TCP 80，TLS 验证需放行 TCP 443。DNS 验证和自备证书只需放行所选网页 HTTPS 端口。PocketBase 管理端口和 HTTPS 模式的应用后端无需对公网开放。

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
| `mediadock configure` | 更换访问方式、站点、端口或证书，验证失败自动恢复原配置 |
| `mediadock access` | 访问方式管理，查看状态、证书、模板和恢复选项 |
| `mediadock restore` | 恢复上一次成功配置，保留账号和数据卷 |
| `mediadock proxy` | 查看生成的 Nginx/Caddy 模板与宝塔步骤 |
| `mediadock proxy-check` | 检查外部 HTTPS 页面和登录接口 |
| `mediadock cert-status` | 查看证书有效期及不足 30 天提醒 |
| `mediadock cert-sync` | 验证外部续期文件并重载自备证书服务 |
| `mediadock cert-watch` | 可选安装每小时同步任务，需要 root 和 systemd |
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

更改访问方式时，原配置、证书、DNS 密钥和反代模板会先完整备份到 `hosted/state/configuration/`。镜像与 Caddy 配置检查通过后再启动新配置，并检查网页。已有安装失败时自动恢复原配置并尝试恢复原服务，若 Docker 或端口问题导致恢复服务也失败，会保留备份并明确提示。`mediadock restore` 可手动切回上一次成功配置，不会删除账号卷。

首次安装尚无可恢复配置时，失败会保留已经完整保存的配置，重新执行安装入口即可继续。配置恢复不等同于数据库恢复，也不会撤销已确认放行的本机防火墙规则、云安全组或外部反代的手工修改。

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

GitHub Actions 分别验证 Linux amd64、arm64 的完整安装，覆盖本地 Pebble CA 的真实 HTTP-01 和 TLS-ALPN-01 验证、证书持久化、自备证书更换后保持登录、三个 DNS 插件配置加载及错误输入保护、配置失败回滚、安装位置自动识别、任意当前目录恢复安装、自定义目录、自动生成管理员、网页首次修改邮箱和密码、网页与终端成员管理、密码输错原地重试、公网 HTTP、登录、后台回环绑定、端口冲突、更换端口、80/443 被占用时独立 HTTPS、已有 HTTPS 反代、重启和冷备份。发布多架构镜像后，再用无 GHCR 登录凭据的全新主机重复部署并验证更新保留账号。`tests/smoke_compose.py` 只允许在全新可丢弃环境设置 `MEDIADOCK_DISPOSABLE_TEST=1` 后运行，不能用于日常部署。

DNS 服务商 API 权限与插件参数见 [Cloudflare 插件](https://github.com/caddy-dns/cloudflare)、[阿里云插件](https://github.com/caddy-dns/alidns)、[腾讯云 DNSPod 插件](https://github.com/caddy-dns/tencentcloud)。

参考 [PocketBase 部署说明](https://pocketbase.io/docs/going-to-production/)、[Caddy TLS 说明](https://caddyserver.com/docs/caddyfile/directives/tls) 和 [Docker Compose 构建网络说明](https://docs.docker.com/reference/compose-file/build/#network)。
