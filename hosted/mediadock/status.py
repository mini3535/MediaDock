"""Read-only administrator view. No Docker socket or access to host backups."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import time


def overview(data, origin, entries, started, path=Path('/run/mediadock/status.json')):
    volume = shutil.disk_usage(data)
    result = {'started': started, 'free': volume.free, 'total': volume.total,
              'running': sum(job.status == 'running' for job in entries.values()),
              'cached': sum(job.size for job in entries.values() if job.status == 'ready'),
              'backups': [], 'certificate': {'status': 'pending'}, 'can_restore': False,
              'notifications': False, 'mode': 'unknown'}
    try:
        status = json.loads(path.read_text())
        if status['origin'] != origin:
            return result
        cert = status['certificate']
        if cert.get('expires_at'):
            cert['days'] = max(0, int((cert['expires_at'] - time.time()) // 86400))
        result['certificate'] = {key: cert[key] for key in ('manager', 'checked', 'days', 'issuer', 'expires_at', 'status',
                                  'advice', 'notification_failed', 'last_known', 'failures') if key in cert}
        result.update({k: status[k] for k in ('can_restore', 'notifications', 'mode')})
        result['backups'] = [{k: row[k] for k in ('name', 'time', 'size')} for row in status['backups'][:10]]
    except (ValueError, KeyError, AttributeError, TypeError, OSError):
        pass
    return result
