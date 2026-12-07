# SPDX-License-Identifier: AGPL-3.0-only
import base64
import contextlib
import json
import os
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch

from ilb.setup import dashboard_credentials, dashboard_token, initialize, saved_credentials
from ilb.storage import BackupError, atomic_json, private_text
from ilb.runner import lock
from ilb.web import make_server


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = self.root / 'config'
        self.archive = self.root / 'archive'
        self.config.mkdir()
        self.archive.mkdir()
        with patch.dict(os.environ, {'ILB_SETUP_PASSWORD': 'first-use-password'}):
            self.token = dashboard_token(self.config)

    def tearDown(self):
        self.temp.cleanup()

    def test_existing_password_is_preserved_and_shared_default_is_created_once(self):
        with patch.dict(os.environ, {'ILB_SETUP_PASSWORD': 'changed-in-unraid'}):
            self.assertEqual(dashboard_token(self.config), self.token)
            self.assertNotIn('ILB_SETUP_PASSWORD', os.environ)
        other = self.root / 'other'
        notices = []
        with patch.dict(os.environ, {'ILB_SETUP_PASSWORD': ''}):
            username, password = dashboard_credentials(other, on_default=lambda u,p: notices.append((u,p)))
            self.assertEqual(username, 'backup')
            self.assertEqual(password, 'immich-backup')
            self.assertEqual(dashboard_credentials(other, on_default=lambda u,p: notices.append((u,p))), (username,password))
        self.assertEqual(notices, [(username,password)])
        self.assertEqual((other / 'dashboard-token').stat().st_mode & 0o777, 0o600)
        foreign = self.root / 'foreign'
        foreign.mkdir()
        (foreign / 'foreign-file').write_bytes(b'preserve')
        with patch.dict(os.environ, {'ILB_SETUP_PASSWORD': 'first-use-password'}):
            with self.assertRaisesRegex(BackupError, 'other data'):
                dashboard_token(foreign)
        self.assertFalse((foreign / 'dashboard-token').exists())

    def test_missing_login_on_existing_library_requires_explicit_recovery(self):
        initialize(self.config, self.archive, 'primary', 'https://example.invalid', 'private-key')
        (self.config / 'dashboard-token').unlink()
        with patch.dict(os.environ, {'ILB_ADMIN_PASSWORD': '', 'ILB_ADMIN_USERNAME': '', 'ILB_SETUP_PASSWORD': ''}):
            with self.assertRaisesRegex(BackupError, 'credentials are missing'):
                dashboard_credentials(self.config)
        self.assertFalse((self.config / 'dashboard-token').exists())
        self.assertFalse((self.config / 'dashboard-auth.json').exists())
        with patch.dict(os.environ, {'ILB_ADMIN_PASSWORD': 'explicit-recovery-password'}):
            self.assertEqual(dashboard_credentials(self.config), ('backup', 'explicit-recovery-password'))

    def test_first_setup_saves_private_key_and_defaults_schedule_off(self):
        initialize(self.config, self.archive, 'primary', 'https://example.invalid', 'private-api-key')
        saved = json.loads((self.config / 'settings.json').read_text())
        self.assertFalse(saved['schedule_enabled'])
        self.assertEqual(saved['accounts'][0]['name'], 'primary')
        self.assertEqual(private_text(self.config / saved['accounts'][0]['key_file']), 'private-api-key')
        self.assertEqual((self.archive / '.immich-local-backup').read_text().strip(), saved['destination_id'])
        with self.assertRaisesRegex(BackupError, 'already complete'):
            initialize(self.config, self.archive, 'other', 'https://example.invalid', 'other-api-key')
        self.assertEqual(private_text(self.config / 'dashboard-token'), self.token)

    def test_custom_admin_first_start_and_blank_restart_preserve_credentials(self):
        fresh = self.root / 'fresh'
        with patch.dict(os.environ, {'ILB_ADMIN_USERNAME': 'tomas.admin', 'ILB_ADMIN_PASSWORD': 'custom-private-password'}):
            self.assertEqual(dashboard_credentials(fresh), ('tomas.admin', 'custom-private-password'))
            self.assertNotIn('ILB_ADMIN_PASSWORD', os.environ)
            self.assertNotIn('ILB_ADMIN_USERNAME', os.environ)
        auth = fresh / 'dashboard-auth.json'
        self.assertEqual(auth.stat().st_mode & 0o777, 0o600)
        self.assertFalse((fresh / 'dashboard-token').exists())
        before = auth.read_bytes(), auth.stat().st_mtime_ns
        with patch.dict(os.environ, {'ILB_ADMIN_USERNAME': '', 'ILB_ADMIN_PASSWORD': '', 'ILB_SETUP_PASSWORD': ''}):
            self.assertEqual(dashboard_credentials(fresh), ('tomas.admin', 'custom-private-password'))
        self.assertEqual((auth.read_bytes(), auth.stat().st_mtime_ns), before)
        initialize(fresh, self.archive, 'primary', 'https://example.invalid', 'private-api-key')
        self.assertTrue((fresh / 'settings.json').exists())

    def test_admin_rotation_preserves_library_settings_and_commits_pair_atomically(self):
        initialize(self.config, self.archive, 'primary', 'https://example.invalid', 'private-api-key')
        settings = (self.config / 'settings.json').read_bytes()
        marker = (self.archive / '.immich-local-backup').read_bytes()
        with lock(self.config), patch.dict(os.environ, {'ILB_ADMIN_USERNAME': 'administrator', 'ILB_ADMIN_PASSWORD': 'updated-private-password'}):
            self.assertEqual(dashboard_credentials(self.config), ('administrator', 'updated-private-password'))
        self.assertEqual((self.config / 'settings.json').read_bytes(), settings)
        self.assertEqual((self.archive / '.immich-local-backup').read_bytes(), marker)
        key_file = json.loads(settings)['accounts'][0]['key_file']
        self.assertEqual(private_text(self.config / key_file), 'private-api-key')
        old = (self.config / 'dashboard-auth.json').read_bytes()
        with patch.dict(os.environ, {'ILB_ADMIN_USERNAME': 'changed', 'ILB_ADMIN_PASSWORD': 'another-private-password'}), patch('ilb.setup.atomic_json', side_effect=OSError('synthetic failure')):
            with self.assertRaises(OSError): dashboard_credentials(self.config)
        self.assertEqual((self.config / 'dashboard-auth.json').read_bytes(), old)
        self.assertEqual(saved_credentials(self.config), ('administrator', 'updated-private-password'))
        with patch.dict(os.environ, {'ILB_ADMIN_USERNAME': 'renamed', 'ILB_ADMIN_PASSWORD': ''}):
            self.assertEqual(dashboard_credentials(self.config), ('renamed', 'updated-private-password'))
        with patch.dict(os.environ, {'ILB_ADMIN_USERNAME': '', 'ILB_ADMIN_PASSWORD': 'password-only-update'}):
            self.assertEqual(dashboard_credentials(self.config), ('renamed', 'password-only-update'))

    def test_invalid_admin_input_never_replaces_the_saved_login(self):
        for username, password in (('bad:user', 'good-private-password'), (' whitespace', 'good-private-password'), ('admin', 'short'), ('admin', 'private-password\n'), ('admin', ' leading-whitespace'), ('admin', 'x' * 4097)):
            with self.subTest(username=username, password_length=len(password)), patch.dict(os.environ, {'ILB_ADMIN_USERNAME': username, 'ILB_ADMIN_PASSWORD': password}):
                with self.assertRaises(BackupError) as error: dashboard_credentials(self.config)
                self.assertNotIn(password, str(error.exception))
            self.assertEqual(saved_credentials(self.config), ('backup', self.token))
            self.assertFalse((self.config / 'dashboard-auth.json').exists())

    def test_http_custom_login_accepts_new_credentials_and_rejects_old_login(self):
        with patch.dict(os.environ, {'ILB_ADMIN_USERNAME': 'custom-admin', 'ILB_ADMIN_PASSWORD': 'custom-private-password'}):
            username, token = dashboard_credentials(self.config)
        server = make_server(self.config, token, ('127.0.0.1', 0), backup_root=self.archive, username=username)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for login, expected in ((f'{username}:{token}', 200), (f'backup:{self.token}', 401), (f'backup:{token}', 401), (f'{username}:{self.token}', 401)):
                req = urllib.request.Request(f'http://127.0.0.1:{server.server_port}/', headers={'Authorization': 'Basic ' + base64.b64encode(login.encode()).decode()})
                try: response = urllib.request.urlopen(req, timeout=5)
                except urllib.error.HTTPError as error: response = error
                with response:
                    self.assertEqual(response.status, expected)
                    self.assertNotIn(token, response.read().decode())
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_unknown_archive_and_existing_marker_are_never_taken_over(self):
        original = self.archive / 'family.jpg'
        original.write_bytes(b'original')
        with self.assertRaisesRegex(BackupError, 'empty dedicated'):
            initialize(self.config, self.archive, 'primary', 'https://example.invalid', 'private')
        self.assertEqual(original.read_bytes(), b'original')
        self.assertFalse((self.archive / '.immich-local-backup').exists())
        original.unlink()
        (self.archive / '.immich-local-backup').write_text('another-installation')
        with self.assertRaisesRegex(BackupError, 'already belongs'):
            initialize(self.config, self.archive, 'primary', 'https://example.invalid', 'private')
        self.assertFalse((self.config / 'settings.json').exists())

    def test_interrupted_settings_commit_can_be_retried_without_rebinding_unknown_storage(self):
        def fail_settings(path, value):
            if Path(path).name == 'settings.json':
                raise OSError('synthetic disk failure')
            atomic_json(path, value)
        with patch('ilb.setup.atomic_json', side_effect=fail_settings):
            with self.assertRaises(OSError):
                initialize(self.config, self.archive, 'primary', 'https://example.invalid', 'private')
        marker = (self.archive / '.immich-local-backup').read_bytes()
        initialize(self.config, self.archive, 'primary', 'https://example.invalid', 'new-private')
        self.assertEqual((self.archive / '.immich-local-backup').read_bytes(), marker)
        saved = json.loads((self.config / 'settings.json').read_text())
        self.assertEqual(private_text(self.config / saved['accounts'][0]['key_file']), 'new-private')
        self.assertEqual(len(list((self.config / 'keys').iterdir())), 1)

    def test_web_setup_requires_auth_csrf_and_does_not_echo_secrets(self):
        server = make_server(self.config, self.token, ('127.0.0.1', 0), backup_root=self.archive)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        auth = 'Basic ' + base64.b64encode(('backup:' + self.token).encode()).decode()
        base = f'http://127.0.0.1:{server.server_port}'
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *_): return None
        def fetch(path, data=None, authenticated=True):
            headers = {'Authorization': auth} if authenticated else {}
            if data is not None:
                headers['Content-Type'] = 'application/x-www-form-urlencoded'
            req = urllib.request.Request(base + path, headers=headers, data=urllib.parse.urlencode(data).encode() if data is not None else None)
            try: response = urllib.request.build_opener(NoRedirect()).open(req, timeout=5)
            except urllib.error.HTTPError as exc: response = exc
            with response: return response.status, response.read().decode(), response.headers
        try:
            self.assertEqual(fetch('/setup', authenticated=False)[0], 401)
            code, page, _ = fetch('/')
            self.assertEqual(code, 200)
            self.assertIn('Connect your photo library', page)
            csrf = re.search('name="csrf" value="([^"]+)"', page).group(1)
            data = {'name': 'primary', 'url': 'https://example.invalid', 'key': 'private-key'}
            self.assertEqual(fetch('/setup/save', data)[0], 403)
            self.assertEqual(fetch('/jobs/start', {'csrf': csrf})[0], 409)
            code, page, _ = fetch('/setup/save', {'csrf': csrf, **data, 'name': '../escape'})
            self.assertEqual(code, 409)
            self.assertNotIn('private-key', page)
            code, _, headers = fetch('/setup/save', {'csrf': csrf, **data})
            self.assertEqual(code, 303)
            self.assertEqual(headers['Location'], '/accounts?message=setup')
            code, page, _ = fetch(headers['Location'])
            self.assertEqual(code, 200)
            self.assertIn('Setup complete', page)
            self.assertNotIn('private-key', page)
            self.assertNotIn(self.token, page)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
