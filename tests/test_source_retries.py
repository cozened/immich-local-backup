# SPDX-License-Identifier: AGPL-3.0-only
import contextlib
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from ilb.api import Client
from ilb.control import CURRENT, BackupStopped, Controller, job_state, request
from ilb.runner import SOURCE_RETRY_DELAYS, database, run, wait_source_retry
from ilb.storage import BackupError, SourceChanged, atomic_json
from tests.email_fixture import accept, pending, settings


class SourceRetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = {'accounts': [{'name': name, 'url': 'https://example.invalid', 'key_file': name + '.key'}
                                   for name in ('John Doe', 'Jane Doe')],
                       'email': settings(), 'notification_mode': 'monthly', 'schedule_enabled': False,
                       'timezone': 'UTC', 'no_new_media_days': 0}
        atomic_json(self.root / 'settings.json', self.config)

    def rows(self):
        with contextlib.closing(database(self.root)) as db:
            return db.execute('SELECT status,summary FROM runs ORDER BY rowid').fetchall()

    @staticmethod
    def verified(name):
        return {'account': name, 'status': 'verified', 'files': 10, 'bytes': 1000, 'added_files': 0, 'added_bytes': 0}

    def test_only_changed_account_retries_and_transient_attempt_does_not_email_failure(self):
        calls = []
        stages = []
        def archive(config, directory, account, engine, run_id):
            calls.append(account['name'])
            if len(calls) == 1:
                raise SourceChanged('changing source')
            return self.verified(account['name'])
        def wait(delay):
            stages.append(json.loads((self.root / 'progress.json').read_text()))
        with patch('ilb.runner.archive_account', side_effect=archive), patch('ilb.runner.wait_source_retry', side_effect=wait) as waiting, contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(run(self.root, 'unused'))
        self.assertEqual(calls, ['John Doe', 'John Doe', 'Jane Doe'])
        waiting.assert_called_once_with(60)
        self.assertEqual(stages[0]['retry_attempt'], 2)
        self.assertEqual(stages[0]['max_attempts'], 3)
        status, raw = self.rows()[0]
        self.assertEqual(status, 'verified')
        results = json.loads(raw)
        self.assertEqual(results[0]['source_retries'], 1)
        self.assertNotIn('source_retries', results[1])
        self.assertEqual(list(pending(self.root)), [])

    def test_three_attempt_limit_then_one_failure_alert_and_other_accounts_continue(self):
        calls = []
        def archive(config, directory, account, engine, run_id):
            calls.append(account['name'])
            if account['name'] == 'John Doe':
                raise SourceChanged('changing source')
            return self.verified(account['name'])
        with patch('ilb.runner.archive_account', side_effect=archive), patch('ilb.runner.wait_source_retry') as waiting, contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(run(self.root, 'unused'))
        self.assertEqual(calls, ['John Doe'] * 3 + ['Jane Doe'])
        self.assertEqual([call.args[0] for call in waiting.call_args_list], [60, 300])
        status, raw = self.rows()[0]
        self.assertEqual(status, 'failed')
        results = json.loads(raw)
        self.assertIn('after 3 attempts', results[0]['error'])
        self.assertIn('files retained', results[0]['error'])
        self.assertEqual(results[1]['status'], 'verified')
        self.assertEqual([event['kind'] for _, event in pending(self.root)], ['failed'])

    def test_permanent_errors_are_not_retried(self):
        for diagnostic in ('Corrupted original', 'Immich API HTTP 401', 'API key/server identity changed',
                           'Backup destination missing or wrong', 'Source did not identify the media owner'):
            with self.subTest(diagnostic=diagnostic):
                with patch('ilb.runner.archive_account', side_effect=BackupError(diagnostic)) as archive, patch('ilb.runner.wait_source_retry') as waiting, contextlib.redirect_stdout(io.StringIO()):
                    self.assertFalse(run(self.root, 'unused'))
                self.assertEqual(archive.call_count, 2)  # One attempt per enabled account.
                waiting.assert_not_called()
                accept(self.root)

    def test_duplicate_asset_inventory_is_classified_as_source_changed(self):
        from tests.test_mvp import asset
        item = asset()
        client = Client('https://example.invalid', 'synthetic-key')
        with patch.object(client, 'request', return_value={'assets': {'items': [item, item], 'nextPage': None}}):
            with self.assertRaises(SourceChanged):
                client.inventory()

    def test_user_stop_during_retry_is_stopped_not_failure_or_recovery(self):
        with patch('ilb.runner.archive_account', side_effect=SourceChanged('changed')) as archive, patch('ilb.runner.wait_source_retry', side_effect=BackupStopped), contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(run(self.root, 'unused'))
        self.assertEqual(archive.call_count, 1)
        self.assertEqual(self.rows()[0][0], 'stopped')
        self.assertEqual([event['kind'] for _, event in pending(self.root)], ['stopped'])

    def test_automatic_retry_after_a_previous_failed_run_still_sends_one_recovery(self):
        with patch('ilb.runner.archive_account', side_effect=BackupError('previous failure')), contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(run(self.root, 'unused'))
        accept(self.root)
        results = [SourceChanged('changed'), self.verified('John Doe'), self.verified('Jane Doe')]
        with patch('ilb.runner.archive_account', side_effect=results), patch('ilb.runner.wait_source_retry'), contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(run(self.root, 'unused'))
        self.assertEqual([event['kind'] for _, event in pending(self.root)], ['recovered'])
        self.assertEqual([status for status, _ in self.rows()], ['failed', 'verified'])

    def test_retry_wait_excludes_paused_time(self):
        now = 0
        slept = []
        def checkpoint():
            nonlocal now
            now += 100  # Simulate time spent paused inside cooperative control.
        def sleep(seconds):
            nonlocal now
            slept.append(seconds)
            now += seconds
        with patch('ilb.runner.checkpoint', side_effect=checkpoint), patch('ilb.runner.time.monotonic', side_effect=lambda: now), patch('ilb.runner.time.sleep', side_effect=sleep):
            wait_source_retry(1)
        self.assertEqual(sum(slept), 1)
        self.assertEqual(SOURCE_RETRY_DELAYS, (60, 300))

    def test_real_retry_wait_honours_pause_then_stop(self):
        controller = Controller(self.root, 'retry-controls')
        request(self.root, 'retry-controls', 'pause')
        stopped = threading.Event()
        errors = []
        def waiting():
            token = CURRENT.set(controller)
            try:
                wait_source_retry(60)
            except BackupStopped:
                stopped.set()
            except BaseException as exc:
                errors.append(exc)
            finally:
                CURRENT.reset(token)
        thread = threading.Thread(target=waiting)
        thread.start()
        try:
            from tests.test_gui_controls import wait_for
            wait_for(lambda: job_state(self.root)['state'] == 'paused')
            self.assertFalse(stopped.is_set())
            request(self.root, 'retry-controls', 'stop')
            self.assertTrue(stopped.wait(3))
        finally:
            request(self.root, 'retry-controls', 'stop')
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
