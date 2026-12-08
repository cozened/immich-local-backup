# SPDX-License-Identifier: AGPL-3.0-only
import base64
import http.cookiejar
import re
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch

from ilb.auth import COOKIE_NAME, LOGIN_LIFETIME, SESSION_IDLE, SESSION_LIFETIME, Sessions
from ilb.web import make_server
from ilb.setup import dashboard_cookie_namespace
from tests.http_session import login_cookie, request, sign_in


class LoginTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.now = 100
        self.sessions = Sessions('admin', 'abcd', clock=lambda: self.now)
        with patch('ilb.web.Sessions', return_value=self.sessions):
            self.server = make_server(self.root, 'abcd', ('127.0.0.1', 0), backup_root=self.root / 'archive')
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def form(self):
        code, page, headers = request(self.base, '/login')
        self.assertEqual(code, 200)
        return re.search(r'name="csrf" value="([^"]+)"', page).group(1), headers['Set-Cookie'].split(';', 1)[0], page

    def test_password_manager_form_and_no_browser_auth_popup(self):
        for path in ('/', '/accounts', '/settings', '/setup', '/about', '/source.tar.gz', '/license'):
            code, _, headers = request(self.base, path)
            self.assertEqual(code, 303)
            self.assertEqual(headers['Location'], '/login')
            self.assertIsNone(headers.get('WWW-Authenticate'))
        _, _, page = self.form()
        for text in ('method="post" action="/login"', 'name="username" type="text" autocomplete="username"', 'name="password" type="password" autocomplete="current-password"', '<label for="username">', '<label for="password">'):
            self.assertIn(text, page)
        self.assertNotIn('abcd', page)
        self.assertEqual(request(self.base, '/healthz')[0], 200)
        basic = 'Basic ' + base64.b64encode(b'admin:abcd').decode()
        self.assertEqual(request(self.base, '/', headers={'Authorization': basic})[0], 303)

    def test_session_rotation_cookie_attributes_and_logout_revoke_access(self):
        csrf, before, _ = self.form()
        code, _, headers = request(self.base, '/login', {'username': 'admin', 'password': 'abcd', 'csrf': csrf}, {'Cookie': before})
        self.assertEqual(code, 303)
        cookie = headers['Set-Cookie']
        after = cookie.split(';', 1)[0]
        self.assertNotEqual(before, after)
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=Strict', cookie)
        self.assertIn('Path=/', cookie)
        self.assertNotIn('abcd', cookie)
        self.assertNotIn('admin', cookie)
        self.assertEqual(request(self.base, '/', headers={'Cookie': before})[0], 303)
        self.assertEqual(request(self.base, '/', headers={'Cookie': COOKIE_NAME + '=' + 'x' * 43})[0], 303)
        code, page, _ = request(self.base, '/', headers={'Cookie': after})
        self.assertEqual(code, 200)
        self.assertIn('Sign out', page)
        new_csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
        self.assertNotEqual(csrf, new_csrf)
        self.assertEqual(request(self.base, '/logout', {'csrf': csrf}, {'Cookie': after})[0], 403)
        self.assertEqual(request(self.base, '/logout', headers={'Cookie': after})[0], 404)
        code, _, headers = request(self.base, '/logout', {'csrf': new_csrf}, {'Cookie': after})
        self.assertEqual(code, 303)
        self.assertIn('Max-Age=0', headers['Set-Cookie'])
        self.assertEqual(request(self.base, '/', headers={'Cookie': after})[0], 303)
        self.assertEqual(request(self.base, '/jobs/start', {'csrf': new_csrf}, {'Cookie': after})[0], 303)
        self.assertFalse((self.root / 'job.json').exists())

    def test_login_requires_its_own_cookie_csrf_and_same_origin(self):
        csrf, cookie, _ = self.form()
        csrf2, cookie2, _ = self.form()
        values = {'username': 'admin', 'password': 'abcd', 'csrf': csrf}
        self.assertNotEqual(csrf, csrf2)
        for headers in ({}, {'Cookie': cookie2}, {'Cookie': cookie, 'Origin': 'https://evil.invalid'}, {'Cookie': cookie, 'Origin': 'null'}):
            code, page, _ = request(self.base, '/login', values, headers)
            self.assertEqual(code, 403)
            self.assertNotIn('abcd', page)
        self.assertEqual(request(self.base, '/login', {**values, 'csrf': ''}, {'Cookie': cookie})[0], 403)
        self.now += LOGIN_LIFETIME
        self.assertEqual(request(self.base, '/login', values, {'Cookie': cookie})[0], 403)
        self.assertFalse((self.root / 'settings.json').exists())

    def test_wrong_credentials_are_generic_limited_and_never_echoed(self):
        for index in range(11):
            code, page, headers, _ = sign_in(self.base, 'unknown-user', 'wrong-private-password')
            self.assertEqual(code, 401 if index < 10 else 429)
            self.assertNotIn('unknown-user', page)
            self.assertNotIn('wrong-private-password', page)
            self.assertIsNone(headers.get('WWW-Authenticate'))
        self.assertEqual(sign_in(self.base, 'admin', 'abcd')[0], 429)
        self.now += 61
        self.assertEqual(sign_in(self.base, 'admin', 'abcd')[0], 303)

    def test_idle_and_absolute_expiry_and_separate_sessions(self):
        first = login_cookie(self.base, 'admin', 'abcd')
        self.now += SESSION_IDLE - 1
        self.assertEqual(request(self.base, '/', headers={'Cookie': first})[0], 200)
        self.now += SESSION_IDLE
        self.assertEqual(request(self.base, '/', headers={'Cookie': first})[0], 303)
        second = login_cookie(self.base, 'admin', 'abcd')
        third = login_cookie(self.base, 'admin', 'abcd')
        raw = self.sessions.read_cookie(second)
        self.sessions.revoke(raw)
        self.assertEqual(request(self.base, '/', headers={'Cookie': second})[0], 303)
        self.assertEqual(request(self.base, '/', headers={'Cookie': third})[0], 200)
        start = self.now
        while self.now < start + SESSION_LIFETIME - 1:
            self.now = min(self.now + SESSION_IDLE - 1, start + SESSION_LIFETIME - 1)
            self.assertEqual(request(self.base, '/', headers={'Cookie': third})[0], 200)
        self.now += 1
        self.assertEqual(request(self.base, '/', headers={'Cookie': third})[0], 303)

    def test_secure_cookie_is_explicit_and_not_inferred_from_proxy_headers(self):
        _, _, headers = request(self.base, '/login', headers={'X-Forwarded-Proto': 'https'})
        self.assertNotIn('Secure', headers['Set-Cookie'])
        self.assertNotIn('Domain=', headers['Set-Cookie'])
        self.sessions.secure = True
        _, _, headers = request(self.base, '/login', headers={'X-Forwarded-Proto': 'http'})
        self.assertIn('Secure', headers['Set-Cookie'])


