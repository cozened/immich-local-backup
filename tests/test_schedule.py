# SPDX-License-Identifier: AGPL-3.0-only
import contextlib
import datetime as dt
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ilb.control import BackupStopped
from ilb.runner import database, due, serve_schedule
from ilb.storage import BackupError, atomic_json
from ilb.schedule import next_run, validate_schedule
from ilb.web import next_start_text


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config_dir = Path(self.temp.name)
        self.config = {'accounts': [{'name': 'John Doe', 'url': 'https://example.invalid', 'key_file': 'key'}],
                       'schedule_enabled': True, 'daily_at': '19:57', 'timezone': 'Atlantic/Reykjavik'}
        self.save()
        self.seed_history()

    def tearDown(self):
        self.temp.cleanup()

    def save(self):
        atomic_json(self.config_dir / 'settings.json', self.config)

    def seed_history(self):
        with contextlib.closing(database(self.config_dir)) as db:
            db.execute('DELETE FROM runs')
            db.execute("INSERT INTO runs VALUES ('earlier', '2026-12-08T14:44:23+00:00', '2026-12-08T16:47:15+00:00', 'verified', '[]', 'disabled')")
            db.commit()

    def poll(self, instant, *, result=None):
        class Clock(dt.datetime):
            current = dt.datetime.fromisoformat(instant)

            @classmethod
            def now(cls, tz=None):
                return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)

        class ThreeTicks:
            ticks = 0

            def is_set(self):
                return self.ticks == 3

            def wait(self, seconds):
                self.ticks += 1
                Clock.current += dt.timedelta(seconds=seconds)

        outcome = result or {'account': 'John Doe', 'status': 'verified', 'files': 1, 'bytes': 10}
        with patch('ilb.runner.dt.datetime', Clock), patch('ilb.runner.archive_account', side_effect=[outcome]) as archive, contextlib.redirect_stdout(io.StringIO()):
            serve_schedule(self.config_dir, 'unused', ThreeTicks())
        return archive.call_count

    def test_same_day_future_time_starts_once_and_can_be_moved_later(self):
        self.assertEqual(self.poll('2026-12-08T19:56:30+00:00'), 1)
        with contextlib.closing(database(self.config_dir)) as db:
            rows = db.execute('SELECT started,status FROM runs ORDER BY started').fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1], ('2026-12-08T19:57:00+00:00', 'verified'))
        # Restarting the scheduler after that occurrence does not repeat it.
        self.assertEqual(self.poll('2026-12-08T19:58:00+00:00'), 0)
        self.config['daily_at'] = '20:00'
        self.save()
        self.assertEqual(self.poll('2026-12-08T19:59:30+00:00'), 1)
        with contextlib.closing(database(self.config_dir)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM runs').fetchone()[0], 3)

    def test_failed_or_stopped_occurrence_is_not_retried_every_poll(self):
        for outcome, status in ((BackupError('synthetic failure'), 'failed'), (BackupStopped(), 'stopped')):
            with self.subTest(status=status):
                self.seed_history()
                self.assertEqual(self.poll('2026-12-08T19:57:00+00:00', result=outcome), 1)
                self.assertEqual(self.poll('2026-12-08T19:59:00+00:00'), 0)
                with contextlib.closing(database(self.config_dir)) as db:
                    self.assertEqual(db.execute('SELECT status FROM runs ORDER BY started DESC LIMIT 1').fetchone()[0], status)

    def test_local_date_and_repeated_dst_hour_use_the_scheduled_occurrence(self):
        config = {'timezone': 'Asia/Tokyo', 'daily_at': '00:00'}
        now = dt.datetime.fromisoformat('2026-12-08T15:00:00+00:00')
        self.assertTrue(due(config, now, '2026-12-08T14:59:00+00:00'))
        self.assertFalse(due(config, now, now.isoformat()))
        config = {'timezone': 'America/New_York', 'daily_at': '01:30'}
        now = dt.datetime.fromisoformat('2026-11-01T06:10:00+00:00')
        # The first 01:30 already passed even though the wall clock is 01:10 again.
        self.assertTrue(due(config, now, '2026-11-01T05:20:00+00:00'))
        self.assertFalse(due(config, now, '2026-11-01T05:30:00+00:00'))

    def test_missing_dst_time_shifts_forward_by_the_clock_change(self):
        config = {'timezone': 'America/New_York', 'daily_at': '02:30'}
        self.assertFalse(due(config, dt.datetime.fromisoformat('2026-03-08T07:29:59+00:00'), None))
        self.assertTrue(due(config, dt.datetime.fromisoformat('2026-03-08T07:30:00+00:00'), None))
        self.assertFalse(due(config, dt.datetime.fromisoformat('2026-03-08T07:31:00+00:00'), '2026-03-08T07:30:00+00:00'))

    def test_weekly_selected_day_runs_once_and_restart_does_not_repeat(self):
        self.config.update(schedule_frequency='weekly', schedule_days=[1])  # Tuesday
        self.save()
        self.assertEqual(self.poll('2026-12-08T19:56:30+00:00'), 1)
        self.assertEqual(self.poll('2026-12-08T19:58:00+00:00'), 0)
        self.assertEqual(self.poll('2026-12-09T20:00:00+00:00'), 0)

    def test_multiple_weekdays_same_day_catchup_and_no_replay_on_other_days(self):
        config = {'schedule_frequency': 'weekly', 'schedule_days': [0, 3], 'daily_at': '03:00', 'timezone': 'Atlantic/Reykjavik'}
        monday = dt.datetime.fromisoformat('2026-12-07T04:00:00+00:00')
        self.assertTrue(due(config, monday, None))
        self.assertFalse(due(config, monday, '2026-12-07T03:00:00+00:00'))
        tuesday = dt.datetime.fromisoformat('2026-12-08T04:00:00+00:00')
        self.assertFalse(due(config, tuesday, None))
        self.assertEqual(next_run(config, tuesday, None).isoformat(), '2026-12-10T03:00:00+00:00')
        thursday = dt.datetime.fromisoformat('2026-12-10T04:00:00+00:00')
        self.assertTrue(due(config, thursday, monday.isoformat()))
        self.assertEqual(next_run(config, thursday, thursday.isoformat()).isoformat(), '2026-12-14T03:00:00+00:00')

    def test_next_run_uses_selected_local_weekday_across_utc_week_boundary(self):
        config = {'schedule_frequency': 'weekly', 'schedule_days': [0], 'daily_at': '00:15', 'timezone': 'Asia/Tokyo'}
        before = dt.datetime.fromisoformat('2026-12-06T15:14:00+00:00')
        self.assertFalse(due(config, before, None))
        self.assertEqual(next_run(config, before, None).isoformat(), '2026-12-06T15:15:00+00:00')
        self.assertTrue(due(config, before + dt.timedelta(minutes=1), None))
        self.assertEqual(next_run(config, before + dt.timedelta(minutes=2), '2026-12-06T15:15:00+00:00').isoformat(), '2026-12-13T15:15:00+00:00')

    def test_invalid_weekly_configuration_is_refused_and_legacy_defaults_stay_daily(self):
        validate_schedule(self.config)
        for values in ({'schedule_frequency': 'monthly'}, {'schedule_frequency': 'weekly', 'schedule_days': []},
                       {'schedule_days': [7]}, {'schedule_days': [-1]}, {'schedule_days': [True]},
                       {'schedule_days': [0, 0]}, {'schedule_days': 'Monday'}):
            with self.subTest(values=values), self.assertRaises(BackupError):
                validate_schedule({**self.config, **values})
        now = dt.datetime.fromisoformat('2026-12-08T19:58:00+00:00')
        self.assertTrue(due(self.config, now, '2026-12-08T14:44:23+00:00'))

    def test_next_run_display_covers_disabled_due_busy_and_handled_occurrences(self):
        now = dt.datetime.fromisoformat('2026-12-08T19:58:00+00:00')
        self.assertIn('due now', next_start_text(self.config, now, None))
        self.assertIn('current run', next_start_text(self.config, now, None, busy=True))
        self.assertIn('Wednesday 09 Dec 2026', next_start_text(self.config, now, now.isoformat()))
        self.config['schedule_enabled'] = False
        self.assertIn('disabled', next_start_text(self.config, now, None))
        self.config['schedule_enabled'] = True
        self.config['accounts'][0]['enabled'] = False
        self.assertIn('No accounts enabled', next_start_text(self.config, now, None))
