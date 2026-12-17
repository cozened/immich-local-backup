# SPDX-License-Identifier: AGPL-3.0-only
"""One durable recovery alert per failed/interrupted backup episode."""
import datetime as dt
import hashlib
import json
from zoneinfo import ZoneInfo

from .labels import valid_label
from .storage import BackupError


def record(db, config, run_id):
    """Called in the transaction committing a fully verified backup."""
    problems = []
    rows = db.execute("""SELECT finished,status FROM runs
        WHERE rowid < (SELECT rowid FROM runs WHERE id=?)
          AND finished IS NOT NULL AND status IN ('verified','failed','interrupted')
        ORDER BY rowid DESC""", (run_id,))
    for finished, status in rows:
        if status == 'verified':
            break
        problems.append(finished)
    if not problems:
        return False
    finished, raw = db.execute('SELECT finished,summary FROM runs WHERE id=?', (run_id,)).fetchone()
    fields = ('account', 'status', 'files', 'bytes', 'added_files', 'added_bytes')
    accounts = [{key: value for key, value in result.items() if key in fields} for result in json.loads(raw)]
    details = {'first_problem': problems[-1], 'last_problem': problems[0], 'problem_runs': len(problems),
               'recovered_at': finished, 'timezone': config.get('timezone', 'UTC'), 'accounts': accounts}
    db.execute('INSERT OR IGNORE INTO recoveries (run_id,details) VALUES (?,?)', (run_id, json.dumps(details)))
    return True


def message(data):
    def number(value):
        if type(value) is not int or not 0 <= value <= 2**63 - 1:
            raise BackupError('Invalid recovery counter')
        return value
    zone = ZoneInfo(data['timezone'])
    def date(value):
        parsed = dt.datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise BackupError('Invalid recovery timestamp')
        return parsed.astimezone(zone).strftime('%d %b %Y at %H:%M:%S %Z')
    lines = ['Backup recovered after failure.',
             'All enabled accounts in this run passed original-file verification.', '',
             'First failed or interrupted backup: ' + date(data['first_problem']),
             'Recovered: ' + date(data['recovered_at'])]
    count = number(data['problem_runs'])
    if count > 1:
        lines.extend(['Most recent failure or interruption: ' + date(data['last_problem']),
                      f'Failed or interrupted runs before recovery: {count}'])
    lines.append('')
    for item in data['accounts']:
        if not valid_label(item['account']) or item['status'] != 'verified':
            raise BackupError('Invalid recovery account')
        text = item['account'] + ': '
        if 'added_files' in item and 'added_bytes' in item:
            text += f"{number(item['added_files'])} new originals ({number(item['added_bytes']) / 1_000_000_000:.2f} GB)."
        else:
            text += 'New-original counts unavailable.'
        if 'files' in item and 'bytes' in item:
            text += f" {number(item['files'])} originals verified ({number(item['bytes']) / 1_000_000_000:.2f} GB)."
        lines.append(text)
    return '\n'.join(lines)


def deliver(directory, config, db, now):
    """Called under the reporting lock; reuse the normal email queue and receipts."""
    from .notify import send
    if not config.get('email', {}).get('enabled'):
        return
    rows = db.execute('SELECT run_id,details,attempted_at FROM recoveries WHERE queued_at IS NULL ORDER BY rowid').fetchall()
    for run_id, raw, attempted in rows:
        if attempted and now - dt.datetime.fromisoformat(attempted) < dt.timedelta(minutes=10):
            continue
        # Persist retry intent before queueing; a crash uses the same event ID.
        db.execute('UPDATE recoveries SET attempted_at=? WHERE run_id=?', (now.isoformat(), run_id))
        db.commit()
        try:
            body = message(json.loads(raw))
            ident = hashlib.sha256((run_id + '/recovered').encode()).hexdigest()[:32]
            result = send(config, directory, 'backup recovered', body, kind='recovered', run_id=run_id, event_id=ident)
        except Exception:
            result = 'Recovery email unavailable; check configuration storage'
        queued = now.isoformat() if result == 'sent' or result.startswith('queued for email') else None
        db.execute('UPDATE recoveries SET queued_at=? WHERE run_id=?', (queued, run_id))
        db.execute('UPDATE runs SET notification=? WHERE id=?', (result, run_id))
        db.commit()
