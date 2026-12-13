# SPDX-License-Identifier: AGPL-3.0-only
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
from ilb.api import Client
from tests.http_session import login_cookie, request, sign_in


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = self.root / 'config'
        self.archive = self.root / 'archive'
        self.config.mkdir()
        self.archive.mkdir()
        # Exercise compatibility with credentials created before the admin default.
        self.token = 'first-use-password'
        (self.config / 'dashboard-token').write_text(self.token)
        (self.config / 'dashboard-token').chmod(0o600)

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
            self.assertEqual(username, 'admin')
            self.assertEqual(password, 'immich-backup')
            self.assertEqual(dashboard_credentials(other, on_default=lambda u,p: notices.append((u,p))), (username,password))
        self.assertEqual(notices, [(username,password)])
        self.assertEqual((other / 'dashboard-auth.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual(saved_credentials(other), ('admin', 'immich-backup'))
        self.assertFalse((other / 'dashboard-token').exists())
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
            self.assertEqual(dashboard_credentials(self.config), ('admin', 'explicit-recovery-password'))

    def test_cli_setup_uses_the_same_default_login_as_web_setup(self):
        from ilb.__main__ import main
        for name, username, password in (('default', '', ''), ('custom', 'custom-admin', 'abcd')):
            with self.subTest(name=name):
                fresh, archive = self.root / (name + '-config'), self.root / (name + '-archive')
                archive.mkdir()
                expected = (username or 'admin', password or 'immich-backup')
                with patch('sys.argv', ['ilb', '--config', str(fresh), 'init', '--backup-root', str(archive)]), patch('signal.signal'), patch('builtins.input', side_effect=['https://example.invalid', 'John Doe']), patch('getpass.getpass', return_value='private-api-key'), patch.dict(os.environ, {'ILB_ADMIN_USERNAME': username, 'ILB_ADMIN_PASSWORD': password, 'ILB_SETUP_PASSWORD': ''}), patch('builtins.print') as output:
                    self.assertEqual(main(), 0)
                self.assertEqual(saved_credentials(fresh), expected)
                self.assertEqual(dashboard_credentials(fresh), expected)
                self.assertEqual((fresh / 'dashboard-auth.json').stat().st_mode & 0o777, 0o600)
                self.assertFalse((fresh / 'dashboard-token').exists())
                settings = json.loads((fresh / 'settings.json').read_text())
                self.assertEqual(settings['accounts'][0]['name'], 'John Doe')
                self.assertEqual(settings['notification_mode'], 'monthly')
                self.assertEqual(settings['no_new_media_days'], 30)
                self.assertEqual(settings['summary_at'], '09:00')
                self.assertFalse(settings['email']['enabled'])
                self.assertIn(f'Dashboard username: {expected[0]}.', output.call_args_list[0].args[0])

    def test_first_setup_saves_private_key_and_defaults_schedule_off(self):
        initialize(self.config, self.archive, 'primary', 'https://example.invalid', 'private-api-key')
        saved = json.loads((self.config / 'settings.json').read_text())
        self.assertFalse(saved['schedule_enabled'])
        self.assertEqual(saved['notification_mode'], 'monthly')
        self.assertEqual(saved['no_new_media_days'], 30)
        self.assertEqual(saved['summary_at'], '09:00')
        self.assertFalse(saved['email']['enabled'])
        self.assertEqual(saved['accounts'][0]['name'], 'primary')
        self.assertEqual(private_text(self.config / saved['accounts'][0]['key_file']), 'private-api-key')
        self.assertEqual((self.archive / '.immich-local-backup').read_text().strip(), saved['destination_id'])
        with self.assertRaisesRegex(BackupError, 'already complete'):
            initialize(self.config, self.archive, 'other', 'https://example.invalid', 'other-api-key')
        self.assertEqual(private_text(self.config / 'dashboard-token'), self.token)

    def test_new_notification_defaults_require_current_bridge_and_preserve_saved_preferences(self):
        from ilb.__main__ import main
        initialize(self.config, self.archive, 'primary', 'https://example.invalid', 'private-key')
        settings = self.config / 'settings.json'
        original = settings.read_bytes()
        with patch('sys.argv', ['ilb', '--config', str(self.config), 'enable-unraid']), patch('signal.signal'), patch('builtins.print') as output:
            self.assertEqual(main(), 1)
        self.assertIn('Update the Unraid notification helper', output.call_args.args[0])
        self.assertEqual(settings.read_bytes(), original)
        with patch('sys.argv', ['ilb', '--config', str(self.config), 'enable-unraid-v2']), patch('signal.signal'), patch('builtins.print'):
            self.assertEqual(main(), 0)
        saved = json.loads(settings.read_text())
        self.assertEqual(saved['unraid']['bridge_version'], 2)
        self.assertEqual(saved['notification_mode'], 'monthly')
        self.assertEqual(saved['no_new_media_days'], 30)
        # Legacy configurations retain their explicit successful-run preference.
        saved.pop('notification_mode')
        saved.pop('no_new_media_days')
        saved['notify_success'] = False
        atomic_json(settings, saved)
        with patch('sys.argv', ['ilb', '--config', str(self.config), 'enable-unraid-v2']), patch('signal.signal'), patch('builtins.print'):
            self.assertEqual(main(), 0)
        self.assertEqual(json.loads(settings.read_text()), saved)

    def test_custom_admin_first_start_and_blank_restart_preserve_credentials(self):
        fresh = self.root / 'fresh'
        with patch.dict(os.environ, {'ILB_ADMIN_USERNAME': 'john.admin', 'ILB_ADMIN_PASSWORD': 'abcd'}):
            self.assertEqual(dashboard_credentials(fresh), ('john.admin', 'abcd'))
            self.assertNotIn('ILB_ADMIN_PASSWORD', os.environ)
            self.assertNotIn('ILB_ADMIN_USERNAME', os.environ)
        auth = fresh / 'dashboard-auth.json'
        self.assertEqual(auth.stat().st_mode & 0o777, 0o600)
        self.assertFalse((fresh / 'dashboard-token').exists())
        before = auth.read_bytes(), auth.stat().st_mtime_ns
        with patch.dict(os.environ, {'ILB_ADMIN_USERNAME': '', 'ILB_ADMIN_PASSWORD': '', 'ILB_SETUP_PASSWORD': ''}):
            self.assertEqual(dashboard_credentials(fresh), ('john.admin', 'abcd'))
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
        for username, password in (('bad:user', 'good-private-password'), (' whitespace', 'good-private-password'), ('admin', '!'), ('admin', '!!'), ('admin', '!!!'), ('admin', 'abcd\n'), ('admin', ' abc'), ('admin', 'abc '), ('admin', 'ab\rc'), ('admin', 'x' * 4097)):
            with self.subTest(username=username, password_length=len(password)), patch.dict(os.environ, {'ILB_ADMIN_USERNAME': username, 'ILB_ADMIN_PASSWORD': password}):
                with self.assertRaises(BackupError) as error: dashboard_credentials(self.config)
                self.assertNotIn(password, str(error.exception))
            self.assertEqual(saved_credentials(self.config), ('backup', self.token))
            self.assertFalse((self.config / 'dashboard-auth.json').exists())

    def test_http_custom_login_accepts_new_credentials_and_rejects_old_login(self):
        with patch.dict(os.environ, {'ILB_ADMIN_USERNAME': 'custom-admin', 'ILB_ADMIN_PASSWORD': 'abcd'}):
            username, token = dashboard_credentials(self.config)
        server = make_server(self.config, token, ('127.0.0.1', 0), backup_root=self.archive, username=username)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}'
            for user, password, expected in ((username, token, 303), ('backup', self.token, 401), ('backup', token, 401), (username, self.token, 401)):
                status, page, _, cookie = sign_in(base, user, password)
                self.assertEqual(status, expected)
                self.assertNotIn(token, page)
                if status == 303:
                    self.assertEqual(request(base, '/', headers={'Cookie': cookie})[0], 200)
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
        server = make_server(self.config, self.token, ('127.0.0.1', 0), backup_root=self.archive, username='backup')
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        auth = login_cookie(base, 'backup', self.token)
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *_): return None
        def fetch(path, data=None, authenticated=True):
            headers = {'Cookie': auth} if authenticated else {}
            if data is not None:
                headers['Content-Type'] = 'application/x-www-form-urlencoded'
            req = urllib.request.Request(base + path, headers=headers, data=urllib.parse.urlencode(data).encode() if data is not None else None)
            try: response = urllib.request.build_opener(NoRedirect()).open(req, timeout=5)
            except urllib.error.HTTPError as exc: response = exc
            with response: return response.status, response.read().decode(), response.headers
        try:
            self.assertEqual(fetch('/setup', authenticated=False)[0], 303)
            code, page, _ = fetch('/')
            self.assertEqual(code, 200)
            self.assertIn('Connect your photo library', page)
            self.assertIn('placeholder="John Doe"', page)
            self.assertIn('placeholder="https://x.pixelunion.eu"', page)
            self.assertNotRegex(page, r'id="setup-url"[^>]*\bvalue=')
            csrf = re.search('name="csrf" value="([^"]+)"', page).group(1)
            data = {'name': 'John Doe', 'url': 'https://example.invalid', 'key': 'private-key'}
            self.assertEqual(fetch('/setup/save', data)[0], 403)
            self.assertEqual(fetch('/setup/save', {'csrf': csrf, **data, 'url': ''})[0], 409)
            self.assertFalse((self.config / 'settings.json').exists())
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
            self.assertIn('John Doe', page)
            self.assertNotIn('private-key', page)
            self.assertNotIn(self.token, page)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_malformed_server_urls_keep_setup_authenticated_and_save_nothing(self):
        server = make_server(self.config, self.token, ('127.0.0.1', 0), backup_root=self.archive, username='backup')
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}'
            cookie = login_cookie(base, 'backup', self.token)
            headers = {'Cookie': cookie, 'Origin': base}
            page = request(base, '/', headers=headers)[1]
            csrf = re.search('name="csrf" value="([^"]+)"', page).group(1)
            for url in ('', 'example.invalid', 'https://', 'ftp://example.invalid',
                        'https://[broken', 'https://example.invalid:wrong',
                        'https://example.invalid:65536', 'https://example.invalid:0',
                        'https://exa mple.invalid', 'https://example.invalid\\other',
                        'https://example.invalid/?key=private-key'):
                with self.subTest(url=url):
                    code, page, response = request(base, '/setup/save', {
                        'csrf': csrf, 'name': 'John Doe', 'url': url, 'key': 'private-key'}, headers)
                    self.assertEqual(code, 409)
                    self.assertIn('Invalid server URL', page)
                    self.assertNotIn('private-key', page)
                    self.assertNotIn('Set-Cookie', response)
                    self.assertEqual(request(base, '/', headers=headers)[0], 200)
                    self.assertFalse((self.config / 'settings.json').exists())
                    self.assertFalse((self.config / 'keys').exists())
                    self.assertFalse((self.archive / '.immich-local-backup').exists())
            # Users can correct the form in the same session, including local URLs.
            for url in ('http://immich:2283', 'http://127.0.0.1:2283', 'http://[::1]:2283/api'):
                Client(url, 'validation-only')
            self.assertEqual(request(base, '/setup/save', {'csrf': csrf, 'name': 'John Doe',
                'url': 'https://example.invalid', 'key': 'private-key'}, headers)[0], 303)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_missing_domain_suffix_connection_error_keeps_the_saved_account_and_session(self):
        server = make_server(self.config, self.token, ('127.0.0.1', 0), backup_root=self.archive, username='backup')
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}'
            cookie = login_cookie(base, 'backup', self.token)
            headers = {'Cookie': cookie, 'Origin': base}
            page = request(base, '/', headers=headers)[1]
            csrf = re.search('name="csrf" value="([^"]+)"', page).group(1)
            # Missing .eu is syntactically valid; setup deliberately makes no API request.
            with patch.object(Client, 'request', side_effect=AssertionError('Setup contacted the API')):
                self.assertEqual(request(base, '/setup/save', {'csrf': csrf, 'name': 'John Doe',
                    'url': 'https://x.pixelunion', 'key': 'private-key'}, headers)[0], 303)
            saved = (self.config / 'settings.json').read_bytes()
            real_open = urllib.request.OpenerDirector.open
            def unreachable(opener, req, *args, **kwargs):
                if req.full_url.startswith('https://x.pixelunion/api/'):
                    raise urllib.error.URLError('synthetic DNS failure; private-key')
                return real_open(opener, req, *args, **kwargs)
            with patch.object(urllib.request.OpenerDirector, 'open', unreachable), patch('ilb.api.time.sleep'):
                code, page, response = request(base, '/accounts/test', {'csrf': csrf, 'name': 'John Doe'}, headers)
            self.assertEqual(code, 409)
            self.assertIn('connection', page)
            self.assertNotIn('private-key', page)
            self.assertNotIn('Set-Cookie', response)
            self.assertEqual(request(base, '/accounts', headers=headers)[0], 200)
            self.assertEqual((self.config / 'settings.json').read_bytes(), saved)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
