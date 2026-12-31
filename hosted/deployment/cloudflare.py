"""Cloudflare's documented token templates and HTTPS proxy ports."""
import json
from urllib.parse import urlencode


# https://developers.cloudflare.com/fundamentals/reference/network-ports/
HTTPS_PORTS = (443, 8443, 2053, 2083, 2087, 2096)


def token_url(hostname=None):
    # Account templates leave resource selection in the dashboard. Never guess
    # the user's account or request token-management permissions.
    # https://developers.cloudflare.com/fundamentals/api/how-to/account-owned-token-template/
    permissions = [{'key': 'zone', 'type': 'read'}, {'key': 'dns', 'type': 'edit'}]
    return 'https://dash.cloudflare.com/?' + urlencode({
        'to': '/:account/api-tokens',
        'permissionGroupKeys': json.dumps(permissions, separators=(',', ':')),
        'name': 'MediaDock HTTPS' + (' ' + hostname if hostname else ''),
    })


def authorization_help(hostname=None):
    print('打开下方 Cloudflare 官方链接，已预填证书验证所需权限。')
    print(token_url(hostname))
    print('选择自己的账号，将区域资源限定为' + (f' {hostname} 所属域名' if hostname else '需要签发证书的域名') + '。')
    print('确认权限为 Zone Read 和 DNS Edit，创建令牌后复制到下面。续期会复用授权。')
    print('没有令牌可直接回车返回，选择免密钥方式。')


def port_hint(number):
    if number not in HTTPS_PORTS:
        print(f'端口 {number} 可用于直连服务器。若开启 Cloudflare 橙云代理，请选择 8443 等兼容端口，或设为“仅 DNS”。')
