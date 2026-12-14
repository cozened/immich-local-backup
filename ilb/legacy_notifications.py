# SPDX-License-Identifier: AGPL-3.0-only
"""Read-only recovery of the private pilot's retired notification outbox.

No host dispatch, installation, new event creation or acknowledgement API remains.
"""
import json
import re

from .storage import BackupError, safe_path

KINDS = {'verified', 'failed', 'interrupted', 'stopped', 'test', 'summary', 'summary_warning', 'activity'}


def pending(directory):
    root = safe_path(directory, 'unraid-outbox')
    for path in sorted(root.glob('*.json'))[:100]:
        if not re.fullmatch(r'[0-9a-f]{32}', path.stem):
            continue
        path = safe_path(root, path.name)
        event = json.loads(path.read_text())
        if event.get('kind') not in KINDS:
            raise BackupError('Invalid retired notification')
        yield path.stem, event
