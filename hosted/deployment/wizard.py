"""Choose a usable site first. Keep the two loopback ports out of the normal flow."""
from __future__ import annotations

import ipaddress
import json
from pathlib import Path
from urllib.parse import urlsplit

from . import acme, environment
from .certificates import inspect_certificate, save_pair
from .config import (Cancelled, DeployError, LoopbackMismatch, ask, existing_file, host, origin, port,
                     read_settings, save_settings, selection, suggested_host)

METHODS = {'1': 'http', '2': 'tls', '3': 'dns'}
EXPLANATIONS = {'http': 'HTTP 验证，公网 TCP 80 需长期可达', 'tls': 'TLS 验证，验证和网页共用公网 TCP 443',
                'dns': 'DNS 验证，需域名解析授权，不用开放 80 和 443 进行验证'}
LAN = tuple(ipaddress.ip_network(value) for value in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))


def prompt(text, default, validate):
    def check(value):
        if value == '0':
            raise Cancelled('已返回，当前配置保持不变。')
        return validate(value)
    return ask(text, default, check)


def lan_address(value):
    try:
        address = ipaddress.IPv4Address(value)
        if any(address in network for network in LAN):
            return str(address)
    except ValueError:
        pass
    raise DeployError('请填写这台服务器的内网 IP，例如 192.168.1.20。')


def external(value):
    value = host(value)
    if value in ('localhost', '0.0.0.0') or value.startswith('127.') or '.' not in value:
        raise DeployError('请填写浏览器能访问的服务器 IP 或域名。仅本机使用请返回选择 1。')
    return value


def site(scheme, hostname, number):
    default = 443 if scheme == 'https' else 80
    return f'{scheme}://{hostname}' + ('' if number == default else f':{number}')


def pair(hosted, hostname):
    tls = hosted / 'tls'
    try:
        sources = json.loads((tls / 'sources.json').read_text())
    except (OSError, ValueError):
        sources = {}
    while True:
        cert = prompt('完整证书链 PEM 的绝对路径', sources.get('certificate'), existing_file)
        key = prompt('配套私钥 PEM 的绝对路径', sources.get('key'), existing_file)
        try:
            info = inspect_certificate(cert, hostname, key)
            print(f'证书有效期至 {info["expires"]}，剩余 {info["days"]} 天。续期由原签发工具负责。')
            return cert, key
        except DeployError as error:
            print(f'{error} 请重新选择文件，输入 0 返回。')


def validation(report, current=None):
    choices = report['ports']
    suggested = 'http' if choices[80] else 'tls' if choices[443] else 'dns'
    if current and (current == 'dns' or choices[80 if current == 'http' else 443]):
        suggested = current
    return suggested


def choose_method(report, method):
    for key, name in METHODS.items():
        print(f'{key}  {EXPLANATIONS[name]}')

    def validate(value):
        name = METHODS[selection(value, METHODS)]
        required = {'http': 80, 'tls': 443}.get(name)
        if required and not report['ports'][required]:
            raise DeployError(f'端口 {required} 当前不可用，请改选其他验证方式。')
        return name
    return ask('选择验证方式，输入 0 返回', next(k for k, v in METHODS.items() if v == method), validate)


class Ports:
    def __init__(self, available):
        self.available = available

    def choose(self, label, default, bind, service, used, *, manual=False, exact=None):
        def check(value):
            number = port(value)
            if exact and number != exact:
                raise DeployError(f'此验证方式必须使用公网端口 {exact}。请改用 HTTP 或 DNS 验证后再选择其他端口。')
            if number in used:
                raise DeployError('这个端口已经分配给另一项服务，请换一个。')
            if service != 'proxy':
                self.available(bind, number, service)
            return number
        if not manual:
            for number in (int(default), *range(int(default) + 1, min(int(default) + 12, 65536)), 19115, 19443):
                try:
                    check(str(number))
                except DeployError as error:
                    if exact:
                        raise
                    if number == int(default):
                        print(error)
                    continue
                if number != int(default):
                    print(f'{label} {default} 不可用，建议改用 {number}。')
                return number
        return prompt(label + '，输入 0 返回', str(default), check)


