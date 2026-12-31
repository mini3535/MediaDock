# MediaDock

在自己的服务器上给朋友或团队开账号。管理员用邮箱登录，成员用用户名登录，每个人只看到自己的任务和文件。

| 我想做什么 | 从哪里开始 |
| --- | --- |
| 给朋友开账号、分配额度、管理下载 | 用本页的 **MediaDock 托管版** 快速部署，或看[完整安装和维护步骤](hosted/README.md) |
| 只在自己的电脑上使用原版 x-download | 打开[本地版独立说明](LOCAL.md)，无需部署账号服务 |

## 快速部署托管版

通过 SSH 登录 Linux 服务器。需要 amd64 或 arm64、Docker Engine 28+、Compose 2.24+、Python 3.10+、Git 和 curl。自备证书需要 OpenSSL。

**优先免密钥部署。只有选择 DNS 自动验证，才需要首次授权。**

| 部署方式 | 需要令牌 | 证书续期 |
| --- | --- | --- |
| 已有宝塔、1Panel、Nginx 或 Caddy 反代 | 不需要 | 原站点负责 |
| 80 或 443 可用，自动申请证书 | 不需要 | MediaDock 自动续期 |
| 导入已有证书 | 不需要 | 原签发工具负责，可自动同步 |
| Cloudflare DNS 自动验证 | 首次需要，同域名复用 | MediaDock 自动续期 |

### 有域名，直接自动申请 HTTPS 证书

先把自己的域名解析到服务器公网 IP。在 SSH 终端运行下面的命令，按提示输入域名，例如 `media.example.com`。想用指定端口可填写 `media.example.com:8443`。

~~~bash
curl -fsSL https://raw.githubusercontent.com/mini3535/MediaDock/main/hosted/install.sh -o mediadock-install.sh && sh mediadock-install.sh --https
~~~

MediaDock 自动检测端口、申请证书并持续续期。**通常只需输入域名。** 如果 80、443 已被占用，会尝试借用已有网站的验证目录，网页优先改用 8443 等空闲兼容端口。证书机构仍需能从公网访问验证入口。没有可用入口时会保留域名和端口，列出可选办法。

如果主动选择 Cloudflare DNS 验证，向导会显示已预填 Zone Read 和 DNS Edit 权限的官方链接。打开后选择账号和所需域名、确认创建，再把令牌复制回服务器一次。同域名重新部署和续期会沿用已有授权。

新装 HTTPS 优先使用 443，其次尝试 8443、2053、2083、2087、2096。已有端口和手动填写的端口会优先保留。使用其他端口且开启 Cloudflare 橙云代理时，按提示改用兼容端口或设置为“仅 DNS”。

首次快捷安装默认使用 `~/mediadock`。已有安装会识别原位置并保留账号，更新会短暂停服，临时下载会清理。可把域名和自选目录一并写进命令，例如 `sh mediadock-install.sh --https media.example.com /opt/apps/my-media`。安装成功后放行网页端口，在浏览器打开终端显示的完整网址。详见[自动证书说明](hosted/README.md#选项-3-独立-https自动申请及续期)。

### 只有 IP、已有网站或想自己选设置

~~~bash
curl -fsSL https://raw.githubusercontent.com/mini3535/MediaDock/main/hosted/install.sh -o mediadock-install.sh && sh mediadock-install.sh
~~~

首次安装可选任意空目录。已有安装也可在其他目录重新执行上面的命令，安装器会识别原位置。**更新会短暂停服，请先保存下载文件。** 应用更新前会备份并校验已有账号库。旧成员和管理员沿用原登录信息。

旧版填过公网 IP、朋友却打不开时，重新执行上面的命令。向导会提示重新选择访问范围，保留原端口。更新后用 `mediadock info` 查看浏览器访问地址。

### 选最符合自己的情况

| 向导入口 | 下一步 | 打开的地址示例 |
| --- | --- | --- |
| **1 我只有 IP，想先试用** | 选择本机、可信局域网或临时对外开放。外部访问需确认 HTTP 明文风险 | `http://203.0.113.10:18115` |
| **2 我已经有宝塔、1Panel、Nginx 或 Caddy** | 填最终网址，按提示在已有网站面板新增转发规则，复用 443 | `https://media.example.com` |
| **3 我有域名，想独立运行 HTTPS** | 自动申请并续期，或导入覆盖域名或 IP 的现成证书 | `https://media.example.com:8443` |

**旧版卡在 Cloudflare API Token 输入框**，按 `Ctrl+C` 退出，重新运行上方带 `--https` 的下载命令。新版只有主动选择 DNS 验证才会要求新密钥，直接回车或输入 `0` 可以返回。已有网站无法代为验证时，可选第 2 项接入原网站，或在第 3 项导入证书。

核对地址时按 `P` 换网页端口，按 `A` 设置内部端口，自动 HTTPS 按 `D` 修正域名、按 `V` 换验证方式。安装完成后打开终端显示的地址。外部使用还要放行所选 TCP 端口，用手机流量验证。只有本机模式时，请按提示用 SSH 转发。

### 第一次给朋友开通

1. 在网页登录终端生成的管理员邮箱和密码，换成自己的邮箱和新密码，重新登录。
2. 在「成员管理」填写用户名，按需设置到期日和每日次数，点「创建并生成密码」。
3. 复制登录说明给成员。初始密码单独私下交付，成员首次登录时必须改密。
4. 成员粘贴公开分享文案，预览标题、作者和可选格式，或直接开始下载。可尝试 16 个平台，支持符合条件的 MP4、WebM、分轨合并和 ZIP 图集。具体作品受源站访问和格式限制。

每个文件最多 128 MiB，完成后最多保留 30 分钟。每人同时处理 1 项，全站 2 项。仅下载自己有权使用的内容。详见[下载范围与限制](hosted/README.md#下载范围与安全边界)。

## 常用维护

管理员改过密码后又忘记时，通过 SSH 登录部署服务器，运行 `mediadock reset-admin`。选择管理员，核对邮箱后设置新密码，无需原密码。成员数据保留。旧版本先运行 `mediadock update`。普通成员忘记密码，请联系管理员在网页重置。

| 需要处理的事 | 在服务器执行 |
| --- | --- |
| 已安装新版，直接自动申请或切换到 HTTPS | `mediadock https media.example.com` |
| 查看网址、访问设置和证书管理菜单 | `mediadock access` |
| 只改网页端口、域名或证书 | `mediadock port`、`mediadock domain`、`mediadock certificate` |
| 恢复上次访问设置，保留账号 | `mediadock restore` |
| 备份账号、从备份恢复整个账号库 | `mediadock backup`、`mediadock restore-accounts` |
| 检查更新并升级 | `mediadock update` |

[部署、备份与故障处理](hosted/README.md) · [本地版说明](LOCAL.md) · [原项目 Angasky/x-download](https://github.com/Angasky/x-download)
