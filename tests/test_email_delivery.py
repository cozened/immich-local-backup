# SPDX-License-Identifier: AGPL-3.0-only
import contextlib
import datetime as dt
import io
import json
import tempfile
import subprocess
import sys
import time
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from ilb import email_settings, email_queue
from ilb.notify import send, transport
from ilb.runner import load_config, lock, database
from ilb.storage import BackupError, atomic_json
from ilb.legacy_notifications import pending


class FakeEmail:
    def __init__(self, code=200):
        self.code = code
        self.requests = []
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_): pass
            def do_POST(self):
                owner.requests.append((self.path, dict(self.headers), json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                body = json.dumps({'id': '12345678-1234-1234-1234-123456789abc'} if owner.code == 200 else {'error': 'synthetic-resend-secret'}).encode()
                self.send_response(owner.code)
                if owner.code == 302:
                    self.send_header('Location', '/must-not-follow')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_port}/emails'
    def __enter__(self):
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self
    def __exit__(self, *_):
        self.server.shutdown(); self.server.server_close(); self.thread.join()


class EmailTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = {'accounts': [], 'timezone': 'UTC', 'schedule_enabled': False, 'unraid': {'enabled': True}, 'notify_success': True}
        atomic_json(self.root / 'settings.json', self.config)
        self.fields = {'provider': 'resend', 'from': 'backup@example.com', 'to': 'owner@example.com', 'secret': 'synthetic-resend-secret'}
    def configure(self):
        email_settings.save(self.root, self.fields)
        with patch('ilb.notify.transport', return_value='sent'):
            email_settings.test(self.root)
        email_settings.activate(self.root, True)
        return load_config(self.root)

    def test_resend_real_http_contract_idempotency_and_redirect_refusal(self):
        settings = self.configure()['email']
        with FakeEmail() as server, patch('ilb.notify.RESEND_URL', server.url):
            self.assertEqual(transport(settings, self.root, 'monthly report', 'complete report', 'a'*32), 'sent')
            path, headers, value = server.requests[0]
            self.assertEqual(path, '/emails')
            self.assertEqual(headers['Authorization'], 'Bearer synthetic-resend-secret')
            self.assertEqual(headers['Idempotency-Key'], 'ilb-'+'a'*32)
            self.assertEqual(value['text'], 'complete report')
            self.assertEqual(value['to'], ['owner@example.com'])
            server.code = 302
            result = transport(settings, self.root, 'test', 'body')
            self.assertIn('failed', result)
            self.assertEqual(len(server.requests), 2)
            server.code = 403
            self.assertNotIn('synthetic-resend-secret', transport(settings, self.root, 'test', 'body'))
            server.code = 429
            self.assertIn('limit', transport(settings, self.root, 'test', 'body'))

    def test_status_page_tolerates_worker_removing_message_during_render(self):
        self.configure()
        ident = email_queue.enqueue(self.root, 'test', 'body', 'test')
        with patch.object(Path, 'read_text', side_effect=FileNotFoundError):
            self.assertIsNone(email_queue.describe(self.root, ident))

    def test_settings_stage_test_confirm_and_preserve_legacy_preferences(self):
        email_settings.save(self.root, self.fields)
        saved = load_config(self.root)
        self.assertTrue(saved['unraid']['enabled'])
        key = self.root / saved['email_pending']['password_file']
        self.assertEqual(key.stat().st_mode & 0o777, 0o600)
        self.assertNotIn('synthetic-resend-secret', json.dumps(saved))
        with self.assertRaisesRegex(BackupError, 'successful test'):
            email_settings.activate(self.root, True)
        with patch('ilb.notify.transport', return_value='Resend rejected the email'):
            with self.assertRaises(BackupError): email_settings.test(self.root)
        self.assertTrue(load_config(self.root)['unraid']['enabled'])
        with patch('ilb.notify.transport', return_value='sent'): email_settings.test(self.root)
        with self.assertRaisesRegex(BackupError, 'Confirm'): email_settings.activate(self.root, False)
        email_settings.activate(self.root, True)
        saved = load_config(self.root)
        self.assertNotIn('unraid', saved)
        self.assertEqual(saved['notification_mode'], 'every_success')
        self.assertTrue(email_settings.migration_ready(self.root))
        fields = dict(self.fields, to='other@example.com', secret='')
        email_settings.save(self.root, fields)
        with self.assertRaisesRegex(BackupError, 'successful test'): email_settings.activate(self.root, True)

    def test_smtp_validation_private_reuse_tls_and_host_change_requires_password(self):
        fields = dict(self.fields, provider='smtp', host='smtp.example.com', port='465', security='tls', username='backup', secret='smtp secret')
        email_settings.save(self.root, fields)
        settings = load_config(self.root)['email_pending']
        with patch('ilb.notify.smtplib.SMTP_SSL') as smtp:
            smtp.return_value.__enter__.return_value.send_message.return_value = {}
            self.assertEqual(transport(settings, self.root, 'test', 'body'), 'sent')
            smtp.return_value.__enter__.return_value.login.assert_called_once_with('backup', 'smtp secret')
        email_settings.save(self.root, dict(fields, secret=''))
        self.assertEqual(load_config(self.root)['email_pending']['password_file'], settings['password_file'])
        with self.assertRaisesRegex(BackupError, 'password again'):
            email_settings.save(self.root, dict(fields, host='different.example.com', secret=''))
        for change in ({'from': 'a@example.com\r\nBcc:bad@example.com'}, {'security': 'none'}, {'host': 'https://smtp.example.com'}, {'port': '0'}):
            with self.assertRaises(BackupError): email_settings.save(self.root, dict(fields, **change))

    def test_durable_queue_retries_restart_and_records_acceptance(self):
        config = self.configure()
        ident = 'b'*32
        result = send(config, self.root, 'backup failed', 'private report', kind='failed', event_id=ident)
        self.assertTrue(result.startswith('queued for email'))
        self.assertFalse(email_settings.migration_ready(self.root))
        now = dt.datetime(2026, 12, 14, tzinfo=dt.timezone.utc)
        with patch('ilb.notify.transport', side_effect=['Resend delivery failed', 'sent']) as delivery:
            email_queue.drain(self.root, now)
            email_queue.drain(self.root, now+dt.timedelta(seconds=30))
            self.assertEqual(delivery.call_count, 1)
            # A new worker after restart reads persisted retry state.
            email_queue.drain(self.root, now+dt.timedelta(minutes=3))
            self.assertEqual(delivery.call_count, 2)
            self.assertEqual(delivery.call_args.args[-1], ident)
        self.assertEqual(email_queue.status(self.root, ident), 'sent')
        self.assertTrue(email_settings.migration_ready(self.root))
        send(config, self.root, 'backup failed', 'changed text', event_id=ident)
        self.assertEqual(list((self.root/'email-outbox').glob('*.json')), [])

    def test_changed_credentials_retry_immediately_and_disable_retains_queue(self):
        config = self.configure()
        send(config, self.root, 'problem', 'body')
        now = dt.datetime(2026, 12, 14, tzinfo=dt.timezone.utc)
        with patch('ilb.notify.transport', return_value='Resend rejected the email'):
            email_queue.drain(self.root, now)
        email_settings.save(self.root, dict(self.fields, secret='replacement-key'))
        with patch('ilb.notify.transport', return_value='sent'):
            email_settings.test(self.root)
        email_settings.activate(self.root, True)
        with patch('ilb.notify.transport', return_value='sent') as delivery:
            email_queue.drain(self.root, now+dt.timedelta(seconds=1))
            self.assertEqual(delivery.call_count, 1)
        send(load_config(self.root), self.root, 'another', 'body')
        with self.assertRaises(BackupError): email_settings.disable(self.root, False)
        email_settings.disable(self.root, True)
        with patch('ilb.notify.transport') as delivery:
            email_queue.drain(self.root)
            delivery.assert_not_called()
        self.assertEqual(len(list((self.root/'email-outbox').glob('*.json'))), 1)
        self.assertFalse(email_settings.migration_ready(self.root))

    def test_retired_host_flag_cannot_override_direct_email_or_create_host_events(self):
        config = self.configure()
        config['unraid'] = {'enabled': True}
        atomic_json(self.root / 'settings.json', config)
        self.assertTrue(send(config, self.root, 'test', 'body').startswith('queued for email'))
        self.assertFalse((self.root / 'unraid-outbox').exists())
        with patch('ilb.notify.transport', return_value='sent') as delivery:
            email_queue.drain(self.root)
        delivery.assert_called_once()
        self.assertEqual(list((self.root / 'email-outbox').glob('*.json')), [])

    def test_migration_keeps_all_accounts_and_retains_pending_until_durable(self):
        from ilb.reporting import _summary
        data = _summary(dict(self.config, notification_mode='monthly'), [], dt.datetime(2026,11,1,tzinfo=dt.timezone.utc), dt.datetime(2026,12,1,tzinfo=dt.timezone.utc), {}, dt.datetime(2026,12,1,tzinfo=dt.timezone.utc))
        item = {'name': 'Account', 'added_files': 3, 'added_bytes': 2000, 'verified': 1, 'failed': 0, 'unknown': 0, 'inactive_days': None, 'enabled': True}
        data['accounts'] = [dict(item, name='Account '+str(i)) for i in range(100)]
        atomic_json(self.root / 'unraid-outbox' / ('c'*32+'.json'), {'kind': 'summary', 'details': data})
        self.configure()
        self.assertFalse(email_settings.migration_ready(self.root))
        with patch('ilb.email_queue.atomic_json', side_effect=OSError('full')):
            with self.assertRaises(OSError): email_queue.drain(self.root)
        self.assertEqual(len(list(pending(self.root))), 1)
        with patch('ilb.notify.transport', return_value='sent') as delivery:
            email_queue.drain(self.root)
        self.assertIn('Account 99:', delivery.call_args.args[3])
        self.assertNotIn('see dashboard', delivery.call_args.args[3])
        self.assertEqual(list(pending(self.root)), [])
        self.assertTrue(email_settings.migration_ready(self.root))

    def test_email_worker_error_does_not_change_successful_cli_backup_exit_status(self):
        from ilb.__main__ import main
        with patch('sys.argv', ['ilb', '--config', str(self.root), 'run']), patch('signal.signal'), patch('ilb.__main__.run', return_value=True), patch('ilb.email_queue.drain', side_effect=OSError('private-error')), contextlib.redirect_stderr(io.StringIO()) as output:
            self.assertEqual(main(), 0)
        self.assertNotIn('private-error', output.getvalue())

    def test_actual_service_delivers_persisted_email_without_host_helper_after_restart(self):
        config = self.configure()
        atomic_json(self.root/'dashboard-auth.json', {'username': 'admin', 'password': 'synthetic-dashboard-password'})
        send(config, self.root, 'monthly report', 'Full report for every account', event_id='d'*32)
        with FakeEmail() as server:
            command = [sys.executable, '-c', "import ilb.notify; ilb.notify.RESEND_URL="+repr(server.url)+"; from ilb.__main__ import main; raise SystemExit(main())", '--config', str(self.root), 'serve']
            def start_and_wait(expect_send):
                process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    deadline = time.monotonic()+5
                    while time.monotonic()<deadline:
                        if process.poll() is not None:
                            self.fail('Synthetic service exited during email worker check')
                        if email_queue.receipt(self.root, 'd'*32):
                            break
                        time.sleep(.03)
                    self.assertIsNotNone(email_queue.receipt(self.root, 'd'*32))
                    if not expect_send:
                        time.sleep(.2)
                finally:
                    process.terminate()
                    process.wait(timeout=5)
            start_and_wait(True)
            self.assertEqual(len(server.requests), 1)
            start_and_wait(False)
            self.assertEqual(len(server.requests), 1)
            self.assertEqual(server.requests[0][2]['text'], 'Full report for every account')

    def test_delivery_does_not_hold_backup_lock_and_receipts_update_history(self):
        config = self.configure()
        with contextlib.closing(database(self.root)) as db:
            db.execute("INSERT INTO runs VALUES ('run','2026-12-14','2026-12-14','failed','[]','pending')")
            db.commit()
        send(config, self.root, 'failure', 'body', kind='failed', run_id='run')
        started, finish = threading.Event(), threading.Event()
        def slow(*_):
            started.set(); finish.wait(3); return 'sent'
        with patch('ilb.notify.transport', side_effect=slow):
            worker = threading.Thread(target=email_queue.drain, args=(self.root,))
            worker.start()
            self.assertTrue(started.wait(2))
            try:
                with lock(self.root):
                    result = send(config, self.root, 'another', 'body')
                    self.assertIn('queued', result)
            finally:
                finish.set(); worker.join(5)
        with contextlib.closing(database(self.root)) as db:
            self.assertIn('accepted by resend', db.execute("SELECT notification FROM runs WHERE id='run'").fetchone()[0])
