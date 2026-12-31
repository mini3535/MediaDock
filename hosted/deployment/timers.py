"""Optional systemd timer for certificates renewed by the user's ACME client."""
import json
from pathlib import Path

from .config import DeployError

MARKER = '# Managed by MediaDock certificate sync\n'


def units(hosted):
    script = str(Path(hosted).resolve() / 'manage.sh')
    if any(ord(char) < 32 or ord(char) == 127 for char in script):
        raise DeployError('systemd 脚本路径不能包含控制字符。')
    # systemd expands percent specifiers and environment variables in ExecStart.
    quoted = json.dumps(script.replace('%', '%%').replace('$', '$$'), ensure_ascii=False)
    return {
        'mediadock-cert-sync.service': MARKER + f'''[Unit]
Description=Check MediaDock HTTPS and synchronize renewed certificates
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
UMask=0077
ExecStart=/bin/sh {quoted} cert-check
''',
        'mediadock-cert-sync.timer': MARKER + '''[Unit]
Description=Check for renewed MediaDock TLS certificates hourly

[Timer]
OnBootSec=5min
OnUnitActiveSec=1h
RandomizedDelaySec=5min
Unit=mediadock-cert-sync.service

[Install]
WantedBy=timers.target
'''}
