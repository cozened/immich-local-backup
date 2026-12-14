# SPDX-License-Identifier: AGPL-3.0-only
"""Calendar summaries and quiet-library warnings, independent of backup integrity."""
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import re
from zoneinfo import ZoneInfo

from .labels import valid_label
from .storage import BackupError, atomic_json, safe_path

# Applied only when creating settings; never merge into an existing installation.
INITIAL_SETTINGS = {'notification_mode': 'monthly', 'no_new_media_days': 30,
                    'summary_at': '09:00', 'summary_weekday': 0}

MODES = {'every_success': 'Every successful backup', 'issues_only': 'Issues only',
         'weekly': 'Weekly summary', 'monthly': 'Monthly summary'}


def mode(config):
    if 'notification_mode' in config:
        return config['notification_mode']
    enabled = config.get('notify_success', config.get('unraid', {}).get('notify_success', bool(config.get('unraid', {}).get('enabled'))))
    return 'every_success' if enabled else 'issues_only'


def enabled(config):
    return bool(config.get('unraid', {}).get('enabled') or config.get('email', {}).get('enabled'))


def threshold(config, account):
    return account.get('no_new_media_days', config.get('no_new_media_days', 0))


def validate(config):
    if mode(config) not in MODES:
        raise BackupError('Choose a valid notification frequency')
    if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', str(config.get('summary_at', '09:00'))):
        raise BackupError('Choose a valid summary time (HH:MM)')
    weekday = config.get('summary_weekday', 0)
    if type(weekday) is not int or not 0 <= weekday <= 6:
        raise BackupError('Choose a valid summary weekday')
    for value in [config.get('no_new_media_days', 0), *(a.get('no_new_media_days', 0) for a in config['accounts'])]:
        if type(value) is not int or not 0 <= value <= 3650:
            raise BackupError('No-new-media warnings must be off or between 1 and 3650 days')
    extended = mode(config) in ('weekly', 'monthly') or config.get('no_new_media_days', 0) > 0 or any(threshold(config, a) for a in config['accounts'])
    if extended and config.get('unraid', {}).get('enabled') and config['unraid'].get('bridge_version', 1) < 2:
        raise BackupError('Update the Unraid notification helper before enabling summaries or no-new-media warnings')


def instant(value):
    return dt.datetime.fromisoformat(value).astimezone(dt.timezone.utc)


def state_path(directory):
    return safe_path(directory, 'notification-state.json')


def read_state(directory):
    path = state_path(directory)
    return json.loads(path.read_text()) if path.exists() else {'accounts': {}, 'sent': {}, 'attempts': {}}


def inactivity(config, account, state, now):
    if not account.get('enabled', True) or not threshold(config, account):
        return None
    activity = state.get('accounts', {}).get(account['name'])
    if not activity or not activity.get('baseline'):
        return None  # Do not interpret missing observation history as inactivity.
    since = activity.get('last_new') or activity['baseline']
    days = max(0, (now - instant(since)).days)
    return days if days >= threshold(config, account) else None


def period(config, now, started):
    """Most recently due completed calendar period; catch up once after restart."""
    cadence = mode(config)
    if cadence not in ('weekly', 'monthly'):
        return None
    zone = ZoneInfo(config.get('timezone', 'UTC'))
    local = now.astimezone(zone)
    hour, minute = map(int, config.get('summary_at', '09:00').split(':'))
    day = local.date()
    if cadence == 'weekly':
        day -= dt.timedelta(days=(day.weekday() - config.get('summary_weekday', 0)) % 7)
        due = dt.datetime.combine(day, dt.time(hour, minute), zone)
        if local < due:
            day -= dt.timedelta(days=7)
        start = day - dt.timedelta(days=7)
    else:
        day = day.replace(day=1)
        due = dt.datetime.combine(day, dt.time(hour, minute), zone)
        if local < due:
            day = (day - dt.timedelta(days=1)).replace(day=1)
        start = (day - dt.timedelta(days=1)).replace(day=1)
    end = dt.datetime.combine(day, dt.time(), zone).astimezone(dt.timezone.utc)
    start = dt.datetime.combine(start, dt.time(), zone).astimezone(dt.timezone.utc)
    if end <= started:
        return None
    return max(start, started), end


