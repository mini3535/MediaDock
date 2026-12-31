# MediaDock 托管版完整部署指南

托管版 v0.6.2。管理员开通、停用和管理成员，成员登录后只能处理自己的作品和文件。公开页面没有注册入口。原 x-download 本地版独立保留，账号、平台 Cookie 和缓存不会互通。

## 1 准备服务器

- Linux amd64 或 arm64，当前用户可执行 Docker。
- [Docker Engine 28+](https://docs.docker.com/engine/install/) 和 [Docker Compose 插件 2.24+](https://docs.docker.com/compose/install/linux/)。旧版 Docker 的回环端口隔离行为见 [官方说明](https://docs.docker.com/engine/network/port-publishing/)。
- Python 3.10+、Git 和 curl。自备证书检查及定时同步还需要 OpenSSL。Python 用于标准库部署向导，应用依赖都放在镜像里。Ubuntu/Debian 缺少工具时可先执行 `sudo apt-get update && sudo apt-get install -y python3 git curl`。
- 出站网络能访问 GitHub、GHCR 镜像仓库和目标视频平台。源码构建还需 Docker Hub 和 PyPI。
- 预留镜像和下载缓存空间，建议至少 3 GiB 可用空间。

以下步骤中的终端命令在服务器执行。浏览器地址在自己的电脑或手机打开。示例 IP `203.0.113.10` 和域名 `media.example.com` 都需要换成自己的。当前向导支持 IPv4 和域名。

## 2 安装并选择访问方式

先按自己的情况选，默认推荐免密钥方式。

| 部署方式 | 需要令牌 | 证书续期 |
| --- | --- | --- |
| 已有宝塔、1Panel、Nginx 或 Caddy 反代 | 不需要 | 原站点负责 |
| 80 或 443 可用，自动申请证书 | 不需要 | MediaDock 自动续期 |
| 导入已有证书 | 不需要 | 原签发工具负责，可自动同步 |
| Cloudflare DNS 自动验证 | 首次需要，同域名复用 | MediaDock 自动续期 |

### 已有域名，快速开启 HTTPS

将自己的域名解析到本机公网 IP 后，在 SSH 终端运行以下命令。按提示输入域名，例如 `media.example.com`。希望指定网页端口时可输入 `media.example.com:8443`。

~~~bash
curl -fsSL https://raw.githubusercontent.com/mini3535/MediaDock/main/hosted/install.sh -o mediadock-install.sh && sh mediadock-install.sh --https
~~~

快捷模式会跳过证书类型和服务商菜单，自动检测验证入口，优先使用免密钥方式。首次安装默认使用 `~/mediadock`，重试会识别原位置。如果正在升级，应用会短暂停服，保留账号并清理临时下载，请提前保存。自动申请和续期需要持续可用的验证入口及网络，具体条件见下方第 3 个选项。

下列是独立示例，选择适合自己的一条即可。

| 需要 | 命令 |
|---|---|
| 已下载新版安装器，直接填域名 | `sh mediadock-install.sh --https media.example.com` |
| 首次安装指定网页端口和目录 | `sh mediadock-install.sh --https media.example.com:8443 /opt/apps/my-media` |
| 已安装新版，切换到自动证书 | `mediadock https media.example.com` |
| 查看网址与证书签发状态 | `mediadock info` 和 `mediadock cert-status` |

旧版如果卡在 Cloudflare API Token 输入框，可按 `Ctrl+C` 退出，重新运行本节带 `--https` 的完整下载命令。旧版脚本不识别这个新参数。

### 通过菜单安装，适用于 IP 试用、已有网站和自选设置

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

| 入口 | 怎么选 | 地址示例 |
|---|---|---|
| 1 我只有 IP，想先试用 | 仅本机、同一可信网络或临时对外开放 | `http://203.0.113.10:18115` |
| 2 我已经有网站管理工具 | 复用宝塔、Nginx 或 Caddy 的站点入口 | `https://media.example.com` |
| 3 我有域名，想独立运行 HTTPS | 默认自动申请，或导入已有证书 | `https://media.example.com:8443` |

核对预计地址时按回车应用，按 `P` 换网页端口，按 `A` 设置内部应用和账号管理端口，自动 HTTPS 下按 `D` 修正域名、按 `V` 改验证方式。已有配置优先沿用原端口。需要单独换端口时，直接运行 `mediadock port` 即可。

### 选项 1 只有 IP，先试用

1. 选择 1 后再按使用范围选择。默认仅本机，网页端口首选 18115。127.0.0.1 指当前设备，朋友在自己电脑上打开这个地址不能连接到你的服务器。
2. 只在服务器试用时按回车。远程可按完成提示建立 SSH 转发，保持终端连接后在自己电脑打开显示的本机地址。
3. 在可信局域网使用时选 2，填写这台服务器实际拥有的内网 IPv4，例如 `192.168.1.20`。只在可信网络放行该端口，不要配置公网转发。
4. 需要临时外部直连时选 3，填写公网 IP 或域名，核对端口。程序监听所有网卡。请限制可访问的来源，检查路由和云安全组。
5. 内网及外部访问均要求输入大写 `HTTP` 确认。HTTP 会明文传输密码和会话。正式分享账号请优先使用 HTTPS。

### 选项 3 独立 HTTPS，自动申请及续期

1. 为自己的域名设置指向服务器公网 IPv4 的 A 记录。存在 AAAA 记录时，要确保 IPv6 也能到达正确站点。向导会显示本机解析结果，请自行核对。
2. 选 3，回车选择自动申请，填域名，例如 `media.example.com`。向导自动安排两个内部端口，只需核对最终结果。
3. 默认按下表推荐验证方式。端口检测只检查本机，仍要确认云安全组和外网可达性。需要手动换验证方式时按 `V`。

| 服务器端口 | 免密钥验证方式 | 默认网页端口 |
|---|---|---|
| 80 和 443 都空闲 | Caddy 可使用 HTTP 或 TLS 验证。指定其他网页端口时通过 80 验证 | 443 |
| 只有 443 空闲 | TLS 验证，公网 443 要能直达服务器 | 443 |
| 只有 80 空闲 | HTTP 验证，公网 80 要能直达服务器 | 8443 或其他空闲端口 |
| 两个都被占用 | 自动检查已有网站能否代为提供验证文件 | 8443 或其他空闲端口 |

**两个端口都被占用时**，已有网站仍可通过公网 80 帮忙验证。安装器检查常用的宝塔、Nginx、1Panel 和部分 Docker 网站目录，在 `.well-known/acme-challenge/` 临时写入随机文件，使用所填域名向本机 80 请求同一文件。可以读回正确内容才采用该目录。检测也支持同一域名、同一路径跳转到有可信证书的 443 站点。安装器不会改写现有网站配置或重启原网站。只把网站的验证子目录挂入证书容器，账号和证书私钥始终保存在独立数据卷内。请保持原网站可访问、验证目录可写，方便后续自动续期。

**没有找到可用网站时**，终端会保留刚刚填写的域名和端口。可以重新检测、指定这个域名的网站根目录、使用已有网站反向代理、导入现成证书，或主动选择 DNS 验证。若 443 可用，也可以直接换回 443。仅把网页端口换成 8443 不能证明域名归属。详见[证书机构的域名验证说明](https://letsencrypt.org/zh-cn/docs/challenge-types/)。

**只有选择 DNS 验证才需要为新授权提供密钥**。支持 Cloudflare、阿里云 DNS、腾讯云 DNSPod 和华为云 DNS。DNSPod 使用腾讯云 SecretId 和 SecretKey。请只授予指定域名所需的解析权限，在服务器终端隐藏输入。直接回车或输入 `0` 返回，已经填写的域名和端口会保留。不要输入登录密码，勿将密钥发到聊天或写入命令。已授权的同一域名可沿用原授权，使用 `mediadock certificate` 可更换。

选择 Cloudflare 后按下面的步骤完成首次授权。

1. 打开向导显示的 Cloudflare 官方链接，Zone Read、DNS Edit 权限和 MediaDock 名称已经预填。
2. 选择自己的账号，将区域资源限定为本次域名所属的区域，核对权限后创建令牌。
3. 将新令牌复制回服务器终端的隐藏输入框。以后同域名重新部署和自动续期会复用授权。

链接只预填创建表单，首次仍需账号所有者确认并复制令牌。MediaDock 使用 Cloudflare [官方令牌模板](https://developers.cloudflare.com/fundamentals/api/how-to/account-owned-token-template/)，不会申请管理其他 API 令牌的权限。

按第 3 节放行网页和验证所需的端口。等待镜像获取、配置检查、证书申请及 HTTPS 页面检查。打开终端显示的最终网址，包括自定义端口，例如 `https://media.example.com:8443`。手机切换到移动网络后再验证一次。

Caddy 会持续自动续期证书。请保留所选验证入口和域名解析，并保持到 ACME 服务的出站网络可用。使用 DNS 验证时还需保留服务商授权。证书和 ACME 账号保存在 `mediadock-hosted_certificates` 数据卷，镜像更新和服务重启不会删除它。不要执行带 `--volumes` 或 `-v` 的卸载命令。

DNS 密钥保存在 `hosted/acme/secrets/`，配置回滚备份也可能含有原密钥。请保护这些目录，目录权限为 0700，文件权限为 0600。不会进入 Git、`.env`、Compose 环境变量或命令参数。Caddy 在容器启动后从私有文件读取密钥，不保存展开后的运行配置。Docker 管理员和服务器 root 仍可读取容器进程与这些文件，请保护服务器权限。

新装 HTTPS 默认先选 443。不可用时优先尝试 8443、2053、2083、2087、2096，这些属于 Cloudflare [支持代理的 HTTPS 端口](https://developers.cloudflare.com/fundamentals/reference/network-ports/)。已有部署和手动指定的端口会优先保留。如果所有兼容端口都不可用，会建议其他空闲端口，并提示橙云代理的限制。网页使用兼容端口也仍需满足证书的域名验证条件。

Cloudflare 橙云代理无法使用 18443、19443 等普通自选端口。可运行 `mediadock port` 改用空闲兼容端口，或将域名设为“仅 DNS”后直连服务器。使用代理时将 SSL/TLS 加密模式设为 Full (strict)，并保留所选端口的防火墙规则。具体代理和验证条件仍需在自己的服务器上核对。

免密钥验证适用于任意域名解析服务商。自动模式目前针对域名，不自动申请 IP 地址证书。

自动证书的镜像标签为 `ghcr.io/mini3535/mediadock-app:v0.6.2-caddy`，包含已有网站验证模块和四个 DNS 插件。默认从公开镜像拉取，失败时可从仓库 Dockerfile 的 autohttps 目标构建。

### 选项 2 使用已有 HTTPS 反向代理

适合已经运行宝塔、Nginx 或 Caddy 的服务器。现有网站已使用 443 时，通常可通过新增域名站点复用该反代。

1. 选择 2，填写最终 HTTPS 地址，例如 `https://media.example.com` 或 `https://media.example.com:19443`。
2. 内部端口自动分配，应用和 PocketBase 后台均绑定 127.0.0.1。如有特殊需求，在核对时按 `A` 设置。
3. 安装器在 `hosted/proxy/` 生成 Nginx、Caddy 的完整站点示例、Docker 反代示例和宝塔操作步骤。
4. 运行 `mediadock proxy` 查看说明。根据实际反代使用对应文件，填写其管理的证书路径，保留完整 Host 和 Origin。
5. Nginx 修改后先执行 `nginx -t`，Caddy 修改后先验证配置，再按原有方式重载。本工具不会自动写入现有反代的配置文件。
6. 运行 `mediadock proxy-check`。它检查 HTTPS 证书、页面和登录接口，然后在自己的浏览器再次验证公网访问。

默认宿主机反代目标是 `http://127.0.0.1:18115`。反代本身在 Docker 中时，127.0.0.1 指向反代容器。可按生成的说明将其接入 `mediadock-hosted_default` 网络，使用 `mediadock:18115`。外部容器网络连接由现有编排持久化，本工具不会接管其他容器。

向导会尝试检查外部 HTTPS 地址。首次配置反代尚未完成时，会明确显示本机应用已就绪及外部配置仍待完成，不会把本机成功误报为公网已可访问。

### 选项 3 自备证书，独立 HTTPS 端口

1. 准备 PEM 完整证书链和未加密 PEM 私钥，证书必须有效且被浏览器信任。使用 IP 访问时，其 subjectAltName 必须包含对应 IP。
2. 选择 3，再选 2 使用已有证书，填写域名或 IP，核对自动推荐的 HTTPS 端口，按 `P` 可换端口。
3. 填入证书和私钥在服务器上的绝对路径。向导会核对私钥匹配、证书生效时间、到期时间、域名或 IP 覆盖，显示剩余有效天数。
4. 文件复制到私有的 `hosted/tls/`。本模式仅使用所选 HTTPS 端口，不自动申请证书。
5. 浏览器访问例如 `https://media.example.com:8443`，在到期前由现有证书工具续期。

已有证书路径会自动作为下次导入的建议。续期工具更新原 PEM 文件后，可运行下面的命令验证并重载 HTTPS，应用无需重启。

~~~bash
mediadock cert-sync
~~~

服务运行时会先校验文件、域名、有效期和配对关系，再用 Caddy 容器内的回环管理端口平滑重载。安装器核对实际送出的证书和网页，失败时尝试恢复旧文件并重新验证。不会自动改用 HTTP。首次升级到新版挂载方式、改网址或重启服务仍可能中断连接。请将外部证书源放在 `hosted/tls/` 之外，避免续期工具直接改写正在使用的文件。

### 检查证书和接收邮件提醒

网页「服务与备份」显示签发机构、到期时间、续期负责人、检查时间和处理建议。数据来自服务器的只读摘要。独立 HTTPS 检查本机实际提供的证书，已有网站检查域名对应的对外证书。自备证书使用导入链做本机验证，还要在目标设备核对浏览器信任状态。

~~~bash
mediadock cert-status
mediadock notify
mediadock notify-test
mediadock cert-watch
mediadock cert-check
~~~

- `notify` 在服务器终端询问 SMTP 服务、登录名、发件邮箱、管理员收件邮箱和授权码。支持 SSL 或 STARTTLS，测试邮件发送成功后才保存。凭据保存在 `hosted/state/mail.json`，权限 0600。再次运行可关闭提醒。配置接收邮箱不会自动启用定时器。
- `cert-watch` 需要 root 和 systemd，开启每小时检查。旧版仅同步文件的定时器需重新运行此命令升级。其他系统可由现有任务管理工具每小时执行 `mediadock cert-check`。内置 Caddy 自动续期独立运行，无需定时器。
- 检查会同步自备证书，核对 HTTPS、网页和最近的 Caddy 续期错误。连续两次失败、进入剩余 30、14、7、3、1 天的提醒区间时发信。同一状态不重复发送，恢复正常后通知一次。发送失败下次检查重试。邮件需要服务器能连接所选 SMTP 服务。
- 运行 `systemctl list-timers mediadock-cert-sync.timer` 查看任务，用 `systemctl disable --now mediadock-cert-sync.timer` 停止检查。已停止的网站不会被检查任务主动拉起。

## 3 放行访问端口

仅本机试用无需放行。局域网仅允许对应内网来源。需要外部访问时，按当前方式放行对应端口。自动 HTTPS 的验证端口还需要长期可达。

1. 在云服务器控制台的安全组/云防火墙中，添加所选端口的 TCP 入站规则。可按需要限制允许访问的来源 IP。
2. 若本机启用了 UFW 或 firewalld，向导会询问是否放行这个端口。需要管理员权限，未自动放行时可手动处理。
3. 自动 HTTPS 的 HTTP 验证需放行 TCP 80，TLS 验证需放行 TCP 443。借用原网站时请保持该网站的公网 80 和验证目录可用。DNS 验证和自备证书只需放行所选网页 HTTPS 端口。PocketBase 管理端口和 HTTPS 模式的应用后端无需对公网开放。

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
5. 进入“成员管理”，填写用户名，按需设置有效期和每日次数，点“创建并生成密码”。点击“复制登录说明”拿到网址、用户名和首次登录步骤。初始密码只在本次展示，单独私下交付，丢失后请重置。
6. 成员第一次登录或被重置密码后，必须先改密码，再用新密码登录下载工作台。升级前的老成员不强制改密。管理员需要下载时可以给自己开成员账号。
7. 按用户名搜索、停用或调整期限和额度。日期按北京时间计算，到期日当天仍能使用。每日额度 0 表示不限，按成功生成的文件计次，零点重置。预览、失败、取消和重复保存同一份文件不额外扣次数。
8. “服务与备份”展示应用和账号服务、并发任务、缓存盘空间、证书及最近 10 条账号备份记录。运维操作由服务器终端执行，网页不持有 Docker 管理权限。

初始随机邮箱使用 `mediadock.invalid` 占位域名，首次设置需要换成自己的邮箱。完成修改后，管理员可随时在右上角“账号设置”再次修改邮箱和密码，保存时需要验证当前密码。

**密码要求会在输入前显示。** 网页校验失败会保留当前表单，终端输入过短、超过字节限制或两次密码不一致时，会在当前密码步骤重试，不需要重新填写邮箱或用户名。Ctrl+C 仍可主动取消操作。

### 初始账号丢失或安装中断

尚未完成首次网页设置时，可在服务器重新运行下面的命令查看相同的初始账号，不会重复创建管理员。

~~~bash
mediadock users
~~~

初始凭据暂存于 PocketBase 私有数据卷内的 `mediadock-initial-admin.json`，权限为 `0600`。它不写入 Git、项目 `.env`、命令参数或 Docker 日志。完成网页修改后会删除该文件。首次设置前的账号备份也可能包含该凭据，备份应妥善保管。

已有管理员的安装不会重新生成或覆盖邮箱和密码，直接用原管理员邮箱和密码登录 MediaDock 网页即可。若首次设置链接过期且管理员尚未创建，按提示运行 `mediadock restart` 后再运行 `mediadock users`。

### 管理员改过密码后又忘记了

通过 SSH 登录部署 MediaDock 的服务器，运行下面的命令。无需原管理员密码，也不需要配置邮箱发信服务。

~~~bash
mediadock reset-admin
~~~

1. 终端会显示现有管理员邮箱。只有一个管理员时可直接回车选中，有多个时输入需要重置的编号。忘记邮箱也能在这里查看。
2. 核对选中的邮箱，输入 `1` 继续，直接回车可取消。
3. 输入新密码，再输入一次确认。至少 12 个字符、最多 64 字节，输入不回显。输错会在当前步骤重试。
4. 看到“管理员密码已重置”后，用显示的邮箱和新密码登录原来的网页地址。

该管理员的旧登录立即失效，之后请用重设的密码登录。成员账号、额度、使用记录和文件保持不变，无需重装或恢复整个数据库。重置不更改管理员邮箱，登录后可在“账号设置”修改。如果尚未完成首次设置，仍需按网页提示完善邮箱和密码。

此入口仅在服务器终端可用，请保护 SSH 和 Docker 权限。密码只临时写入容器内权限为 `0600` 的私有文件，PocketBase 读取后立即删除，失败时也会清理。不写入命令参数、项目配置或 Docker 日志。网页没有匿名重置管理员的入口。普通成员忘记密码，请联系管理员在“成员管理”重置。

旧版本请先运行 `mediadock update`，完成更新后再重置，升级不要求输入网页管理员密码。快捷命令不可用时，在项目目录运行 `sh hosted/manage.sh reset-admin`。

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

旧版只有 SSH 本机访问或反代配置时，新安装向导会明确让你重新选择访问方式。旧版填了外部网址却只监听本机时，安装器会重新询问访问范围。回车默认保留本机访问，输入 0 可取消，明确确认后才会对外开放。原网页和管理端口会尽量沿用。旧配置备份到 `hosted/.env.previous`。已经使用新向导配置过的安装会沿用配置，更改访问模式或端口请运行 `mediadock configure`。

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
| `mediadock reset-admin` | 忘记管理员邮箱或密码时，在服务器上选择账号并重设密码，无需原密码 |
| `mediadock configure` | 更换访问方式、站点、端口或证书，验证失败自动恢复原配置 |
| `mediadock port` / `mediadock domain` | 单改对外端口或域名，沿用内部端口。已有网站需同步改原来的转发规则 |
| `mediadock certificate` | 自备证书更换源文件，自动 HTTPS 更换验证方式或 DNS 授权 |
| `mediadock restore-accounts` | 校验备份副本、备份当前账号，明确确认后整库恢复 |
| `mediadock notify` / `mediadock notify-test` | 设置、关闭或测试证书邮件提醒 |
| `mediadock cert-check` | 立即同步并检查证书、页面和续期状态，按设置发送提醒 |
| `mediadock access` | 访问方式管理，查看状态、证书、模板和恢复选项 |
| `mediadock restore` | 恢复上一次成功配置，保留账号和数据卷 |
| `mediadock proxy` | 查看生成的 Nginx/Caddy 模板与宝塔步骤 |
| `mediadock proxy-check` | 检查外部 HTTPS 页面和登录接口 |
| `mediadock cert-status` | 查看证书有效期及不足 30 天提醒 |
| `mediadock cert-sync` | 验证外部续期文件并重载自备证书服务 |
| `mediadock cert-watch` | 可选安装每小时检查任务，需要 root 和 systemd |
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

### 先分清要恢复什么

- **网址或端口改错了**，用 `mediadock restore` 回到上一次访问配置。外部网站和安全组需在原面板处理。
- **成员账号需要恢复**，用 `mediadock restore-accounts` 选择账号备份。程序先在副本中验证压缩包和 SQLite 数据库并显示成员总数。确认需回退整个账号库时，输入 `RESTORE`。程序停服并备份现有数据，再恢复所选副本，失败时尝试重新载入操作前的安全备份。单个成员忘记密码，直接在网页重置即可。
- **仅检查或备份**，用 `mediadock backup`。普通备份会短暂停止项目服务，结束后恢复先前运行的服务。升级和重跑安装器在应用更新前执行相同备份校验，校验失败时中止升级。安装脚本文件可能已经更新，账号数据仍在原卷内。

账号备份在安装目录的 `backups/pocketbase-时间-编号.tar.gz`。整库恢复包含管理员、成员、密码和使用记录，会覆盖备份之后的账号变动。只选择本项目生成且自己信任的备份。备份文件可能含初始凭据，请加密保存到另一台设备，同机副本不能防止整盘丢失。

## 下载范围与安全边界

1. 粘贴一段分享文案或单个 HTTPS 作品链接。识别到多个链接时，选择一个作品。可以先点“预览信息”，查看标题、作者、可用清晰度和大小，平台提供封面时显示封面。未提供大小时显示未知，估算值以实际下载结果为准。
2. 点“开始下载”，或从预览中选择格式。直接下载时，清晰度表示上限，自动选择范围内的高画质。点“下载此格式”时按预览中选定的格式和清晰度下载。平台已更改格式时请点“换画质”重新预览。支持直接 HTTPS MP4、WebM 和同容器兼容音视频分轨合并。合并由 FFmpeg 在本地完成，不向它传入远程网址。仅有直播、播放列表、加密或不兼容分片时可能无法处理。
3. 公开页面含图片数据时，可尝试将小红书、快手、TikTok、抖音图集下载为 ZIP。每组最多 30 张，每张最多 16 MiB，支持 JPEG、PNG 和 WebP。源站不给公开图片地址时无法打包。
4. “我的任务”展示当前步骤、已收大小，有总大小时显示进度和预计剩余时间。可取消处理中的任务，失败后可直接重试或更换画质。完成后及时保存，倒计时为预计清理时间。

托管版可尝试 16 个平台，分别是 YouTube、Bilibili、抖音、TikTok、X、Instagram、快手、小红书、微博、Vimeo、Dailymotion、Facebook、Reddit、Pinterest、Snapchat 和 Twitch。平台登录要求、所在地区、公开页面结构及可用格式都会影响单条作品。托管版不导入平台 Cookie。请只下载你有权使用的内容。

单文件和合并前的音视频合计大小上限均为 128 MiB。每人同时 1 项，全站同时 2 项，单次处理最长 4 分钟。每人保留最近最多 5 项，全站最多 16 项，完成后最多保留 30 分钟。预览也占任务位置，较早的记录可提前清理。重启应用会清除登录和临时文件。应用保持单 worker。共享服务器请另设磁盘配额及网络出口限制，阻止访问内网和云元数据。

## 开发验证

应用运行需要 Python 3.12+，宿主机部署向导只需标准库 Python 3.10+。在 `hosted/` 创建应用虚拟环境并安装 `requirements.txt` 后，设置本地 PocketBase 0.40.6 路径运行测试。

~~~bash
POCKETBASE_BIN=/absolute/path/to/pocketbase .venv/bin/python -m unittest discover -s tests -v
~~~

本地测试可额外设置 `CADDY_BIN` 和 `FFMPEG_BIN` 指向可执行文件，验证真实平滑换证与分轨合并。安装 Node.js、Playwright 和 Chromium 后，使用上述 `POCKETBASE_BIN` 环境变量运行 `python tests/smoke_browser.py`，可验证手机和桌面布局以及开户、预览和下载交互。此测试用临时账号与模拟媒体，不会访问真实平台。

GitHub Actions 分别验证 Linux amd64、arm64 的完整安装，覆盖本地 Pebble CA 的真实 HTTP-01 和 TLS-ALPN-01 验证、由独立网站提供验证文件的签发和自动续期、证书持久化、换证时持续下载并保持登录、四个 DNS 插件配置加载及错误输入保护、配置失败回滚、安装位置自动识别、任意当前目录恢复安装、自定义目录、自动生成管理员、网页首次修改邮箱和密码、网页与终端成员管理、管理员忘记密码后本机重置及旧登录失效、密码输错原地重试、公网 HTTP、登录、后台回环绑定、端口冲突、更换端口、80/443 被占用时独立 HTTPS、已有 HTTPS 反代、重启、冷备份和账号恢复。发布多架构镜像后，再用无 GHCR 登录凭据的全新主机重复部署并验证更新保留账号。`tests/smoke_compose.py` 只允许在全新可丢弃环境设置 `MEDIADOCK_DISPOSABLE_TEST=1` 后运行，不能用于日常部署。

DNS 服务商 API 权限与插件参数见 [Cloudflare 插件](https://github.com/caddy-dns/cloudflare)、[阿里云插件](https://github.com/caddy-dns/alidns)、[腾讯云 DNSPod 插件](https://github.com/caddy-dns/tencentcloud)、[华为云插件](https://github.com/caddy-dns/huaweicloud)。

参考 [PocketBase 部署说明](https://pocketbase.io/docs/going-to-production/)、[Caddy TLS 说明](https://caddyserver.com/docs/caddyfile/directives/tls) 和 [Docker Compose 构建网络说明](https://docs.docker.com/reference/compose-file/build/#network)。
