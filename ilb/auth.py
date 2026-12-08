# SPDX-License-Identifier: AGPL-3.0-only
"""Bounded, process-local dashboard sessions; passwords never go in cookies."""
import hashlib
import hmac
import secrets
import threading
import time
from http.cookies import CookieError, SimpleCookie


COOKIE_NAME = 'ilb_session'
SESSION_LIFETIME = 12 * 60 * 60
SESSION_IDLE = 30 * 60
LOGIN_LIFETIME = 10 * 60


class Sessions:
    def __init__(self, username, password, secure=False, clock=time.monotonic, namespace=''):
        self.username, self.password, self.secure, self.clock = username, password, secure, clock
        self.cookie_name = COOKIE_NAME + ('_' + namespace if namespace else '')
        self.entries = {}
        self.failures = {}
        self.lock = threading.Lock()

    @staticmethod
    def key(value):
        return hashlib.sha256(value.encode()).digest()

    def read_cookie(self, header):
        try:
            if not header or len(header) > 8192:
                return ''
            cookies = SimpleCookie()
            cookies.load(header)
            value = cookies[self.cookie_name].value
            return value if len(value) == 43 else ''
        except (CookieError, KeyError):
            return ''

    def _prune(self, now):
        for key, entry in list(self.entries.items()):
            lifetime = SESSION_LIFETIME if entry['authenticated'] else LOGIN_LIFETIME
            if now - entry['created'] >= lifetime or now - entry['touched'] >= SESSION_IDLE:
                del self.entries[key]

    def lookup(self, value):
        with self.lock:
            now = self.clock()
            self._prune(now)
            entry = self.entries.get(self.key(value)) if value else None
            if entry:
                entry['touched'] = now
                return entry.copy()
        return None

    def issue(self, authenticated=False, previous=''):
        with self.lock:
            now = self.clock()
            self._prune(now)
            self.entries.pop(self.key(previous), None)
            if len(self.entries) >= 1024:
                del self.entries[min(self.entries, key=lambda key: (self.entries[key]['authenticated'], self.entries[key]['touched']))]
            value = secrets.token_urlsafe(32)
            entry = dict(created=now, touched=now, authenticated=authenticated, csrf=secrets.token_urlsafe(32))
            self.entries[self.key(value)] = entry
            return value, entry.copy()

    def revoke(self, value):
        with self.lock:
            self.entries.pop(self.key(value), None)

    def credentials(self, address, username, password):
        with self.lock:
            now = self.clock()
            self.failures = {key: value for key, value in self.failures.items() if now - value[1] < 60}
            count, started = self.failures.get(address, (0, now))
            if count >= 10:
                return 'limited'
            valid_user = hmac.compare_digest(username.encode(), self.username.encode())
            valid_password = hmac.compare_digest(password.encode(), self.password.encode())
            if valid_user and valid_password:
                self.failures.pop(address, None)
                return 'valid'
            if len(self.failures) >= 1000 and address not in self.failures:
                # Keep existing limits; reject excess new sources until entries expire.
                return 'limited'
            self.failures[address] = count + 1, started
            return 'invalid'

    def cookie(self, value, clear=False):
        cookie = SimpleCookie()
        cookie[self.cookie_name] = value
        item = cookie[self.cookie_name]
        item['path'] = '/'
        item['httponly'] = True
        item['samesite'] = 'Strict'
        item['max-age'] = 0 if clear else SESSION_LIFETIME
        if self.secure:
            item['secure'] = True
        return item.OutputString()