class SessionStoreTests(unittest.TestCase):
    def test_two_installs_on_one_hostname_keep_independent_browser_sessions(self):
        with tempfile.TemporaryDirectory() as temporary:
            servers, threads = [], []
            try:
                configs = [Path(temporary) / 'main', Path(temporary) / 'test']
                for config in configs:
                    server = make_server(config, 'abcd', ('127.0.0.1', 0))
                    thread = threading.Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    servers.append(server)
                    threads.append(thread)
                namespaces = [dashboard_cookie_namespace(config) for config in configs]
                self.assertNotEqual(*namespaces)
                for config, namespace in zip(configs, namespaces):
                    self.assertEqual(dashboard_cookie_namespace(config), namespace)
                    self.assertEqual((config / 'dashboard-cookie.json').stat().st_mode & 0o777, 0o600)
                jar = http.cookiejar.CookieJar()
                opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
                bases = [f'http://127.0.0.1:{server.server_port}' for server in servers]
                for base in bases:
                    with opener.open(base + '/login') as response:
                        page = response.read().decode()
                    csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
                    data = urllib.parse.urlencode({'username': 'admin', 'password': 'abcd', 'csrf': csrf}).encode()
                    with opener.open(urllib.request.Request(base + '/login', data)) as response:
                        self.assertEqual(response.geturl(), base + '/')
                for _ in range(3):
                    for base in bases:
                        with opener.open(base + '/') as response:
                            self.assertEqual(response.geturl(), base + '/')
                            self.assertIn('Sign out', response.read().decode())
                self.assertEqual(len(jar), 2)
                with opener.open(bases[0] + '/') as response:
                    csrf = re.search(r'name="csrf" value="([^"]+)"', response.read().decode()).group(1)
                data = urllib.parse.urlencode({'csrf': csrf}).encode()
                with opener.open(urllib.request.Request(bases[0] + '/logout', data)) as response:
                    self.assertEqual(response.geturl(), bases[0] + '/login')
                with opener.open(bases[1] + '/') as response:
                    self.assertEqual(response.geturl(), bases[1] + '/')
            finally:
                for server in servers:
                    server.shutdown()
                    server.server_close()
                for thread in threads:
                    thread.join()

    def test_restart_discards_sessions_and_ignores_malformed_cookies(self):
        sessions = Sessions('admin', 'abcd')
        cookie, _ = sessions.issue(authenticated=True)
        self.assertTrue(sessions.lookup(cookie)['authenticated'])
        self.assertIsNone(Sessions('admin', 'abcd').lookup(cookie))
        for header in ('', 'bad cookie', COOKIE_NAME + '=short', COOKIE_NAME + '=' + 'x' * 9000):
            self.assertEqual(sessions.read_cookie(header), '')

    def test_store_is_bounded_without_anonymous_sessions_evicting_active_login(self):
        sessions = Sessions('admin', 'abcd')
        active, _ = sessions.issue(authenticated=True)
        for _ in range(1100):
            sessions.issue()
        self.assertEqual(len(sessions.entries), 1024)
        self.assertTrue(sessions.lookup(active)['authenticated'])
        self.assertNotIn(active, sessions.entries)
