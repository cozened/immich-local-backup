# SPDX-License-Identifier: AGPL-3.0-only
import contextlib
import datetime as dt
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ilb import recovery, reporting
from ilb.control import BackupStopped
from ilb.email_queue import drain
from ilb.runner import database, recover_interrupted, run
from ilb.storage import BackupError, atomic_json
from tests.email_fixture import accept, pending, settings


class RecoveryNotificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = {'accounts': [
            {'name': name, 'url': 'https://example.invalid', 'key_file': f'keys/{name}.key'}
            for name in ('John Doe', 'Jane Doe')], 'email': settings(),
            'notification_mode': 'monthly', 'timezone': 'Atlantic/Reykjavik',
            'schedule_enabled': False, 'no_new_media_days': 0}
        self.save()

    def save(self):
        atomic_json(self.root / 'settings.json', self.config)

    def backup(self, failures=(), *, stop=False, interrupt=False):
        def archive(config, directory, account, engine, run_id):
            if stop:
                raise BackupStopped()
            if interrupt:
                raise KeyboardInterrupt()
            if account['name'] in failures:
                raise BackupError('private-server-error-secret')
            return {'account': account['name'], 'status': 'verified', 'files': 100, 'bytes': 2_000_000_000,
                    'added_files': 3 if account['name'] == 'John Doe' else 0, 'added_bytes': 1_000_000_000 if account['name'] == 'John Doe' else 0}
        with patch('ilb.runner.archive_account', side_effect=archive), contextlib.redirect_stdout(io.StringIO()):
            return run(self.root, 'unused')

    def rows(self, query='SELECT status,notification FROM runs ORDER BY rowid'):
        with contextlib.closing(database(self.root)) as db:
            return db.execute(query).fetchall()

    def events(self, kind=None):
        return [(ident, event) for ident, event in pending(self.root) if kind is None or event['kind'] == kind]

    def test_all_report_modes_send_one_recovery_and_no_duplicate_success(self):
        for mode in ('monthly', 'weekly', 'issues_only', 'every_success'):
            with self.subTest(mode=mode):
                self.config['notification_mode'] = mode
                self.save()
                self.assertFalse(self.backup(failures=('Jane Doe',)))
                self.assertEqual(len(self.events('failed')), 1)
                accept(self.root)
                self.assertTrue(self.backup())
                events = self.events()
                self.assertEqual(len(events), 1)
                ident, event = events[0]
                self.assertEqual(event['kind'], 'recovered')
                self.assertEqual(event['subject'], 'backup recovered')
                self.assertIn('First failed or interrupted backup:', event['body'])
                self.assertIn('Recovered:', event['body'])
                self.assertIn('John Doe: 3 new originals (1.00 GB)', event['body'])
                self.assertIn('Jane Doe: 0 new originals (0.00 GB)', event['body'])
                self.assertNotIn('private-server-error-secret', event['body'])
                self.assertNotIn('example.invalid', event['body'])
                self.assertEqual(self.rows()[-1][0], 'verified')
                accept(self.root)
                reporting.tick(self.root)
                self.assertEqual(self.events(), [])
                self.assertTrue(self.backup())
                self.assertEqual([event['kind'] for _, event in self.events()], ['verified'] if mode == 'every_success' else [])
                accept(self.root)

    def test_partial_and_repeated_failures_wait_for_all_enabled_accounts(self):
        self.assertFalse(self.backup(failures=('John Doe',)))
        self.assertFalse(self.backup(failures=('Jane Doe',)))
        self.assertEqual(self.events('recovered'), [])
        self.assertTrue(self.backup())
        event = self.events('recovered')[0][1]
        self.assertIn('Failed or interrupted runs before recovery: 2', event['body'])
        self.assertEqual(len(self.events('failed')), 2)
        self.assertEqual(len(self.events('recovered')), 1)

    def test_intentional_stop_does_not_trigger_recovery_or_erase_real_failure(self):
        self.assertFalse(self.backup(stop=True))
        self.assertTrue(self.backup())
        self.assertEqual(self.events('recovered'), [])
        accept(self.root)
        self.assertFalse(self.backup(failures=('John Doe',)))
        self.assertFalse(self.backup(stop=True))
        self.assertTrue(self.backup())
        self.assertEqual(len(self.events('recovered')), 1)
        self.assertEqual(self.rows('SELECT COUNT(*) FROM recoveries'), [(1,)])

    def test_interruption_and_abandoned_run_recovered_after_restart(self):
        with self.assertRaises(KeyboardInterrupt):
            self.backup(interrupt=True)
        self.assertTrue(self.backup())
        self.assertEqual(len(self.events('recovered')), 1)
        accept(self.root)
        with contextlib.closing(database(self.root)) as db:
            db.execute("INSERT INTO runs VALUES ('abandoned','2026-01-01T00:00:00+00:00',NULL,'running','[]','pending')")
            db.commit()
        recover_interrupted(self.root)
        self.assertTrue(self.backup())
        self.assertEqual(len(self.events('recovered')), 1)
        self.assertEqual(self.rows('SELECT COUNT(*) FROM recoveries'), [(2,)])

    def test_pending_recovery_survives_restart_and_deduplicates_after_queue_crash(self):
        self.backup(failures=('John Doe',))
        accept(self.root)
        with patch('ilb.runner.reporting_tick'):
            self.assertTrue(self.backup())
        self.assertEqual(self.events(), [])
        self.assertEqual(self.rows()[-1], ('verified', 'pending recovery email'))
        reporting.tick(self.root)
        ident = self.events('recovered')[0][0]
        # Simulate queueing before the dispatch acknowledgement was committed.
        for accepted in (False, True):
            if accepted:
                accept(self.root)
            with contextlib.closing(database(self.root)) as db:
                db.execute('UPDATE recoveries SET queued_at=NULL,attempted_at=NULL')
                db.commit()
            reporting.tick(self.root)
            self.assertEqual([key for key, _ in self.events('recovered')], [] if accepted else [ident])
        self.assertEqual(self.rows()[-1], ('verified', 'sent'))

    def test_queue_failure_retries_without_changing_verified_result(self):
        self.backup(failures=('John Doe',))
        accept(self.root)
        with patch('ilb.notify.send', side_effect=OSError('private-storage-error')):
            self.assertTrue(self.backup())
        self.assertEqual(self.rows()[-1], ('verified', 'Recovery email unavailable; check configuration storage'))
        self.assertEqual(self.events(), [])
        with patch('ilb.notify.send') as send:
            reporting.tick(self.root)
            send.assert_not_called()
        reporting.tick(self.root, dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=11))
        self.assertEqual(len(self.events('recovered')), 1)

    def test_disabled_email_does_not_send_or_enable_itself(self):
        self.config['email']['enabled'] = False
        self.save()
        self.backup(failures=('John Doe',))
        self.assertTrue(self.backup())
        self.assertEqual(self.events(), [])
        self.assertEqual(self.rows('SELECT COUNT(*) FROM recoveries'), [(0,)])
        self.config['email']['enabled'] = True
        self.save()
        self.assertTrue(self.backup())
        self.assertEqual(self.events(), [])

    def test_existing_history_only_closes_the_current_unresolved_episode(self):
        with contextlib.closing(database(self.root)) as db:
            for ident, status in (('old-failure', 'failed'), ('old-recovery', 'verified'), ('recent-failure', 'failed')):
                db.execute('INSERT INTO runs VALUES (?,?,?,?,?,?)',
                           (ident, '2026-01-01T00:00:00+00:00', '2026-01-01T00:01:00+00:00', status, '[]', 'sent'))
            db.commit()
        self.assertTrue(self.backup())
        event = self.events('recovered')[0][1]
        self.assertNotIn('Failed or interrupted runs before recovery: 2', event['body'])
        self.assertEqual(len(self.events()), 1)

    def test_provider_failure_retries_the_same_recovery_event(self):
        self.backup(failures=('John Doe',))
        accept(self.root)
        self.backup()
        ident = self.events('recovered')[0][0]
        with patch('ilb.notify.transport', return_value='Synthetic provider failure') as transport:
            drain(self.root)
            self.assertEqual(transport.call_args.args[-1], ident)
        self.assertEqual(self.events('recovered')[0][0], ident)
        with patch('ilb.notify.transport', return_value='sent') as transport:
            drain(self.root, dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2))
            self.assertEqual(transport.call_args.args[-1], ident)
        reporting.tick(self.root)
        self.assertEqual(self.events(), [])
        self.assertIn('accepted by smtp', self.rows()[-1][1])

    def test_recovery_message_rejects_untrusted_details(self):
        self.backup(failures=('Jane Doe',))
        self.backup()
        data = json.loads(self.rows('SELECT details FROM recoveries')[0][0])
        for change in ({'account': 'unsafe\nlabel'}, {'added_files': -1}, {'status': 'failed'}):
            corrupted = json.loads(json.dumps(data))
            corrupted['accounts'][0].update(change)
            with self.assertRaises(BackupError):
                recovery.message(corrupted)