def configure(hosted, available, edit=None):
    hosted = Path(hosted)
    settings = hosted / '.env'
    previous = {}
    repair = False
    if settings.is_file():
        try:
            previous = read_settings(settings)
        except LoopbackMismatch as error:
            if edit:
                raise
            previous, repair = error.values, True
            print('旧版填写了外部网址，但服务只允许本机访问。请在这里重新选择访问范围，原端口会保留。')
        except DeployError as error:
            if edit:
                raise
            print(f'原设置需要修正。{error}')
    if edit and not previous:
        raise DeployError('请先运行 mediadock configure 完成首次设置。')
    old_mode = previous.get('MEDIADOCK_MODE')
    old = urlsplit(previous.get('MEDIADOCK_ORIGIN', ''))
    old_number = old.port or (443 if old.scheme == 'https' else 80)
    mode = old_mode
    hostname = old.hostname
    number = old_number
    bind = previous.get('MEDIADOCK_BIND', '127.0.0.1')
    method = previous.get('MEDIADOCK_ACME_METHOD')
    print('\nMediaDock 访问设置，输入 0 可取消。')
    if previous and not repair:
        print('当前地址  ' + old.geturl())
    report = environment.detect(available)
    ports = Ports(available)
    if edit is None:
        preferred = environment.show(report)
        print('\n1  我只有 IP，想先试用（本机、可信内网或临时对外开放）')
        print('2  我已经用宝塔、Nginx 或 Caddy 管理网站，沿用现有 HTTPS 入口')
        print('3  我有域名，想独立运行 HTTPS（自动申请或导入已有证书）')
        print('0  返回，不改设置')
        choice = ask('请选择最符合你的情况', {'local': '1', 'http': '1', 'proxy': '2', 'tls': '3', 'auto': '3'}.get(old_mode, preferred),
                     lambda v: selection(v, '123'))
        bind = '127.0.0.1'
        if choice == '1':
            mode = 'http'
            print('1  仅在服务器本机试用（远程请使用 SSH 转发）\n2  同一可信局域网内使用\n3  临时对外开放，账号和密码将明文传输')
            scope = ask('谁需要打开网页', '1', lambda v: selection(v, '123'))
            if scope == '1':
                hostname = bind
                print('仅监听本机，这个地址不能发给朋友。')
            elif scope == '2':
                def interface(value):
                    address = lan_address(value)
                    # Check that this IP belongs to this server before proposing ports.
                    from .config import check_port
                    try:
                        check_port(address, 0)
                    except DeployError as error:
                        raise DeployError('这台服务器无法监听这个地址，请核对本机内网 IP。') from error
                    return address
                hostname = bind = prompt('服务器在同一网络中的 IPv4', None, interface)
            else:
                bind = '0.0.0.0'
                hostname = prompt('外部浏览器使用的 IP 或域名，不含协议和端口',
                                  old.hostname if repair or (old_mode == 'http' and previous['MEDIADOCK_BIND'] == bind) else suggested_host(), external)
        elif choice == '2':
            mode = 'proxy'
            print('为该站点新增转发规则，保留已有网站。支持 https://域名:端口。')
            target = prompt('网站最终 HTTPS 地址', old.geturl() if old.scheme == 'https' else None,
                            lambda v: origin(v.rstrip('/'), 'https'))
            hostname, number = target.hostname, target.port or 443
        else:
            kind = ask('1  自动申请并续期    2  使用已有 PEM 证书（也支持带 IP 的证书）',
                       '2' if old_mode == 'tls' else '1', lambda v: selection(v, '12'))
            mode = 'auto' if kind == '1' else 'tls'
            hostname = prompt('公网域名，不含协议和端口' if mode == 'auto' else '证书覆盖的域名或 IP',
                              old.hostname if old.scheme == 'https' else None, acme.domain if mode == 'auto' else host)
            number = old_number if old_mode in ('auto', 'tls') else (443 if report['ports'][443] else 18443)
    elif edit == 'domain':
        if mode in ('local', 'http') and bind != '0.0.0.0':
            raise DeployError('本机和内网地址与监听网卡绑定，请用 mediadock configure 选择访问范围。')
        hostname = prompt('新域名或 IP，不含协议和端口', hostname,
                          acme.domain if mode == 'auto' else external if mode == 'http' else host)
        if mode == 'tls':
            inspect_certificate(hosted / 'tls/cert.pem', hostname, hosted / 'tls/key.pem')
    elif edit == 'certificate' and mode not in ('auto', 'tls'):
        raise DeployError('已有网站请在网站面板换证。切换到独立 HTTPS 请用 mediadock configure。')

    http = mode in ('local', 'http')
    service = {'local': 'mediadock', 'http': 'mediadock', 'auto': 'autohttps', 'tls': 'tls', 'proxy': 'proxy'}[mode]
    backend = int(previous.get('MEDIADOCK_HTTP_PORT', 18115))
    admin = int(previous.get('MEDIADOCK_ADMIN_PORT', 8090))
    if http:
        number = backend
    if mode == 'auto':
        acme.dns_hints(hostname)
        if not edit:
            method = validation(report, method)
        elif edit == 'certificate':
            method = choose_method(report, method)
        if method == 'tls':
            number = 443
    else:
        method = None

    def web_port(manual):
        excluded = {admin} | (set() if http else {backend})
        if method == 'http':
            excluded.add(80)
        return ports.choose('浏览器访问端口', number, bind if http else '0.0.0.0', service,
                            excluded, manual=manual, exact=443 if method == 'tls' else None)

    if edit == 'port' and method == 'tls':
        raise DeployError('当前 TLS 验证必须使用公网端口 443。请先运行 mediadock certificate 改用 HTTP 或 DNS 验证。')
    if edit == 'port' or (not edit and mode != 'proxy'):
        number = web_port(edit == 'port')
    if not edit:
        used = {number} | ({80} if method == 'http' else set())
        if not http:
            backend = ports.choose('内部应用端口', backend, '127.0.0.1', 'mediadock', used | {admin})
            used.add(backend)
        admin = ports.choose('账号管理端口', admin, '127.0.0.1', 'pocketbase', used)
    if edit == 'certificate' and number != old_number:
        raise DeployError('TLS 验证要求网页使用 443。请先单独更改端口，或改选其他验证方式。')

    while True:
        address = site('http' if http else 'https', hostname, number)
        print(f'\n预计访问地址  {address}')
        if method:
            print('由 Caddy 自动续期。' + EXPLANATIONS[method])
            if method == 'dns':
                print('没有 DNS 授权时可返回选择已有网站或导入证书。只换网页端口不能完成验证。')
        if mode == 'proxy':
            print(f'请在网站面板把该地址转发到 http://127.0.0.1:{backend}，并保留 Host 和 Origin。')
        if edit:
            print('只更改本次选择的项目，其他设置沿用原值。')
            break
        print('回车应用    P 改网页端口    A 高级设置（内部端口）' + ('    V 改验证方式' if method else '') + '    0 返回')
        action = ask('核对后选择', 'y', lambda v: selection(v.lower(), ('y', 'p', 'a', 'v') if method else ('y', 'p', 'a')))
        if action == 'y':
            break
        if action == 'p':
            if method == 'tls':
                print('TLS 验证必须使用公网端口 443。先按 V 选择 HTTP 或 DNS 验证才能换端口。')
            else:
                number = web_port(True)
        if action == 'v':
            method = choose_method(report, method)
            if method == 'tls':
                number = 443
            number = web_port(False)
        if action == 'a':
            used = {number} | ({80} if method == 'http' else set())
            if not http:
                backend = ports.choose('内部应用端口', backend, '127.0.0.1', 'mediadock', used | {admin}, manual=True)
                used.add(backend)
            admin = ports.choose('账号管理端口（仅本机）', admin, '127.0.0.1', 'pocketbase', used, manual=True)
    if http and not ipaddress.ip_address(bind).is_loopback and (not edit or edit == 'domain'):
        print('HTTP 会明文传输账号、密码和会话。请限制来源，正式使用建议选择 HTTPS。')
        ask('确认开放时输入 HTTP，输入 0 返回', validate=lambda v: selection(v, ('HTTP',)))
    values = dict(MEDIADOCK_MODE=mode, MEDIADOCK_ORIGIN=address,
                  MEDIADOCK_HTTP_PORT=str(number if http else backend), MEDIADOCK_ADMIN_PORT=str(admin),
                  MEDIADOCK_TLS_PORT=str(number) if mode in ('auto', 'tls') else previous.get('MEDIADOCK_TLS_PORT', '18443'),
                  MEDIADOCK_BIND=bind, MEDIADOCK_ALLOW_HTTP='1' if mode == 'http' else '0')
    if mode == 'tls' and edit not in ('domain', 'port'):
        cert, key = pair(hosted, hostname)
        save_pair(hosted / 'tls', cert, key)
    if method:
        provider, credentials = 'none', None
        if method == 'dns':
            provider = previous.get('MEDIADOCK_ACME_PROVIDER')
            if edit not in ('port', 'domain'):
                provider, credentials = acme.choose_provider(hosted, provider, replace=edit == 'certificate')
        values.update(MEDIADOCK_ACME_METHOD=method, MEDIADOCK_ACME_PROVIDER=provider)
        acme.save_automatic(hosted, values, credentials)
    save_settings(settings, values)
    print('已保存待应用配置。服务器检查通过后再确认访问。')
    return values
