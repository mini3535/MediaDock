"""Host-side maintenance. The web app gets only a read-only, non-secret summary."""
from __future__ import annotations

import datetime
from email.message import EmailMessage
import getpass
import http.client
import json
import os
from pathlib import Path
import re
import smtplib
import socket
import ssl
import subprocess
import sys
import time
from urllib.parse import urlsplit

from .certificates import replace_file
from .config import DeployError, ask, host, port, selection

OWNERS = {'auto': 'MediaDock 内置 Caddy', 'tls': '管理员或外部签发工具', 'proxy': '原网站管理工具',
          'http': '未启用 HTTPS', 'local': '未启用 HTTPS'}
ADVICE = {'auto': '检查域名解析、验证端口或 DNS 授权，并用 mediadock logs 查看续期记录。',
          'tls': '检查原证书链、域名和私钥，续期后运行 mediadock cert-sync。',
          'proxy': '请在原网站面板检查证书、转发规则和到期时间，再运行 mediadock proxy-check。'}
CHECK_ERRORS = (DeployError, OSError, ValueError, http.client.HTTPException, subprocess.TimeoutExpired)


def archives(deployment):
    return sorted((p for p in (deployment.root / 'backups').glob('pocketbase-*.tar.gz')
                   if p.is_file() and not p.is_symlink() and re.fullmatch(r'pocketbase-\d{8}T\d{6}Z-\d+\.tar\.gz', p.name)),
                  key=lambda p: p.stat().st_mtime, reverse=True)


def public_directory(deployment):
    path = deployment.hosted / 'state/dashboard'
    path.mkdir(parents=True, mode=0o755, exist_ok=True)
    path.chmod(0o755)
    return path


def read_json(path):
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def publish(deployment, certificate=None):
    # Never expose SMTP settings, raw Docker logs, file paths, keys or backups.
    target = public_directory(deployment) / 'status.json'
    old = read_json(target)
    origin = deployment.values['MEDIADOCK_ORIGIN']
    mode = deployment.values['MEDIADOCK_MODE']
    if certificate is None and old.get('origin') == origin and old.get('mode') == mode:
        certificate = old.get('certificate')
    if not certificate:
        certificate = {'manager': OWNERS[mode], 'status': 'pending' if mode in ADVICE else 'off'}
    result = {'origin': origin, 'mode': mode, 'certificate': certificate,
              'backups': [{'name': p.name, 'time': int(p.stat().st_mtime), 'size': p.stat().st_size}
                          for p in archives(deployment)[:10]],
              'can_restore': (deployment.hosted / 'state/configuration/previous/.env').is_file(),
              'notifications': (deployment.hosted / 'state/mail.json').is_file()}
    replace_file(target, json.dumps(result).encode())
    target.chmod(0o644)


