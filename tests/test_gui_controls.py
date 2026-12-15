# SPDX-License-Identifier: AGPL-3.0-only
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch

from ilb import accounts
from ilb.api import Client
from ilb.control import CURRENT, Controller, BackupStopped, job_state, request as request_control
from ilb.runner import archive_account, database, load_config, lock, run, run_engine, serve_schedule
from ilb.storage import BackupError, atomic_json, hashes, private_text
from tests.email_fixture import pending, accept, settings
from ilb.email_queue import enqueue
from ilb.web import make_server
from tests.test_mvp import FakeImmich, uid
from tests.http_session import login_cookie


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def wait_for(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.03)
    raise AssertionError('Condition not reached before timeout')


class GuiControlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.cfg = self.root / 'config'
        self.cfg.mkdir()
        (self.cfg / 'keys').mkdir()
        self.media = self.root / 'archive'
        self.media.mkdir()
        (self.media / '.immich-local-backup').write_text('marker')
        (self.cfg / 'keys/john.key').write_text('key-john')
        (self.cfg / 'keys/john.key').chmod(0o600)
        self.config = {'accounts': [{'name': 'john', 'url': 'https://example.invalid', 'key_file': 'keys/john.key'}],
                       'backup_root': str(self.media), 'destination_id': 'marker', 'minimum_free_bytes': 0,
                       'schedule_enabled': False, 'daily_at': '03:00', 'timezone': 'Atlantic/Reykjavik',
                       'email': settings()}
        self.save()
        self.server = None

    def save(self):
        atomic_json(self.cfg / 'settings.json', self.config)

    def tearDown(self):
        if self.server:
            self.server.stop_backup()
            self.server.shutdown()
            self.server.server_close()
            self.thread.join()
        self.temp.cleanup()

    def web(self, engine='unused'):
        self.server = make_server(self.cfg, 'dashboard-private', ('127.0.0.1', 0), engine)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        self.auth = login_cookie(self.url, 'admin', 'dashboard-private')
        _, page, _ = self.http('/')
        self.csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)

    def http(self, route, data=None, *, auth=True, headers=None, raw=None):
        h = {'Cookie': self.auth} if auth else {}
        if data is not None:
            raw = urllib.parse.urlencode(data).encode()
            h['Content-Type'] = 'application/x-www-form-urlencoded'
        h.update(headers or {})
        request = urllib.request.Request(self.url + route, data=raw, headers=h)
        try:
            response = urllib.request.build_opener(NoRedirect()).open(request, timeout=5)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            return response.status, response.read().decode(), response.headers

    def post(self, route, **data):
        return self.http(route, {'csrf': self.csrf, **data})

    def test_auth_csrf_origins_sizes_and_never_echo_keys(self):
        self.web()
        self.assertEqual(self.http('/accounts', auth=False)[0], 303)
        self.assertEqual(self.http('/accounts/add', {'name': 'jane', 'key': 'must-not-leak'}, auth=False)[0], 303)
        code, page, _ = self.http('/accounts/add', {'name': 'jane', 'key': 'must-not-leak'})
        self.assertEqual(code, 403)
        self.assertNotIn('must-not-leak', page)
        self.assertEqual(self.http('/jobs/start', {'csrf': self.csrf}, headers={'Origin': 'https://evil.invalid'})[0], 403)
        self.assertEqual(self.http('/accounts/add', raw=b'x' * 17000, headers={'Content-Type': 'application/x-www-form-urlencoded'})[0], 413)
        self.assertEqual(self.http('/accounts/add', raw=b'{}', headers={'Content-Type': 'application/json'})[0], 415)
        for path in ('/', '/accounts', '/settings', '/settings/notifications', '/settings/email', '/about'):
            code, page, headers = self.http(path)
            self.assertEqual(code, 200)
            self.assertNotIn('key-john', page)
            self.assertNotIn('dashboard-private', page)
            self.assertIn("form-action 'self'", headers['Content-Security-Policy'])
            self.assertEqual(headers["Referrer-Policy"], "same-origin")

    def test_settings_navigation_separates_tasks_and_saves_return_to_their_page(self):
        self.web()
        original = (self.cfg / 'settings.json').read_bytes()
        forms = {'/settings': '/settings/save', '/settings/notifications': '/settings/notifications',
                 '/settings/email': '/settings/email-save'}
        for path, action in forms.items():
            with self.subTest(path=path):
                self.assertEqual(self.http(path, auth=False)[0], 303)
                code, page, _ = self.http(path)
                self.assertEqual(code, 200)
                self.assertIn(f'href="{path}" aria-current="page"', page)
                self.assertIn('href="/settings" class="active"', page)
                self.assertIn(f'action="{action}"', page)
                for other in set(forms.values()) - {action}:
                    self.assertNotIn(f'action="{other}"', page)
                self.assertNotIn('http-equiv="refresh"', page)
        self.assertEqual((self.cfg / 'settings.json').read_bytes(), original)
        self.assertEqual(self.http('/settings/unknown')[0], 404)
        code, _, headers = self.post('/settings/save', daily_at='04:30', timezone='UTC')
        self.assertEqual((code, headers['Location']), (303, '/settings?message=saved'))
        code, _, headers = self.post('/settings/notifications', notification_mode='monthly', summary_weekday='4',
                                     activity_preferences='1', activity_enabled='on', no_new_media_days='45')
        self.assertEqual((code, headers['Location']), (303, '/settings/notifications?message=saved'))
        saved = load_config(self.cfg)
        self.assertEqual(saved['no_new_media_days'], 45)
        self.assertEqual(saved['summary_weekday'], 4)
        self.assertEqual(saved['email'], self.config['email'])
        self.assertEqual(saved['daily_at'], '04:30')
        code, page, _ = self.post('/settings/email-save', provider='resend', **{'from': 'invalid', 'to': 'owner@example.com'})
        self.assertEqual(code, 409)
        self.assertIn('href="/settings/email" aria-current="page"', page)
        self.assertNotIn('action="/settings/notifications"', page)

    def test_activity_warning_checkbox_preserves_off_and_validates_enabled_threshold(self):
        self.web()
        fields = dict(notification_mode='weekly', summary_weekday='4', activity_preferences='1',
                      activity_enabled='on', no_new_media_days='30')
        self.assertEqual(self.post('/settings/notifications', **fields)[0], 303)
        original = (self.cfg / 'settings.json').read_bytes()
        for value in ('0', '-1', '3651', '', 'not a number'):
            code, page, _ = self.post('/settings/notifications', **dict(fields, no_new_media_days=value))
            self.assertEqual(code, 409)
            self.assertIn('href="/settings/notifications" aria-current="page"', page)
            self.assertEqual((self.cfg / 'settings.json').read_bytes(), original)
        fields.pop('activity_enabled')
        fields['no_new_media_days'] = 'ignored while off'
        self.assertEqual(self.post('/settings/notifications', **fields)[0], 303)
        self.assertEqual(load_config(self.cfg)['no_new_media_days'], 0)
        self.assertEqual(load_config(self.cfg)['summary_weekday'], 4)
        page = self.http('/settings/notifications')[1]
        self.assertIn('id="activity-enabled" type="checkbox" name="activity_enabled">', page)
        self.assertNotIn('<details', page)

    def test_build_version_appears_on_login_and_below_sign_out_on_all_pages(self):
        self.web()
        with patch('ilb.web.__version__', '0.1.0-beta.9<build>'):
            code, page, _ = self.http('/login', auth=False)
            self.assertEqual(code, 200)
            self.assertIn('Version 0.1.0-beta.9&lt;build&gt;', page)
            self.assertNotIn('Version 0.1.0-beta.9<build>', page)
            for path in ('/', '/accounts', '/settings', '/settings/notifications', '/settings/email', '/about'):
                page = self.http(path)[1]
                self.assertRegex(page, r'Sign out</button></form><p class="app-version">Version 0.1.0-beta.9&lt;build&gt;</p></aside>')

    def test_add_disable_and_replace_keys_without_leak_or_identity_change(self):
        with FakeImmich() as source:
            self.config['accounts'][0]['url'] = source.url
            self.save()
            self.web()
            self.assertEqual(self.post('/accounts/add', name='John Doe', url=source.url, key='private-alex')[0], 303)
            self.assertEqual(private_text(self.cfg / 'keys/John Doe.key'), 'private-alex')
            self.assertEqual((self.cfg / 'keys/John Doe.key').stat().st_mode & 0o777, 0o600)
            page = self.http('/accounts')[1]
            self.assertIn('John Doe', page)
            self.assertNotIn('private-alex', page)
            self.assertEqual(self.post('/accounts/add', name='john doe', url=source.url, key='duplicate-private')[0], 409)
            self.assertFalse((self.cfg / 'keys/john doe.key').exists())
            self.assertEqual(self.post('/accounts/enable', name='John Doe', enabled='false')[0], 303)
            saved = json.loads((self.cfg / 'settings.json').read_text())
            self.assertFalse(saved['accounts'][1]['enabled'])
            sentinel = self.media / 'john/2020/photo.jpg'
            sentinel.parent.mkdir(parents=True)
            sentinel.write_bytes(b'keep original')
            atomic_json(self.media / 'john/.ilb/identity.json', {'server': Client(source.url, 'x').base, 'user_id': uid('key-john')})
            self.assertEqual(self.post('/accounts/key', name='john', key='someone-else')[0], 409)
            self.assertEqual(private_text(self.cfg / 'keys/john.key'), 'key-john')
            self.assertEqual(sentinel.read_bytes(), b'keep original')
            # An actual rotated key resolves to the same stable user ID.
            with patch('ilb.accounts.Client.identity', return_value=uid('key-john')):
                self.assertEqual(self.post('/accounts/key', name='john', key='rotated-private')[0], 303)
            self.assertEqual(private_text(self.cfg / 'keys/john.key'), 'rotated-private')
            self.assertNotIn('rotated-private', self.http('/accounts')[1])

    def test_account_validation_failures_do_not_save_keys(self):
        self.web()
        for name, url in (('../escape', 'https://example.invalid'), ('john', 'https://example.invalid'), ('jane', 'https://example.invalid/?key=secret')):
            code, page, _ = self.post('/accounts/add', name=name, url=url, key='new-private-key')
            self.assertEqual(code, 409)
            self.assertNotIn('new-private-key', page)
        self.assertEqual(len(json.loads((self.cfg / 'settings.json').read_text())['accounts']), 1)
        self.assertFalse((self.cfg / 'keys/jane.key').exists())

    def test_remove_requires_confirmation_auth_and_idle_backup_and_keeps_archives_and_history(self):
        self.config['schedule_enabled'] = True
        self.save()
        files = {'john/2020/photo.jpg': b'original photo', 'john/2020/video.mp4': b'original video',
                 'john/2020/photo.jpg.json': b'original metadata', 'john/.ilb/latest.json': b'original manifest'}
        for relative, data in files.items():
            path = self.media / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        with contextlib.closing(database(self.cfg)) as db:
            db.execute("INSERT INTO runs VALUES ('previous','2026-12-08','2026-12-08','verified','[]','not needed')")
            db.commit()
        self.web()
        original = (self.cfg / 'settings.json').read_bytes()
        values = {'csrf': self.csrf, 'name': 'john', 'confirm': 'remove'}
        self.assertEqual(self.http('/accounts/remove', values, auth=False)[0], 303)
        self.assertEqual(self.http('/accounts/remove', {'name': 'john', 'confirm': 'remove'})[0], 403)
        self.assertEqual(self.http('/accounts/remove', values, headers={'Origin': 'https://evil.invalid'})[0], 403)
        self.assertEqual(self.http('/accounts/remove')[0], 404)
        self.assertEqual(self.post('/accounts/remove', name='john')[0], 409)
        self.assertEqual(self.post('/accounts/remove', name='absent', confirm='remove')[0], 409)
        with lock(self.cfg):
            self.assertEqual(self.post('/accounts/remove', name='john', confirm='remove')[0], 409)
        self.assertEqual((self.cfg / 'settings.json').read_bytes(), original)
        self.assertEqual(private_text(self.cfg / 'keys/john.key'), 'key-john')
        code, _, headers = self.post('/accounts/remove', name='john', confirm='remove')
        self.assertEqual(code, 303)
        self.assertEqual(headers['Location'], '/accounts?message=removed')
        self.assertFalse((self.cfg / 'keys/john.key').exists())
        saved = load_config(self.cfg)
        self.assertEqual(saved['accounts'], [])
        self.assertFalse(saved['schedule_enabled'])
        for route in ('/', '/accounts', '/settings', '/about'):
            self.assertEqual(self.http(route)[0], 200)
        self.assertIn('No accounts configured', self.http('/accounts')[1])
        self.assertEqual(self.post('/jobs/start')[0], 409)
        for relative, data in files.items():
            self.assertEqual((self.media / relative).read_bytes(), data)
        with contextlib.closing(database(self.cfg)) as db:
            self.assertEqual(db.execute('SELECT id,status FROM runs').fetchall(), [('previous', 'verified')])
        self.assertEqual(self.post('/accounts/add', name='John Doe', url='https://example.invalid', key='new-private')[0], 303)
        self.assertEqual(load_config(self.cfg)['accounts'][0]['name'], 'John Doe')

    def test_failed_account_removal_commit_keeps_the_key_and_configuration(self):
        original = (self.cfg / 'settings.json').read_bytes()
        with patch('ilb.accounts.atomic_json', side_effect=OSError('synthetic storage failure')):
            with self.assertRaises(OSError):
                accounts.remove(self.cfg, 'john')
        self.assertEqual((self.cfg / 'settings.json').read_bytes(), original)
        self.assertEqual(private_text(self.cfg / 'keys/john.key'), 'key-john')

    def test_removal_preserves_shared_and_unmanaged_key_paths(self):
        self.config['accounts'].append({'name': 'Jane Doe', 'url': 'https://example.invalid', 'key_file': 'keys/john.key'})
        self.save()
        accounts.remove(self.cfg, 'john')
        self.assertEqual(private_text(self.cfg / 'keys/john.key'), 'key-john')
        saved = load_config(self.cfg)
        self.assertEqual(saved['accounts'][0]['name'], 'Jane Doe')
        accounts.remove(self.cfg, 'Jane Doe')
        self.assertFalse((self.cfg / 'keys/john.key').exists())
        # A manually configured key path must not let removal unlink app state.
        self.config['accounts'] = [{'name': 'custom', 'url': 'https://example.invalid', 'key_file': 'settings.json'}]
        self.save()
        accounts.remove(self.cfg, 'custom')
        self.assertTrue((self.cfg / 'settings.json').is_file())
        self.assertEqual(load_config(self.cfg)['accounts'], [])

    def test_readded_removed_label_cannot_reassign_a_retained_archive_identity(self):
        with FakeImmich() as source:
            self.config['accounts'][0]['url'] = source.url
            self.save()
            sentinel = self.media / 'john/2020/photo.jpg'
            sentinel.parent.mkdir(parents=True)
            sentinel.write_bytes(b'retained original')
            atomic_json(self.media / 'john/.ilb/identity.json', {'server': Client(source.url, 'x').base, 'user_id': uid('key-john')})
            accounts.remove(self.cfg, 'john')
            accounts.add(self.cfg, 'john', source.url, 'different-account-key')
            saved = load_config(self.cfg)
            with self.assertRaisesRegex(BackupError, 'identity changed'):
                archive_account(saved, self.cfg, saved['accounts'][0], 'unused', 'readded')
            self.assertEqual(sentinel.read_bytes(), b'retained original')
            self.assertEqual(source.downloads, 0)

    def test_cli_can_add_an_account_after_the_last_account_is_removed(self):
        from ilb.__main__ import add_account
        accounts.remove(self.cfg, 'john')
        with patch('builtins.input', side_effect=['John Doe', 'https://example.invalid']) as prompt, \
                patch('getpass.getpass', return_value='new-private'), contextlib.redirect_stdout(io.StringIO()):
            add_account(self.cfg)
        self.assertIn('https://x.pixelunion.eu', prompt.call_args.args[0])
        saved = load_config(self.cfg)
        self.assertEqual(saved['accounts'][0]['name'], 'John Doe')
        self.assertFalse(saved['schedule_enabled'])

    def test_removal_does_not_allow_case_colliding_retained_archive_labels(self):
        sentinel = self.media / 'john/photo.jpg'
        sentinel.parent.mkdir()
        sentinel.write_bytes(b'retained original')
        accounts.remove(self.cfg, 'john')
        with self.assertRaisesRegex(BackupError, 'different letter case'):
            accounts.add(self.cfg, 'John', 'https://example.invalid', 'different-key')
        self.assertEqual(sentinel.read_bytes(), b'retained original')
        self.assertFalse((self.cfg / 'keys/John.key').exists())

    def test_busy_configuration_changes_refused_and_schedule_validation(self):
        self.web()
        original = (self.cfg / 'settings.json').read_bytes()
        with lock(self.cfg):
            self.assertEqual(self.post('/accounts/add', name='jane', url='https://example.invalid', key='private')[0], 409)
            self.assertEqual(self.post('/accounts/enable', name='john', enabled='false')[0], 409)
            self.assertEqual(self.post('/settings/save', daily_at='04:00', timezone='UTC')[0], 409)
            self.assertEqual(self.post('/jobs/start')[0], 409)
        self.assertEqual((self.cfg / 'settings.json').read_bytes(), original)
        self.assertEqual(self.post('/settings/save', daily_at='04:00', timezone='Not/AZone')[0], 409)
        self.assertEqual(self.post('/settings/save', daily_at='24:00', timezone='UTC')[0], 409)
        self.assertEqual(self.post('/settings/save', daily_at='04:30', timezone='Atlantic/Reykjavik', schedule_enabled='on')[0], 303)
        saved = json.loads((self.cfg / 'settings.json').read_text())
        self.assertEqual(saved['daily_at'], '04:30')
        self.assertTrue(saved['schedule_enabled'])
        self.assertIn('content="30;url=/"', self.http('/')[1])
        self.assertNotIn('http-equiv="refresh"', self.http('/settings')[1])
        self.assertEqual(saved['email'], self.config['email'])  # Backup schedule preserves notification preferences.
        self.assertEqual(self.post('/settings/test-notification')[0], 303)
        self.assertEqual(list(pending(self.cfg))[0][1]['kind'], 'test')

    def test_notification_preferences_and_account_overrides_authenticated_and_locked(self):
        self.config['unraid'] = {'enabled': True}  # Retired metadata cannot gate direct email.
        self.config.update(summary_at='09:15', notification_started_at='2026-01-01T00:00:00+00:00', summary_weekday=2, notification_mode='monthly')
        self.save()
        self.web()
        fields = dict(notification_mode='monthly', summary_weekday='2', no_new_media_days='30')
        self.assertEqual(self.post('/settings/notifications', **fields)[0], 303)
        saved = load_config(self.cfg)
        self.assertEqual(saved['notification_mode'], 'monthly')
        self.assertEqual(saved['no_new_media_days'], 30)
        self.assertNotIn('summary_at', saved)
        self.assertEqual(saved['notification_started_at'], '2026-01-01T00:00:00+00:00')
        self.assertEqual(self.post('/settings/save', daily_at='04:30', timezone='UTC')[0], 303)
        self.assertEqual(load_config(self.cfg)['notification_mode'], 'monthly')
        with lock(self.cfg):
            self.assertEqual(self.post('/settings/notifications', **fields)[0], 409)
            self.assertEqual(self.post('/accounts/activity', name='john', days='7')[0], 409)
            page = self.http('/settings/email')[1]
            test_form = re.search(r'<form[^>]+action="/settings/test-notification"[^>]*>(.*?)</form>', page, re.S).group(1)
            self.assertNotIn('disabled', test_form)
            self.assertEqual(self.post('/settings/test-notification')[0], 303)
        self.assertEqual(self.post('/accounts/activity', name='john', days='7')[0], 303)
        self.assertEqual(load_config(self.cfg)['accounts'][0]['no_new_media_days'], 7)
        self.assertEqual(self.post('/accounts/activity', name='john', days='')[0], 303)
        self.assertNotIn('no_new_media_days', load_config(self.cfg)['accounts'][0])
        self.assertEqual(self.post('/accounts/activity', name='john', days='-1')[0], 409)
        fields['summary_weekday'] = '7'
        self.assertEqual(self.post('/settings/notifications', **fields)[0], 409)
        page = self.http('/settings/notifications')[1]
        self.assertNotIn('name="summary_at"', page)
        self.assertIn('Sent at 00:00 on the first of each month', page)
        self.assertIn('<option value="monthly" selected>Monthly</option>', page)
        self.assertNotIn('Unraid host notifications', page)
        self.assertNotIn('Update the Unraid notification helper', page)
        self.assertIn('No reports', page)
        self.assertNotIn('key-john', page)
        self.assertEqual(self.http('/settings/notifications', fields, auth=False)[0], 303)
        self.assertEqual(self.http('/settings/notifications', fields)[0], 403)

    def test_summary_dispatch_status_changes_after_email_acceptance(self):
        self.web()
        ident = 'a' * 32
        enqueue(self.cfg, 'activity warning', 'john: no new originals', 'activity', event_id=ident)
        atomic_json(self.cfg / 'notification-state.json', {'accounts': {}, 'sent': {}, 'attempts': {},
                    'last_delivery': {'kind': 'activity', 'event_id': ident, 'at': '2026-12-13T10:00:00+00:00', 'result': 'queued for email'}})
        self.assertIn('queued for email', self.http('/settings/email')[1])
        accept(self.cfg)
        page = self.http('/settings/email')[1]
        self.assertIn('accepted by smtp (email receipt not confirmed)', page)
        self.assertNotIn('Last summary or activity dispatch: queued', page)

    def test_resend_setup_migration_is_private_and_requires_received_test(self):
        from tests.test_email_delivery import FakeEmail
        from ilb.email_settings import migration_ready
        self.web()
        fields = {'provider': 'resend', 'from': 'backup@example.com', 'to': 'owner@example.com', 'secret': 'synthetic-resend-secret'}
        self.assertEqual(self.http('/settings/email-save', fields, auth=False)[0], 303)
        self.assertEqual(self.http('/settings/email-save', fields)[0], 403)
        with lock(self.cfg):
            self.assertEqual(self.post('/settings/email-save', **fields)[0], 409)
        self.assertEqual(self.post('/settings/email-save', **fields)[0], 303)
        saved = load_config(self.cfg)
        self.assertEqual(saved['email'], self.config['email'])
        self.assertEqual((self.cfg / saved['email_pending']['password_file']).stat().st_mode & 0o777, 0o600)
        page = self.http('/settings/email')[1]
        self.assertNotIn(fields['secret'], page)
        self.assertIn('action="/settings/email-test"', page)
        self.assertNotIn('action="/settings/test-notification"', page)
        self.assertEqual(self.post('/settings/email-activate', confirm='received')[0], 409)
        with FakeEmail(403) as source, patch('ilb.notify.RESEND_URL', source.url):
            code, page, _ = self.post('/settings/email-test')
            self.assertEqual(code, 409)
            self.assertNotIn(fields['secret'], page)
            self.assertEqual(load_config(self.cfg)['email'], self.config['email'])
            source.code = 200
            self.assertEqual(self.post('/settings/email-test')[0], 303)
        self.assertEqual(self.post('/settings/email-activate')[0], 409)
        self.assertEqual(self.post('/settings/email-activate', confirm='received')[0], 303)
        self.assertNotIn('unraid', load_config(self.cfg))
        self.assertTrue(migration_ready(self.cfg))
        self.assertIn('To owner@example.com', self.http('/settings/email')[1])
        self.assertEqual(self.post('/settings/notifications', notification_mode='monthly', summary_at='09:00', summary_weekday='0', no_new_media_days='30')[0], 303)
        self.assertEqual(self.post('/settings/test-notification')[0], 303)
        self.assertFalse(migration_ready(self.cfg))
        from ilb.email_queue import drain
        with patch('ilb.notify.transport', return_value='sent'):
            drain(self.cfg)
        self.assertTrue(migration_ready(self.cfg))

    def test_smtp_setup_form_preserves_credentials_and_reports_delivery_failure(self):
        from ilb.email_queue import drain
        self.web()
        fields = {'provider': 'smtp', 'from': 'backup@example.com', 'to': 'owner@example.com',
                  'host': 'smtp.example.com', 'port': '587', 'security': 'starttls', 'username': 'backup', 'secret': 'smtp-private-password'}
        self.assertEqual(self.post('/settings/email-save', **dict(fields, host='https://smtp.invalid'))[0], 409)
        self.assertNotIn('email_pending', load_config(self.cfg))
        self.assertEqual(self.post('/settings/email-save', **fields)[0], 303)
        with patch('ilb.notify.smtplib.SMTP') as smtp:
            smtp.return_value.__enter__.return_value.send_message.return_value = {}
            self.assertEqual(self.post('/settings/email-test')[0], 303)
        self.assertEqual(self.post('/settings/email-activate', confirm='received')[0], 303)
        self.assertEqual(self.post('/settings/test-notification')[0], 303)
        with patch('ilb.notify.transport', return_value='Email delivery failed; check SMTP configuration/connectivity'):
            drain(self.cfg)
        page = self.http('/settings/email')[1]
        self.assertIn('Email delivery failed', page)
        self.assertNotIn(fields['secret'], page)
        self.assertEqual(self.post('/settings/email-save', **dict(fields, secret=''))[0], 303)
        self.assertNotIn(fields['secret'], self.http('/settings/email')[1])
        self.assertEqual(self.post('/settings/email-disable')[0], 409)
        self.assertEqual(self.post('/settings/email-disable', confirm='disable')[0], 303)
        self.assertFalse(load_config(self.cfg)['email']['enabled'])

    def test_test_connection_is_read_only_and_reports_scope_limit(self):
        with FakeImmich() as source:
            self.config['accounts'][0]['url'] = source.url
            self.save()
            self.web()
            code, _, headers = self.http('/accounts/test', {'csrf': self.csrf, 'name': 'john'}, headers={'Origin': self.url})
            self.assertEqual(code, 303)
            self.assertEqual(headers['Location'], '/accounts?message=connection')
            code, page, _ = self.http(headers['Location'])
            self.assertEqual(code, 200)
            self.assertIn('Original-download access will be checked during backup', page)
            self.assertEqual(source.downloads, 0)
            self.assertTrue(all(p in ('/api/users/me', '/api/search/metadata') for _, p in source.requests))

    def test_weekly_schedule_form_saves_days_and_rejects_incomplete_settings(self):
        self.web()
        base = dict(daily_at='04:30', timezone='Atlantic/Reykjavik', schedule_enabled='on', schedule_frequency='weekly')
        original = (self.cfg / 'settings.json').read_bytes()
        self.assertEqual(self.post('/settings/save', **base)[0], 409)
        self.assertEqual((self.cfg / 'settings.json').read_bytes(), original)
        self.assertEqual(self.post('/settings/save', **{**base, 'schedule_frequency': 'unknown'})[0], 409)
        self.assertEqual(self.post('/settings/save', **base, weekday_0='on', weekday_3='on')[0], 303)
        saved = json.loads((self.cfg / 'settings.json').read_text())
        self.assertEqual(saved['schedule_days'], [0, 3])
        self.assertEqual(saved['schedule_frequency'], 'weekly')
        page = self.http('/settings')[1]
        self.assertIn('<option value="weekly" selected>', page)
        self.assertIn('name="weekday_0" checked', page)
        self.assertIn('name="weekday_3" checked', page)
        self.assertNotIn('name="weekday_1" checked', page)
        self.assertIn('Weekly: Monday, Thursday', self.http('/')[1])
        self.assertNotIn('http-equiv="refresh"', page)
        self.assertEqual(self.post('/settings/save', **base, **{f'weekday_{day}': 'on' for day in range(7)})[0], 303)
        self.assertEqual(json.loads((self.cfg / 'settings.json').read_text())['schedule_days'], list(range(7)))
        self.assertEqual(self.post('/settings/save', **{**base, 'schedule_frequency': 'daily'})[0], 303)
        self.assertEqual(json.loads((self.cfg / 'settings.json').read_text())['schedule_frequency'], 'daily')

    def test_gui_job_pause_resume_stop_and_restart_preserve_downloaded_bytes(self):
        engine = self.root / 'engine'
        engine.write_text("#!/usr/bin/env python3\nimport os,time,pathlib\np=pathlib.Path(os.environ['IMMICH_DIR'])/'saved.part'\nf=p.open('ab',buffering=0)\nwhile True:\n f.write(b'x'*100)\n time.sleep(.02)\n")
        engine.chmod(0o700)
        with FakeImmich() as source:
            self.config['accounts'][0]['url'] = source.url
            self.save()
            self.web(str(engine))
            self.assertEqual(self.post('/jobs/start')[0], 303)
            target = self.media / 'john/saved.part'
            wait_for(lambda: target.exists() and target.stat().st_size >= 100)
            state = job_state(self.cfg)
            self.assertEqual(self.post('/jobs/start')[0], 409)
            self.assertEqual(self.post('/jobs/pause', run=state['run'])[0], 303)
            wait_for(lambda: job_state(self.cfg)['state'] == 'paused')
            size = target.stat().st_size
            time.sleep(0.2)
            self.assertEqual(target.stat().st_size, size)
            page = self.http('/')[1]
            self.assertIn('Resume', page)
            self.assertIn('http-equiv="refresh"', page)
            self.assertEqual(self.post('/jobs/resume', run=state['run'])[0], 303)
            wait_for(lambda: target.stat().st_size > size)
            self.assertEqual(self.post('/jobs/pause', run=state['run'])[0], 303)
            wait_for(lambda: job_state(self.cfg)['state'] == 'paused')
            self.assertEqual(self.post('/jobs/stop', run=state['run'])[0], 303)
            wait_for(lambda: job_state(self.cfg)['state'] == 'stopped')
            with contextlib.closing(database(self.cfg)) as db:
                wait_for(lambda: db.execute('SELECT status FROM runs ORDER BY started DESC LIMIT 1').fetchone()[0] == 'stopped')
            self.assertTrue(target.exists())
            self.assertGreater(target.stat().st_size, 0)
            events = wait_for(lambda: [event for _, event in pending(self.cfg) if event['kind'] == 'stopped'])
            self.assertEqual(events[0]['run_id'], state['run'])
            self.assertEqual(self.post('/jobs/resume', run=state['run'])[0], 409)
            wait_for(lambda: self.post('/jobs/start')[0] == 303)
            wait_for(lambda: job_state(self.cfg)['run'] != state['run'])
            new = job_state(self.cfg)
            self.assertEqual(self.post('/jobs/stop', run=state['run'])[0], 409)
            self.assertEqual(self.post('/jobs/stop', run=new['run'])[0], 303)
            wait_for(lambda: job_state(self.cfg)['state'] == 'stopped')

    def test_pause_and_stop_during_hashing_and_api_use_run_scoped_controls(self):
        target = self.root / 'large.bin'
        target.write_bytes(b'x' * 1024 * 1024 * 3)
        controller = Controller(self.cfg, 'current')
        request_control(self.cfg, 'current', 'pause')
        ended = threading.Event()
        def verify():
            context = CURRENT.set(controller)
            try:
                hashes(target)
            except BackupStopped:
                ended.set()
            finally:
                CURRENT.reset(context)
        thread = threading.Thread(target=verify)
        thread.start()
        wait_for(lambda: job_state(self.cfg)['state'] == 'paused')
        self.assertFalse(ended.is_set())
        request_control(self.cfg, 'current', 'stop')
        thread.join(3)
        self.assertTrue(ended.is_set())
        self.assertEqual(target.stat().st_size, 3 * 1024 * 1024)
        # A delayed request from an old page never stops a later job.
        fresh = Controller(self.cfg, 'fresh')
        context = CURRENT.set(fresh)
        try:
            fresh.checkpoint(force=True)
            with self.assertRaises(BackupError):
                request_control(self.cfg, 'current', 'stop')
        finally:
            CURRENT.reset(context)

    def test_disabled_accounts_never_back_up_and_disabled_schedule_stays_idle(self):
        self.config['accounts'][0]['enabled'] = False
        self.save()
        with self.assertRaisesRegex(BackupError, 'No enabled'):
            run(self.cfg, 'unused')
        self.web()
        self.assertEqual(self.post('/jobs/start')[0], 409)
        self.config['accounts'][0]['enabled'] = True
        self.save()
        class OneLoop:
            done = False
            def is_set(self): return self.done
            def wait(self, _): self.done = True
        with patch('ilb.runner.run') as execute:
            serve_schedule(self.cfg, 'unused', OneLoop())
            execute.assert_not_called()

    def test_paused_time_does_not_exhaust_downloader_timeout(self):
        engine = self.root / 'timed-engine'
        engine.write_text("#!/usr/bin/env python3\nimport os,time,pathlib\np=pathlib.Path(os.environ['IMMICH_DIR'])\n(p/'started').touch()\ntime.sleep(1)\n(p/'done').touch()\n")
        engine.chmod(0o700)
        controller = Controller(self.cfg, 'timed')
        failures = []
        def execute():
            context = CURRENT.set(controller)
            try:
                run_engine(str(engine), {'url': 'https://example.invalid'}, 'private', self.media, 1.5)
            except BaseException as exc:
                failures.append(exc)
            finally:
                CURRENT.reset(context)
        thread = threading.Thread(target=execute)
        thread.start()
        wait_for(lambda: (self.media / 'started').exists())
        request_control(self.cfg, 'timed', 'pause')
        wait_for(lambda: job_state(self.cfg)['state'] == 'paused')
        time.sleep(1.6)
        self.assertTrue(thread.is_alive())
        request_control(self.cfg, 'timed', 'resume')
        thread.join(3)
        self.assertEqual(failures, [])
        self.assertFalse(thread.is_alive())
        self.assertTrue((self.media / 'done').exists())

    def test_container_shutdown_stops_a_paused_gui_job_cleanly(self):
        engine = self.root / 'service-engine'
        engine.write_text("#!/usr/bin/env python3\nimport os,time,pathlib\np=pathlib.Path(os.environ['IMMICH_DIR'])/'retained.part'\nf=p.open('ab',buffering=0)\nwhile True:\n f.write(b'x')\n time.sleep(.02)\n")
        engine.chmod(0o700)
        dashboard = self.cfg / 'dashboard-token'
        dashboard.write_text('dashboard-private')
        dashboard.chmod(0o600)
        with FakeImmich() as source:
            self.config['accounts'][0]['url'] = source.url
            self.save()
            process = subprocess.Popen([sys.executable, '-m', 'ilb', '--config', str(self.cfg), '--engine', str(engine), 'serve'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                self.url = 'http://127.0.0.1:8080'
                def ready():
                    try:
                        self.auth = login_cookie(self.url, 'backup', 'dashboard-private')
                        return self.http('/')[1]
                    except OSError:
                        return None
                page = wait_for(ready)
                self.csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
                self.assertEqual(self.post('/jobs/start')[0], 303)
                partial = self.media / 'john/retained.part'
                wait_for(lambda: partial.exists() and partial.stat().st_size > 0)
                state = job_state(self.cfg)
                self.assertEqual(self.post('/jobs/pause', run=state['run'])[0], 303)
                wait_for(lambda: job_state(self.cfg)['state'] == 'paused')
                process.terminate()
                process.wait(timeout=10)
                self.assertEqual(job_state(self.cfg)['state'], 'stopped')
                self.assertTrue(partial.exists())
                size = partial.stat().st_size
                time.sleep(.15)
                self.assertEqual(partial.stat().st_size, size)
                with contextlib.closing(database(self.cfg)) as db:
                    self.assertEqual(db.execute('SELECT status FROM runs').fetchone()[0], 'stopped')
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=3)

    @unittest.skipUnless(os.environ.get('ILB_TEST_ENGINE'), 'Set ILB_TEST_ENGINE')
    def test_gui_run_real_engine_completes_and_preserves_old_configuration(self):
        with FakeImmich() as source:
            self.config['accounts'][0]['url'] = source.url
            self.save()
            self.web(os.environ['ILB_TEST_ENGINE'])
            self.assertEqual(self.post('/jobs/start')[0], 303)
            wait_for(lambda: job_state(self.cfg) and job_state(self.cfg)['state'] == 'verified')
            wait_for(lambda: source.downloads == 3)
            page = self.http('/')[1]
            self.assertIn('Verified', page)
            self.assertIn('3 originals', page)
            self.assertNotIn('key-john', page)
            self.assertEqual(len(json.loads((self.cfg / 'settings.json').read_text())['accounts']), 1)
