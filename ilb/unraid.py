# SPDX-License-Identifier: AGPL-3.0-only
"""A data-only notification outbox consumed by the optional Unraid host helper."""
import datetime as dt
import json
import re
import uuid
from pathlib import Path

from .storage import BackupError, atomic_json, safe_path

KINDS = {"verified", "failed", "interrupted", "stopped", "test"}


def queue(config_dir, kind, run_id=None):
    if kind not in KINDS:
        raise BackupError("Invalid notification kind")
    ident = uuid.uuid4().hex
    atomic_json(safe_path(config_dir, f"unraid-outbox/{ident}.json"), {
        "kind": kind, "run_id": run_id,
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
    path.unlink()
    return event.get("run_id")
