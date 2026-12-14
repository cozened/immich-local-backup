# SPDX-License-Identifier: AGPL-3.0-only
"""Durable in-container email delivery; worker locking never blocks backup controls."""
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import uuid
import time
from pathlib import Path

from .storage import BackupError, atomic_json, safe_path


def receipt(directory, ident):
    from .runner import database
    with contextlib.closing(database(directory)) as db:
        db.execute('CREATE TABLE IF NOT EXISTS email_receipts (id TEXT PRIMARY KEY, provider TEXT, accepted_at TEXT)')
        return db.execute('SELECT provider,accepted_at FROM email_receipts WHERE id=?', (ident,)).fetchone()


def enqueue(directory, subject, body, kind, run_id=None, event_id=None):
    ident = event_id or (hashlib.sha256((run_id + '/' + kind).encode()).hexdigest()[:32] if run_id else uuid.uuid4().hex)
    if len(ident) != 32 or any(c not in '0123456789abcdef' for c in ident):
        raise BackupError('Invalid email event ID')
    if not isinstance(subject, str) or any(c in subject for c in '\r\n\x00') or not isinstance(body, str) or len(body.encode()) > 8_000_000:
        raise BackupError('Invalid email notification')
    path = safe_path(directory, f'email-outbox/{ident}.json')
    if not receipt(directory, ident) and not path.exists():
        atomic_json(path, {'subject': subject, 'body': body, 'kind': kind, 'run_id': run_id,
                          'created_at': dt.datetime.now(dt.timezone.utc).isoformat(), 'attempts': 0})
    return ident


def status(directory, ident):
    if receipt(directory, ident):
        return 'sent'
    return 'queued for email (delivery not confirmed)'


def describe(directory, ident):
    accepted = receipt(directory, ident)
    if accepted:
        return f'accepted by {accepted[0]} (email receipt not confirmed)'
    path = safe_path(directory, f'email-outbox/{ident}.json')
    try:
        value = json.loads(path.read_text())
        return 'queued for email; ' + value.get('last_error', 'waiting for delivery')
    except FileNotFoundError:
        # A worker can acknowledge and unlink this message during a page render.
        accepted = receipt(directory, ident)
        return f'accepted by {accepted[0]} (email receipt not confirmed)' if accepted else None


def _migrate(directory):
    from .unraid import pending
    from .reporting import message
    from .runner import database
    for ident, event in pending(directory):
        kind = event['kind']
        if kind in ('summary', 'summary_warning', 'activity'):
            body = message(kind, event['details'], bounded=False)
        else:
            body = {'verified': 'Backup completed and original-file integrity checks passed.',
                    'failed': 'Backup failed. Check the local backup history for details.',
                    'interrupted': 'An unfinished backup was detected. Check local backup history.',
                    'stopped': 'Backup stopped by request; downloaded originals retained.',
                    'test': 'This is a migrated test notification; no backup was performed.'}[kind]
        enqueue(directory, 'backup ' + kind.replace('_', ' '), body, kind, event.get('run_id'), ident)
        # Persist the replacement first; retrying a crash uses the same event ID.
        if event.get('run_id'):
            with contextlib.closing(database(directory)) as db:
                db.execute('UPDATE runs SET notification=? WHERE id=?', ('queued for email (delivery not confirmed)', event['run_id']))
                db.commit()
        safe_path(directory, f'unraid-outbox/{ident}.json').unlink(missing_ok=True)


def drain(directory, now=None):
    from .runner import database, load_config
    from .notify import transport
    from .email_settings import fingerprint
    now = now or dt.datetime.now(dt.timezone.utc)
    handle = open(safe_path(directory, 'email-worker.lock'), 'a')
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return
    with handle:
        config = load_config(directory)
        settings = config.get('email', {})
        if config.get('unraid', {}).get('enabled') or not settings.get('enabled') or not settings.get('managed'):
            return
        _migrate(directory)
        active_fingerprint = fingerprint(directory, settings)
        deadline = time.monotonic() + 25
        for path in sorted(safe_path(directory, 'email-outbox').glob('*.json'))[:100]:
            if time.monotonic() >= deadline:
                break
            path = safe_path(directory, 'email-outbox/' + path.name)
            ident = path.stem
            event = json.loads(path.read_text())
            if receipt(directory, ident):
                path.unlink()
                continue
            if event.get('settings_fingerprint') == active_fingerprint and event.get('next_attempt') and dt.datetime.fromisoformat(event['next_attempt']) > now:
                continue
            # Save retry intent before I/O, including a crash during network delivery.
            event['settings_fingerprint'] = active_fingerprint
            event['attempts'] += 1
            delay = min(3600, 60 * 2 ** min(event['attempts'], 6))
            event['next_attempt'] = (now + dt.timedelta(seconds=delay)).isoformat()
            atomic_json(path, event)
            result = transport(settings, directory, event['subject'], event['body'], ident)
            if result == 'sent':
                provider = settings.get('provider', 'smtp')
                with contextlib.closing(database(directory)) as db:
                    db.execute('CREATE TABLE IF NOT EXISTS email_receipts (id TEXT PRIMARY KEY, provider TEXT, accepted_at TEXT)')
                    db.execute('INSERT OR IGNORE INTO email_receipts VALUES (?,?,?)', (ident, provider, now.isoformat()))
                    if event.get('run_id'):
                        db.execute('UPDATE runs SET notification=? WHERE id=?', (f'accepted by {provider} (email receipt not confirmed)', event['run_id']))
                    db.commit()
                path.unlink()
            else:
                event['last_error'] = result
                atomic_json(path, event)
                # Avoid flooding a failing provider or repeating a bad credential for every queued message.
                break


def serve(directory, stop):
    while not stop.is_set():
        if (Path(directory) / 'settings.json').exists():
            try:
                drain(directory)
            except Exception:
                print('{"notification_error":"Email delivery worker failed; inspect email settings and configuration storage"}', flush=True)
        stop.wait(30)
