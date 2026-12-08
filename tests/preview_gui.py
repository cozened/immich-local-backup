# SPDX-License-Identifier: AGPL-3.0-only
"""Disposable GUI preview. Uses synthetic media and refuses existing configuration."""
import os
from pathlib import Path

from ilb.runner import run
from ilb.storage import atomic_json
from ilb.web import make_server
from tests.test_mvp import FakeImmich


def main():
    if os.environ.get('ILB_PREVIEW_DISPOSABLE') != 'yes':
        raise SystemExit('Use only the dedicated disposable preview container')
    config, archive = Path('/config'), Path('/backups')
    if any(config.iterdir()) or any(archive.iterdir()):
        raise SystemExit('Preview requires empty disposable mounts')
    with FakeImmich() as source:
        (archive / '.immich-local-backup').write_text('preview-only')
        (config / 'keys').mkdir(mode=0o700)
        accounts = []
        for name in ('John Doe', 'Jane Doe'):
            key = config / f'keys/{name}.key'
            key.write_text('synthetic-key-' + str(len(accounts)))
            key.chmod(0o600)
            accounts.append({'name': name, 'url': source.url, 'key_file': f'keys/{name}.key'})
        atomic_json(config / 'settings.json', {
            'accounts': accounts, 'backup_root': str(archive), 'destination_id': 'preview-only',
            'minimum_free_bytes': 0, 'schedule_enabled': False, 'daily_at': '03:00',
            'timezone': 'Atlantic/Reykjavik', 'unraid': {'enabled': True}})
        run(config, '/usr/local/bin/immich-archiver')
        server = make_server(config, 'preview-only-password', ('0.0.0.0', 8080))
        try:
            server.serve_forever()
        finally:
            server.stop_backup()
            server.server_close()


if __name__ == '__main__':
    main()