def live_certificate(deployment):
    values = deployment.values
    mode = values['MEDIADOCK_MODE']
    url = urlsplit(values['MEDIADOCK_ORIGIN'])
    if mode not in ADVICE:
        return {'status': 'off', 'advice': '当前连接使用 HTTP，分享账号前建议启用 HTTPS。'}
    address = url.hostname if mode == 'proxy' else '127.0.0.1'
    context = ssl.create_default_context(cafile=str(deployment.hosted / 'tls/cert.pem') if mode == 'tls' else None)
    with socket.create_connection((address, url.port or 443), timeout=8) as connection:
        with context.wrap_socket(connection, server_hostname=url.hostname) as secured:
            certificate = secured.getpeercert()
    ending = int(ssl.cert_time_to_seconds(certificate['notAfter']))
    days = max(0, int((ending - time.time()) // 86400))
    issuer = dict(field for group in certificate.get('issuer', ()) for field in group)
    return {'expires_at': ending, 'days': days, 'issuer': issuer.get('commonName', issuer.get('organizationName', '未知'))[:180],
            'status': 'expiring' if days <= 30 else 'ok', 'advice': ADVICE[mode] if days <= 30 else ''}


def renewal_error(deployment):
    # Only look at structured Caddy events. Do not forward messages to the web or mail.
    logs = deployment.compose('logs', '--no-color', '--no-log-prefix', '--since', '2h', '--tail', '500', 'autohttps',
                              capture=True, check=False, timeout=15, stderr=subprocess.DEVNULL)
    if logs.returncode:
        raise DeployError('无法读取自动续期记录。')
    failed = False
    for line in logs.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get('logger') not in ('tls.renew', 'tls.obtain', 'tls.maintenance'):
            continue
        if event.get('level') == 'error':
            failed = True
        elif 'successfully' in str(event.get('msg', '')):
            failed = False
    return failed


def send(config, subject, message):
    mail = EmailMessage()
    mail['Subject'], mail['From'], mail['To'] = 'MediaDock · ' + subject, config['sender'], config['recipient']
    mail.set_content(message)
    context = ssl.create_default_context()
    address = config['host'], config['port']
    connection = (smtplib.SMTP_SSL(*address, timeout=12, context=context) if config['ssl'] else
                  smtplib.SMTP(*address, timeout=12))
    with connection as client:
        if not config['ssl']:
            client.starttls(context=context)
        client.login(config['login'], config['password'])
        client.send_message(mail)


def configure_mail(deployment, *, test=False):
    path = deployment.hosted / 'state/mail.json'
    config = read_json(path)
    if test and not config:
        raise DeployError('尚未配置通知，请运行 mediadock notify。')
    if not test:
        if not sys.stdin.isatty():
            raise DeployError('请在服务器交互终端配置邮件提醒。')
        action = ask('1 设置并发送测试邮件    2 关闭邮件提醒    0 返回', '1', lambda v: selection(v, ('1', '2')))
        if action == '2':
            path.unlink(missing_ok=True)
            publish(deployment)
            print('邮件提醒已关闭，证书续期保持原设置。')
            return

        def address(value):
            if not re.fullmatch(r'[^\s@<>;,]+@[^\s@<>;,]+\.[^\s@<>;,]+', value) or len(value) > 254:
                raise DeployError('请填写一个完整的邮箱地址。')
            return value
        server = ask('发件服务器（SMTP）', config.get('host'), host)
        secure = ask('1 SSL 连接    2 STARTTLS 加密', '1', lambda v: selection(v, ('1', '2'))) == '1'
        number = ask('邮件服务器端口', 465 if secure else 587, port)
        sender = ask('发件邮箱', config.get('sender'), address)
        login = ask('SMTP 登录名', sender)
        recipient = ask('接收提醒的管理员邮箱', config.get('recipient'), address)
        password = getpass.getpass('SMTP 授权码或密码（隐藏输入）  ')
        if not password:
            raise DeployError('授权码不能为空，原设置保持不变。')
        config = dict(host=server, port=number, ssl=secure, sender=sender, login=login, recipient=recipient, password=password)
    try:
        send(config, '测试提醒', '服务器已成功连接邮件服务。站点 ' + deployment.values['MEDIADOCK_ORIGIN'])
    except (OSError, ValueError, KeyError, smtplib.SMTPException) as error:
        raise DeployError('测试邮件发送失败，请检查 SMTP 地址、加密方式和授权码，原设置保持不变。') from error
    if not test:
        replace_file(path, json.dumps(config).encode())
        (path.parent / 'alerts.json').unlink(missing_ok=True)
        publish(deployment)
    print('测试邮件已提交，请检查收件箱。运行 mediadock cert-watch 开启每小时检查。')


def notify(deployment, report):
    state = deployment.hosted / 'state'
    path = state / 'alerts.json'
    previous = read_json(path)
    url = deployment.values['MEDIADOCK_ORIGIN']
    if previous.get('url') != url:
        previous = {}
    failures = previous.get('failures', 0) + 1 if report['status'] == 'error' else 0
    report['failures'] = failures
    threshold = next((n for n in (1, 3, 7, 14, 30) if report.get('days', 999) <= n), None)
    key, subject = '', ''
    if failures >= 2:
        key, subject = 'failure', '证书或网页连续检查失败'
    elif failures:
        key = previous.get('sent', '')
    elif threshold:
        key, subject = f"{report['expires_at']}-{threshold}", f"证书约剩 {report['days']} 天"
    elif previous.get('sent') and report['status'] == 'ok':
        subject = '证书和网页已恢复正常'
    settings = read_json(state / 'mail.json')
    last = previous.get('sent', '')
    if settings and key != last and subject:
        try:
            send(settings, subject, f"{url}\n{subject}\n续期负责人  {report['manager']}\n{report.get('advice', '')}")
            last = key
        except (OSError, ValueError, KeyError, smtplib.SMTPException):
            report['notification_failed'] = True
            print('邮件发送失败，下次检查将重试。运行 mediadock notify-test 检查收件配置。')
    replace_file(path, json.dumps({'url': url, 'failures': failures, 'sent': last}).encode())


def check(deployment, *, scheduled=False, sync_failed=False):
    mode = deployment.values['MEDIADOCK_MODE']
    report = {'manager': OWNERS[mode], 'checked': int(time.time())}
    try:
        report.update(live_certificate(deployment))
        if scheduled and mode in ADVICE:
            if mode == 'proxy':
                deployment.proxy_check()
            else:
                deployment.verify_local()
            if sync_failed or (mode == 'auto' and renewal_error(deployment)):
                raise DeployError('证书续期或同步失败。')
    except CHECK_ERRORS:
        report.update(status='error', advice=ADVICE.get(mode, '请检查站点设置。'))
        old = read_json(public_directory(deployment) / 'status.json')
        if old.get('origin') == deployment.values['MEDIADOCK_ORIGIN'] and old.get('mode') == mode:
            last = old.get('certificate', {})
            if last.get('expires_at') and not report.get('expires_at'):
                report.update(issuer=last.get('issuer', '未知'), expires_at=last['expires_at'],
                              days=max(0, int((last['expires_at'] - time.time()) // 86400)), last_known=True)
    if scheduled:
        notify(deployment, report)
    publish(deployment, report)
    print('证书管理  ' + OWNERS[mode])
    if report.get('expires_at'):
        day = datetime.datetime.fromtimestamp(report['expires_at'], datetime.timezone.utc).strftime('%Y-%m-%d UTC')
        print(('上次记录  ' if report.get('last_known') else '签发机构  ') + f"{report['issuer']}，到期 {day}，剩余 {report['days']} 天。")
    if report['status'] == 'error':
        print('本次检查失败。')
    if report.get('advice'):
        print(report['advice'])
    return report
