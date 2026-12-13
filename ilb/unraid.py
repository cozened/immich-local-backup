# SPDX-License-Identifier: AGPL-3.0-only
"""A data-only notification outbox consumed by the optional Unraid host helper."""
import contextlib
import base64
import datetime as dt
import json
import re
import uuid
from pathlib import Path

from .storage import BackupError, atomic_json, safe_path

KINDS = {"verified", "failed", "interrupted", "stopped", "test", "summary", "summary_warning", "activity"}


def queue(config_dir, kind, run_id=None, *, details=None, event_id=None):
    if kind not in KINDS:
        raise BackupError("Invalid notification kind")
    if kind in {"summary", "summary_warning", "activity"}:
        from .reporting import message
        message(kind, details)
    ident = event_id or uuid.uuid4().hex
    if not re.fullmatch(r"[0-9a-f]{32}", ident):
        raise BackupError("Invalid notification ID")
    if event_id and acknowledged(config_dir, ident):
        return "handed to Unraid (email receipt not confirmed)"
    atomic_json(safe_path(config_dir, f"unraid-outbox/{ident}.json"), {
        "kind": kind, "run_id": run_id, "details": details,
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat()})
    return "queued for Unraid (delivery not confirmed)"


def pending(config_dir):
    root = safe_path(config_dir, "unraid-outbox")
    if not root.exists():
        return
    for path in sorted(root.glob("*.json"))[:100]:
        if not re.fullmatch(r"[0-9a-f]{32}", path.stem):
            continue
        path = safe_path(root, path.name)
        event = json.loads(path.read_text())
        if event.get("kind") not in KINDS:
            raise BackupError("Invalid queued notification")
        yield path.stem, event


def acknowledge(config_dir, ident):
    if not re.fullmatch(r"[0-9a-f]{32}", ident):
        raise BackupError("Invalid notification ID")
    path = safe_path(config_dir, f"unraid-outbox/{ident}.json")
    if not path.exists():
        return None
    event = json.loads(path.read_text())
    if event['kind'] in {'summary', 'summary_warning', 'activity'}:
        from .runner import database
        with contextlib.closing(database(config_dir)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS notification_receipts (id TEXT PRIMARY KEY, handed_at TEXT)')
            db.execute('INSERT OR IGNORE INTO notification_receipts VALUES (?,?)', (ident, dt.datetime.now(dt.timezone.utc).isoformat()))
            db.commit()
    path.unlink()
    return event.get("run_id")


def encoded_message(config_dir, ident):
    if not re.fullmatch(r"[0-9a-f]{32}", ident):
        raise BackupError("Invalid notification ID")
    event = json.loads(safe_path(config_dir, f"unraid-outbox/{ident}.json").read_text())
    from .reporting import message
    return base64.b64encode(message(event['kind'], event['details']).encode('ascii')).decode('ascii')


def acknowledged(config_dir, ident):
    from .runner import database
    with contextlib.closing(database(config_dir)) as db:
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='notification_receipts'").fetchone()
        return bool(exists and db.execute('SELECT 1 FROM notification_receipts WHERE id=?', (ident,)).fetchone())