def next_summary(config, now):
    if mode(config) not in ('weekly', 'monthly'):
        return None
    zone = ZoneInfo(config.get('timezone', 'UTC'))
    local = now.astimezone(zone)
    hour, minute = map(int, config.get('summary_at', '09:00').split(':'))
    day = local.date()
    if mode(config) == 'weekly':
        day += dt.timedelta(days=(config.get('summary_weekday', 0) - day.weekday()) % 7)
    else:
        day = day.replace(day=1)
    result = dt.datetime.combine(day, dt.time(hour, minute), zone).astimezone(dt.timezone.utc)
    if result <= now:
        day = day + dt.timedelta(days=7) if mode(config) == 'weekly' else (day.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
        result = dt.datetime.combine(day, dt.time(hour, minute), zone).astimezone(dt.timezone.utc)
    return result.isoformat()


def _rows(db):
    return db.execute('SELECT id,started,finished,status,summary FROM runs WHERE finished IS NOT NULL ORDER BY started,id').fetchall()


def _summary(config, rows, start, end, state, now):
    accounts = {a['name']: {'name': a['name'], 'added_files': 0, 'added_bytes': 0,
                'verified': 0, 'failed': 0, 'unknown': 0, 'inactive_days': inactivity(config, a, state, now),
                'enabled': a.get('enabled', True)} for a in config['accounts']}
    counts = {'verified': 0, 'failed': 0, 'interrupted': 0, 'stopped': 0}
    for _, _, finished, status, raw in rows:
        if not start <= instant(finished) < end:
            continue
        if status in counts:
            counts[status] += 1
        for result in json.loads(raw):
            item = accounts.get(result.get('account'))
            if item is None:
                continue
            if result.get('status') == 'verified':
                item['verified'] += 1
                if 'added_files' in result:
                    item['added_files'] += result['added_files']
                    item['added_bytes'] += result.get('added_bytes', 0)
                else:
                    item['unknown'] += 1
            else:
                item['failed'] += 1
    zone = ZoneInfo(config.get('timezone', 'UTC'))
    return {'cadence': mode(config), 'start': start.astimezone(zone).date().isoformat(), 'end': end.astimezone(zone).date().isoformat(),
            'runs': counts, 'accounts': list(accounts.values())}


def message(kind, data, *, bounded=True):
    """Render validated data only; never forward raw API diagnostics or filenames."""
    def number(value):
        if type(value) is not int or not 0 <= value <= 2**63-1:
            raise BackupError('Invalid notification counter')
        return value
    def label(value):
        if not valid_label(value):
            raise BackupError('Invalid notification account label')
        return value
    if kind == 'activity':
        return f"{label(data['name'])}: no new originals recorded for {number(data['days'])} days.\nBackups may still be verified. Check photo uploads if new media was expected."
    if kind not in ('summary', 'summary_warning') or data.get('cadence') not in ('weekly', 'monthly'):
        raise BackupError('Invalid detailed notification')
    for value in (data['start'], data['end']):
        dt.date.fromisoformat(value)
    runs = data['runs']
    lines = [f"{data['cadence'].title()} summary: {data['start']} to {data['end']} (end exclusive).",
             'Backups: ' + ', '.join(f'{number(runs[key])} {key}' for key in ('verified', 'failed', 'interrupted', 'stopped')) + '.']
    for index, item in enumerate(data['accounts']):
        text = f"{label(item['name'])}: {number(item['added_files'])} new originals, {number(item['added_bytes']) / 1_000_000_000:.2f} GB; {number(item['verified'])} verified, {number(item['failed'])} failed account checks."
        if item['enabled'] and not item['verified']:
            text += ' WARNING: no verified account backup in this period.'
        if item['unknown']:
            text += f" Counts unavailable for {number(item['unknown'])} older checks."
        if item.get('inactive_days') is not None:
            text += f" WARNING: no new media for {number(item['inactive_days'])} days."
        if not item.get('enabled', True):
            text += ' Backups disabled.'
        if bounded and len('\n'.join(lines)) + len(text) > 5000:
            lines.append(f"{len(data['accounts'])-index} more accounts; see dashboard.")
            break
        lines.append(text)
    lines.append('New-original counts begin with the reporting update. No-new-media warnings do not mean file verification failed.')
    return '\n'.join(lines)


def tick(directory, now=None):
    """Serialize reporters without blocking backup controls; skip active backups."""
    from .runner import database, load_config
    from .notify import send
    now = now or dt.datetime.now(dt.timezone.utc)
    handle = open(safe_path(directory, 'reporting.lock'), 'a')
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return
    with handle, contextlib.closing(database(directory)) as db:
        if db.execute("SELECT 1 FROM runs WHERE status='running' LIMIT 1").fetchone():
            return
        # Settings are replaced atomically. A snapshot can safely coexist with
        # account edits; only this separate lock protects notification state.
        config = load_config(directory)
        validate(config)
        state = read_state(directory)
        old = json.dumps(state, sort_keys=True)
        current_mode = mode(config)
        schedule = [current_mode, config.get('summary_at', '09:00'), config.get('summary_weekday', 0),
                    config.get('timezone', 'UTC'), config.get('notification_started_at')]
        if state.get('schedule') != schedule:
            state.update(mode=current_mode, schedule=schedule, mode_started=config.get('notification_started_at', now.isoformat()))
        rows = _rows(db)
        cursor = state.get('cursor', '')
        for run_id, started, finished, status, raw in rows:
            position = started + '/' + run_id
            if position <= cursor:
                continue
            for result in json.loads(raw):
                if result.get('status') != 'verified':
                    continue
                activity = state['accounts'].setdefault(result['account'], {'baseline': now.isoformat()})
                activity['last_verified'] = finished
                if result.get('added_files', 0) > 0:
                    activity['last_new'] = finished
                    activity.pop('warned_since', None)
            state['cursor'] = position
        def deliver(key, kind, data, title):
            if key in state['sent']:
                return True
            attempt = state['attempts'].get(key)
            if attempt and now - instant(attempt) < dt.timedelta(minutes=10):
                return
            # Persist the attempt before network I/O; failed delivery retries later.
            state['attempts'][key] = now.isoformat()
            atomic_json(state_path(directory), state)
            ident = hashlib.sha256(key.encode()).hexdigest()[:32]
            result = send(config, directory, title, message(kind, data, bounded=bool(config.get('unraid', {}).get('enabled'))), kind=kind, details=data, event_id=ident)
            state['last_delivery'] = {'kind': kind, 'at': now.isoformat(), 'result': result, 'event_id': ident}
            if result == 'sent' or result.startswith(('queued for Unraid', 'handed to Unraid', 'queued for email')):
                state['sent'][key] = now.isoformat()
                state['attempts'].pop(key, None)
                return True
            return False
        if enabled(config):
            for account in config['accounts']:
                days = inactivity(config, account, state, now)
                if days is not None:
                    activity = state['accounts'][account['name']]
                    since = activity.get('last_new') or activity['baseline']
                    key = 'activity/' + account['name'] + '/' + since
                    if activity.get('warned_since') != since and deliver(key, 'activity', {'name': account['name'], 'days': days}, 'no new media warning'):
                        activity['warned_since'] = since
            window = period(config, now, instant(state['mode_started']))
            if window and config['accounts']:
                start, end = window
                data = _summary(config, rows, start, end, state, now)
                warning = any(data['runs'][s] for s in ('failed', 'interrupted', 'stopped')) or not data['runs']['verified'] or any(a['enabled'] and (not a['verified'] or a['inactive_days'] is not None) for a in data['accounts'])
                deliver(current_mode + '/' + end.isoformat(), 'summary_warning' if warning else 'summary', data,
                        current_mode + ' backup summary')
        # Bounded metadata; only the latest period is due, never a flood of missed periods.
        state['attempts'] = {key: value for key, value in state['attempts'].items() if now - instant(value) < dt.timedelta(days=2)}
        state['sent'] = dict(sorted(state['sent'].items(), key=lambda item: item[1])[-200:])
        if json.dumps(state, sort_keys=True) != old:
            atomic_json(state_path(directory), state)
