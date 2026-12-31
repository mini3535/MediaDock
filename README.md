# MediaDock

在自己的服务器上给朋友或团队开账号。管理员用邮箱登录，成员用用户名登录，每个人只看到自己的任务和文件。

| 我想做什么 | 从哪里开始 |
| --- | --- |
| 给朋友开账号、分配额度、管理下载 | 用本页的 **MediaDock 托管版** 快速部署，或看[完整安装和维护步骤](hosted/README.md) |
| 只在自己的电脑上使用原版 x-download | 打开[本地版独立说明](LOCAL.md)，无需部署账号服务 |

## 快速部署托管版

通过 SSH 登录 Linux 服务器。需要 amd64 或 arm64、Docker Engine 28+、Compose 2.24+、Python 3.10+、Git 和 curl。自备证书需要 OpenSSL。

~~~bash
curl -fsSL https://raw.githubusercontent.com/mini3535/MediaDock/main/hosted/install.sh -o mediadock-install.sh && sh mediadock-install.sh
~~~

首次安装可选任意空目录。已有安装也可在其他目录重新执行上面的命令，安装器会识别原位置。**更新会短暂停服，请先保存下载文件。** 应用更新前会备份并校验已有账号库。旧成员和管理员沿用原登录信息。

旧版填过公网 IP、朋友却打不开时，重新执行上面的命令。向导会提示重新选择访问范围，保留原端口。更新后用 `mediadock info` 查看浏览器访问地址。

### 选最符合自己的情况

| 向导入口 | 下一步 | 打开的地址示例 |
| --- | --- | --- |
| **1 我只有 IP，想先试用** | 选择本机、可信局域网或临时对外开放。外部访问需确认 HTTP 明文风险 | `http://203.0.113.10:18115` |
| **2 我已经有宝塔、Nginx 或 Caddy** | 填最终网址，按提示在已有网站面板新增转发规则，复用 443 | `https://media.example.com` |
| **3 我有域名，想独立运行 HTTPS** | 自动申请并续期，或导入覆盖域名或 IP 的现成证书 | `https://media.example.com:18443` |

**80、443 都被占用**，可用第 2 项接入现有网站，或选第 3 项，用 DNS 验证加空闲端口。支持 Cloudflare、阿里云、腾讯云 DNSPod 和华为云。没有 DNS 授权时也能用已有证书。向导不会关停其他网站。

核对地址时按 `P` 换网页端口，按 `A` 设置内部端口，自动 HTTPS 按 `V` 换验证方式。安装完成后打开终端显示的地址。外部使用还要放行所选 TCP 端口，用手机流量验证。只有本机模式时，请按提示用 SSH 转发。

### 第一次给朋友开通

1. 在网页登录终端生成的管理员邮箱和密码，换成自己的邮箱和新密码，重新登录。
2. 在「成员管理」填写用户名，按需设置到期日和每日次数，点「创建并生成密码」。
3. 复制登录说明给成员。初始密码单独私下交付，成员首次登录时必须改密。
4. 成员粘贴公开分享文案，预览标题、作者和可选格式，或直接开始下载。可尝试 16 个平台，支持符合条件的 MP4、WebM、分轨合并和 ZIP 图集。具体作品受源站访问和格式限制。

每个文件最多 128 MiB，完成后最多保留 30 分钟。每人同时处理 1 项，全站 2 项。仅下载自己有权使用的内容。详见[下载范围与限制](hosted/README.md#下载范围与安全边界)。

## 常用维护

| 需要处理的事 | 在服务器执行 |
| --- | --- |
| 查看网址、访问设置和证书管理菜单 | `mediadock access` |
| 只改网页端口、域名或证书 | `mediadock port`、`mediadock domain`、`mediadock certificate` |
| 恢复上次访问设置，保留账号 | `mediadock restore` |
| 备份账号、从备份恢复整个账号库 | `mediadock backup`、`mediadock restore-accounts` |
| 检查更新并升级 | `mediadock update` |

[部署、备份与故障处理](hosted/README.md) · [本地版说明](LOCAL.md) · [原项目 Angasky/x-download](https://github.com/Angasky/x-download)
