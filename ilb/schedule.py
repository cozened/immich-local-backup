# SPDX-License-Identifier: AGPL-3.0-only
"""Local-calendar daily and selected-weekday schedules."""
import datetime as dt
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .storage import BackupError

WEEKDAYS = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')


def validate_schedule(config):
    value = config.get('daily_at', '03:00')
    if not isinstance(value, str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', value):
        raise BackupError('Choose a valid start time (HH:MM)')
    if config.get('schedule_frequency', 'daily') not in ('daily', 'weekly'):
        raise BackupError('Choose Daily or Weekly')
    days = config.get('schedule_days', [0])
    if (not isinstance(days, list) or any(type(day) is not int or not 0 <= day <= 6 for day in days)
            or len(days) != len(set(days))):
        raise BackupError('Choose valid, unique weekdays')
    if config.get('schedule_frequency', 'daily') == 'weekly' and not days:
        raise BackupError('Choose at least one weekday for weekly backups')
    try:
        ZoneInfo(config.get('timezone', 'UTC'))
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise BackupError('Enter a valid time zone, such as Atlantic/Reykjavik') from None


def selected(config, day):
    return config.get('schedule_frequency', 'daily') == 'daily' or day.weekday() in config.get('schedule_days', [0])


def occurrence(config, day):
    hour, minute = map(int, config.get('daily_at', '03:00').split(':'))
    local = dt.datetime.combine(day, dt.time(hour, minute), ZoneInfo(config.get('timezone', 'UTC')))
    # First occurrence of a repeated time; missing times shift forward by the gap.
    return local.astimezone(dt.timezone.utc)


def due(config, now, last_started):
    day = now.astimezone(ZoneInfo(config.get('timezone', 'UTC'))).date()
    if not selected(config, day):
        return False
    scheduled = occurrence(config, day)
    return (now.astimezone(dt.timezone.utc) >= scheduled
            and (last_started is None or dt.datetime.fromisoformat(last_started).astimezone(dt.timezone.utc) < scheduled))


def next_run(config, now, last_started):
    day = now.astimezone(ZoneInfo(config.get('timezone', 'UTC'))).date()
    for offset in range(8):
        candidate_day = day + dt.timedelta(days=offset)
        if selected(config, candidate_day):
            candidate = occurrence(config, candidate_day)
            if candidate > now.astimezone(dt.timezone.utc) or (offset == 0 and due(config, now, last_started)):
                return candidate


def description(config):
    days = 'Daily' if config.get('schedule_frequency', 'daily') == 'daily' else 'Weekly: ' + ', '.join(WEEKDAYS[d] for d in sorted(config.get('schedule_days', [0])))
    return f'{days} at {config.get("daily_at", "03:00")} ({config.get("timezone", "UTC")})'
