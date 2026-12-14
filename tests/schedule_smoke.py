# SPDX-License-Identifier: AGPL-3.0-only
"""Real-clock scheduler check; run only inside a disposable, network-none container."""
import contextlib
import datetime as dt
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from ilb.runner import database
from ilb.storage import atomic_json
from tests.email_fixture import pending, settings as email_settings
from tests.test_mvp import FakeImmich


def main():
    if os.environ.get('ILB_SCHEDULE_SMOKE_DISPOSABLE') != 'yes':
        raise SystemExit('Run only in the dedicated disposable container with no host network or runtime mounts')
    with tempfile.TemporaryDirectory() as temp, FakeImmich() as source:
        root = Path(temp)
        config, archive = root / 'config', root / 'archive'
        config.mkdir(mode=0o700)
        archive.mkdir()
        (archive / '.immich-local-backup').write_text('schedule-smoke')
        key = config / 'key'
        key.write_text('synthetic-private-key')
        key.chmod(0o600)
        atomic_json(config / 'dashboard-auth.json', {'username': 'admin', 'password': 'synthetic-password'})
        now = dt.datetime.now(dt.timezone.utc)
        target = now.replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
        earlier = (now - dt.timedelta(hours=1)).isoformat()
        settings = {
            'accounts': [{'name': 'John Doe', 'url': source.url, 'key_file': 'key'}],
            'backup_root': str(archive), 'destination_id': 'schedule-smoke', 'minimum_free_bytes': 0,
            'schedule_enabled': True, 'daily_at': target.strftime('%H:%M'), 'timezone': 'Atlantic/Reykjavik',
            'email': email_settings(), 'notify_success': True}
        if os.environ.get('ILB_SCHEDULE_SMOKE_WEEKLY') == 'yes':
            settings.update(schedule_frequency='weekly', schedule_days=[target.weekday()])
        atomic_json(config / 'settings.json', settings)
        with contextlib.closing(database(config)) as db:
            db.execute('INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?)', ('earlier', earlier, earlier, 'verified', '[]', 'disabled'))
            db.commit()
        print('Waiting for the next real clock minute plus the scheduler poll; earlier history is already present.', flush=True)
        with (root / 'service.log').open('w+') as log:
            service = subprocess.Popen([sys.executable, '-m', 'ilb', '--config', str(config), 'serve'], stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 120
                while time.monotonic() < deadline:
                    if service.poll() is not None:
                        raise AssertionError('Service exited before its scheduled run')
                    with contextlib.closing(database(config)) as db:
                        rows = db.execute("SELECT id,started,status FROM runs WHERE id != 'earlier'").fetchall()
                    if rows:
                        assert len(rows) == 1, 'Schedule repeated the occurrence'
                        assert dt.datetime.fromisoformat(rows[0][1]) >= target, 'Backup started before the chosen time'
                        if rows[0][2] != 'running':
                            assert rows[0][2] == 'verified', rows
                            originals = [p for p in (archive / 'John Doe').rglob('*') if p.is_file() and p.suffix in ('.png', '.mov')]
                            assert len(originals) == 3, originals
                            events = list(pending(config))
                            if not events:
                                # Terminal history is committed before notification queuing.
                                time.sleep(0.5)
                                continue
                            assert len(events) == 1 and events[0][1]['kind'] == 'verified'
                            assert events[0][1]['run_id'] == rows[0][0]
                            print('Actual service started automatically, downloaded and verified three synthetic originals, and queued its linked success notification.', flush=True)
                            return
                    time.sleep(0.5)
                raise AssertionError('Automatic backup did not finish within the test deadline')
            finally:
                service.terminate()
                try:
                    service.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    service.kill()
                    service.wait()


if __name__ == '__main__':
    main()
