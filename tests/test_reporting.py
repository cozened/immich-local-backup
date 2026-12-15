# SPDX-License-Identifier: AGPL-3.0-only
import contextlib
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ilb import reporting
from ilb.notify import send
from ilb.runner import database, reporting_tick, serve_schedule
from ilb.storage import BackupError, atomic_json
from tests.email_fixture import pending, accept, settings


def at(value):
    return dt.datetime.fromisoformat(value).replace(tzinfo=dt.timezone.utc)


class ReportingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = {'accounts': [{'name': 'John Doe', 'url': 'https://example.invalid', 'key_file': 'keys/john.key'}],
                       'timezone': 'UTC', 'schedule_enabled': False, 'notification_mode': 'monthly',
                       'email': settings(), 'no_new_media_days': 30}
        self.save()

    def save(self):
        atomic_json(self.root / 'settings.json', self.config)

    def row(self, ident, finished, *, added=0, status='verified', legacy=False, account='John Doe'):
        result = {'account': account, 'status': 'verified', 'files': 100, 'bytes': 123456}
        if not legacy:
            result.update(added_files=added, added_bytes=added * 1000)
        with contextlib.closing(database(self.root)) as db:
            db.execute('INSERT INTO runs VALUES (?,?,?,?,?,?)', (ident, finished, finished, status, json.dumps([result]), 'not needed'))
            db.commit()

    def events(self):
        return list(pending(self.root))

    def test_calendar_boundaries_month_lengths_weekdays_and_dst(self):
        cfg = dict(self.config)
        cfg['summary_at'] = '09:00'  # Older saved times cannot delay calendar reports.
        self.assertEqual(reporting.period(cfg, at('2028-03-01T00:00'), at('2028-01-01')), (at('2028-02-01'), at('2028-03-01')))
        self.assertEqual(reporting.period(cfg, at('2028-02-29T23:59:59'), at('2028-01-01')), (at('2028-01-01'), at('2028-02-01')))
        cfg.update(notification_mode='weekly', summary_weekday=6, timezone='America/New_York')
        start, end = reporting.period(cfg, at('2026-03-15T13:00'), at('2026-01-01'))
        self.assertEqual((start, end), (at('2026-03-08T05:00'), at('2026-03-15T04:00')))
        self.assertEqual(end-start, dt.timedelta(hours=167))
        self.assertIsNone(reporting.period(cfg, at('2026-03-15T13:00'), end))
        self.assertEqual(reporting.next_summary(cfg, at('2026-03-15T03:59:59')), '2026-03-15T04:00:00+00:00')
        self.assertEqual(reporting.next_summary(cfg, at('2026-03-15T04:00')), '2026-03-22T04:00:00+00:00')
        cfg.update(notification_mode='monthly', timezone='UTC')
        self.assertEqual(reporting.next_summary(cfg, at('2026-12-31')), '2027-01-01T00:00:00+00:00')

    def test_retiring_report_time_keeps_observed_period_and_deduplicates(self):
        self.config['summary_at'] = '09:00'
        self.save()
        atomic_json(reporting.state_path(self.root), {
            'accounts': {}, 'sent': {}, 'attempts': {}, 'mode_started': '2026-01-15T00:00:00+00:00',
            'schedule': ['monthly', '09:00', 0, 'UTC', None]})
        self.row('a', '2026-01-20T10:00:00+00:00', added=5)
        reporting.tick(self.root, at('2026-01-31T23:59:59'))
        self.assertEqual(self.events(), [])
        reporting.tick(self.root, at('2026-02-01T00:00'))
        self.assertEqual(len(self.events()), 1)
        self.assertIn('5 new originals', self.events()[0][1]['body'])
        self.assertEqual(reporting.read_state(self.root)['mode_started'], '2026-01-15T00:00:00+00:00')
        accept(self.root)
        reporting.tick(self.root, at('2026-02-01T09:00'))
        self.assertEqual(self.events(), [])

    def test_monthly_summary_counts_legacy_partial_failures_and_deduplicates_restart(self):
        reporting.tick(self.root, at('2026-01-15'))
        self.row('a', '2026-01-20T10:00:00+00:00', added=5)
        self.row('b', '2026-01-21T10:00:00+00:00', legacy=True)
        self.row('c', '2026-01-22T10:00:00+00:00', added=2, status='failed')
        reporting.tick(self.root, at('2026-02-01T09:00'))
        events = self.events()
        self.assertEqual(len(events), 1)
        ident, event = events[0]
        self.assertEqual(event['kind'], 'summary_warning')
        text = event['body']
        self.assertIn('7 new originals', text)
        self.assertIn('Counts unavailable for 1 older checks', text)
        accept(self.root)
        reporting.tick(self.root, at('2026-02-01T09:01'))
        self.assertEqual(self.events(), [])
        # A restart after several missed months sends only the latest report.
        reporting.tick(self.root, at('2026-06-04T10:00'))
        self.assertEqual(sum(e['kind'].startswith('summary') for _, e in self.events()), 1)

    def test_inactivity_warns_once_recovers_and_respects_disabled_and_override(self):
        self.config.update(notification_mode='issues_only', no_new_media_days=7)
        self.save()
        # Old history must not imply that observations existed before this update.
        self.row('old', '2020-01-01T00:00:00+00:00', legacy=True)
        reporting.tick(self.root, at('2026-01-01'))
        self.assertEqual(self.events(), [])
        reporting.tick(self.root, at('2026-01-08'))
        ident, event = self.events()[0]
        self.assertEqual(event['kind'], 'activity')
        accept(self.root)
        reporting.tick(self.root, at('2026-01-09'))
        self.assertEqual(self.events(), [])
        self.row('new', '2026-01-10T00:00:00+00:00', added=1)
        reporting.tick(self.root, at('2026-01-10'))
        reporting.tick(self.root, at('2026-01-16'))
        self.assertEqual(self.events(), [])
        self.config['accounts'][0]['enabled'] = False
        self.save()
        reporting.tick(self.root, at('2026-01-18'))
        self.assertEqual(self.events(), [])
        self.config['accounts'][0].update(enabled=True, no_new_media_days=0)
        self.save()
        reporting.tick(self.root, at('2026-01-19'))
        self.assertEqual(self.events(), [])
        self.config['accounts'][0]['no_new_media_days'] = 8
        self.save()
        reporting.tick(self.root, at('2026-01-20'))
        self.assertEqual(len(self.events()), 1)

    def test_smtp_retries_throttled_and_state_persists_success(self):
        self.config.update(notification_mode='weekly', unraid={}, email={'enabled': True})
        self.save()
        reporting.tick(self.root, at('2026-01-01'))
        self.row('a', '2026-01-02T00:00:00+00:00', added=3)
        with patch('ilb.notify.send', side_effect=['Email delivery failed', 'sent']) as delivery:
            reporting.tick(self.root, at('2026-01-05T09:00'))
            reporting.tick(self.root, at('2026-01-05T09:05'))
            self.assertEqual(delivery.call_count, 1)
            reporting.tick(self.root, at('2026-01-05T09:11'))
            reporting.tick(self.root, at('2026-01-05T09:12'))
            self.assertEqual(delivery.call_count, 2)
            self.assertIn('3 new originals', delivery.call_args.args[3])

    def test_lock_skip_and_reporting_failure_cannot_change_verified_history(self):
        self.row('a', '2026-01-01T00:00:00+00:00')
        with contextlib.closing(database(self.root)) as db:
            db.execute("INSERT INTO runs VALUES ('active','2026-01-02',NULL,'running','[]','pending')")
            db.commit()
        reporting.tick(self.root, at('2026-01-02'))
        self.assertFalse(reporting.state_path(self.root).exists())
        with patch('ilb.reporting.tick', side_effect=OSError('sensitive error')):
            reporting_tick(self.root)
        with contextlib.closing(database(self.root)) as db:
            self.assertEqual(db.execute('SELECT status FROM runs WHERE id="a"').fetchone()[0], 'verified')

    def test_reports_still_run_when_automatic_backups_are_disabled(self):
        self.config['notification_started_at'] = '2020-01-01T00:00:00+00:00'
        self.save()
        class OneTick:
            done = False
            def is_set(self):
                return self.done
            def wait(self, _):
                self.done = True
        serve_schedule(self.root, 'unused', OneTick())
        event = self.events()[0][1]
        self.assertEqual(event['kind'], 'summary_warning')
        self.assertIn('no verified account backup', event['body'])

    def test_retired_host_settings_do_not_gate_summary_preferences(self):
        legacy = {'accounts': [], 'unraid': {'enabled': True}}
        self.assertEqual(reporting.mode(legacy), 'every_success')
        legacy['notify_success'] = False
        self.assertEqual(reporting.mode(legacy), 'issues_only')
        legacy.update(notification_mode='monthly', no_new_media_days=30)
        reporting.validate(legacy)
        self.assertFalse(reporting.enabled(legacy))
        for value in (-1, 3651, True, '30'):
            legacy['no_new_media_days'] = value
            with self.assertRaises(BackupError):
                reporting.validate(legacy)

    def test_summary_includes_all_accounts_and_rejects_untrusted_details(self):
        data = reporting._summary(self.config, [], at('2026-01-01'), at('2026-02-01'), {}, at('2026-02-01'))
        item = data['accounts'][0]
        data['accounts'] = [dict(item, name='Account '+str(i)) for i in range(100)]
        text = reporting.message('summary', data)
        self.assertIn('Account 99:', text)
        self.assertNotIn('more accounts', text)
        item['name'] = '$(touch /tmp/unsafe)'
        data['accounts'] = [item]
        with self.assertRaises(BackupError):
            reporting.message('summary', data)
        item['name'] = 'John Doe'
        item['added_files'] = -1
        with self.assertRaises(BackupError):
            reporting.message('summary', data)
        self.assertEqual(self.events(), [])

    def test_mode_switch_waits_for_future_boundary_and_local_period_dates(self):
        self.config.update(timezone='Pacific/Auckland')
        self.save()
        reporting.tick(self.root, at('2026-01-15'))
        self.assertEqual(self.events(), [])
        self.row('a', '2026-01-20T00:00:00+00:00', added=1)
        reporting.tick(self.root, at('2026-01-31T20:00'))
        event = self.events()[0][1]
        self.assertIn('to 2026-02-01 (end exclusive)', event['body'])
        self.assertEqual(event['kind'], 'summary')
