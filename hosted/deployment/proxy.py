"""Generate examples for an existing reverse proxy without editing its configuration."""
from pathlib import Path
from urllib.parse import urlsplit


def generate(hosted, values):
    directory = Path(hosted) / 'proxy'
    directory.mkdir(mode=0o700, exist_ok=True)
    target = urlsplit(values['MEDIADOCK_ORIGIN'])
    number = target.port or 443
    backend = '127.0.0.1:' + values['MEDIADOCK_HTTP_PORT']
    nginx = f'''# Add a new site to the existing Nginx configuration, then run nginx -t.
# Replace both certificate paths with the files managed by your reverse proxy.
server {{
    listen {number} ssl;
    server_name {target.hostname};
    ssl_certificate /REPLACE/fullchain.pem;
    ssl_certificate_key /REPLACE/privkey.pem;
    location / {{
        proxy_pass http://{backend};
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_read_timeout 300s;
    }}
}}
'''
    caddy = f'''# Add this site to your existing Caddy configuration and validate before reload.
# Your existing Caddy manages certificates. Its ACME validation must remain available.
{values['MEDIADOCK_ORIGIN']} {{
    reverse_proxy {backend}
}}
'''
    for name, text in (('nginx.conf.example', nginx), ('Caddyfile.example', caddy),
                       ('nginx.docker.conf.example', nginx.replace(backend, 'mediadock:18115')),
                       ('Caddyfile.docker.example', caddy.replace(backend, 'mediadock:18115'))):
        (directory / name).write_text(text)
        (directory / name).chmod(0o600)
    guide = f'''MediaDock 反向代理配置说明

浏览器最终访问地址  {values['MEDIADOCK_ORIGIN']}
宿主机反代目标  http://{backend}
外部 HTTPS 端口  {number}
应用后端和 PocketBase 后台仅绑定本机，不需要对公网放行。

Nginx 请参考 nginx.conf.example，修改证书路径后先运行 nginx -t，再自行重载。
Caddy 请参考 Caddyfile.example，添加到现有配置后先验证，再重载。
本工具没有修改任何现有反代配置，也不会停止已有服务。

宝塔面板可按以下步骤操作。
1. 网站中为该域名新增站点。已有站点时使用对应站点。
2. 在 SSL 中配置覆盖该域名的有效证书，并使用上面的外部 HTTPS 端口。
3. 在反向代理中新增代理，目标填写 http://{backend}。
4. 发送域名填写 $http_host，保留完整 Host（包括自定义端口）和 Origin 请求头。
5. 保存后运行 mediadock proxy-check，验证站点是否已转发到 MediaDock。

反代本身运行在 Docker 时，127.0.0.1 指向该反代容器自身。
请将该反代容器接入 mediadock-hosted_default 网络，使用 mediadock:18115 作为目标。
参考 nginx.docker.conf.example 或 Caddyfile.docker.example。
例如 docker network connect mediadock-hosted_default YOUR_PROXY_CONTAINER。
这里不会自动连接或修改外部容器，请按你的容器编排方式持久化网络配置。

完成后运行 mediadock proxy-check。公网连通性仍需在自己的浏览器确认。
'''
    (directory / 'README.txt').write_text(guide)
    return directory
