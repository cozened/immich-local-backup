# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic container email settings and durable queue inspection."""
import json
from pathlib import Path
from unittest.mock import patch

from ilb.email_queue import drain


def settings():
    return {'enabled': True, 'managed': True, 'provider': 'smtp', 'from': 'backup@example.com',
            'to': 'owner@example.com', 'host': 'smtp.example.com', 'port': 587, 'security': 'starttls'}


def pending(directory):
    return [(p.stem, json.loads(p.read_text())) for p in sorted((Path(directory) / 'email-outbox').glob('*.json'))]


def accept(directory):
    with patch('ilb.notify.transport', return_value='sent'):
        drain(directory)
