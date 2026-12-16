# SPDX-License-Identifier: AGPL-3.0-only
"""Bounded dashboard sessions with opt-in, private persistent logins."""
import hashlib
import hmac
import json
import math
import re
import secrets
import stat
import threading
import time
from http.cookies import CookieError, SimpleCookie

from .storage import BackupError, atomic_json, safe_path


COOKIE_NAME = 'ilb_session'
SESSION_LIFETIME = 12 * 60 * 60
SESSION_IDLE = 30 * 60
LOGIN_LIFETIME = 10 * 60
REMEMBER_LIFETIME = 30 * 24 * 60 * 60


class Sessions:
    def __init__(self, username, password, secure=False, clock=time.time, namespace='', directory=None):
        self.username, self.password, self.secure, self.clock = username, password, secure, clock
        self.cookie_name = COOKIE_NAME + ('_' + namespace if namespace else '')
        self.entries = {}
        self.failures = {}
        self.lock = threading.Lock()
        self.path = safe_path(directory, 'dashboard-sessions.json') if directory is not None else None
        self.salt = secrets.token_hex(32)
        self.persisted = None
        if self.path:
            self._restore(namespace)

    def _credential_tag(self, namespace):
        binding = json.dumps([self.username, namespace, self.salt]).encode()
        return hmac.new(self.password.encode(), binding, hashlib.sha256).hexdigest()

    def _restore(self, namespace):
        if self.path.exists():
            # Check private-file protections even when the contents are damaged.
            info = self.path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                raise BackupError('Saved dashboard sessions must be a private regular file with mode 600')
            try:
                raw = self.path.read_text() if info.st_size <= 1024 * 1024 else ''
                saved = json.loads(raw)
                salt = saved['salt']
                if saved['format'] != 1 or not isinstance(salt, str) or not re.fullmatch(r'[0-9a-f]{64}', salt):
                    raise ValueError()
                self.salt = salt
                tag = self._credential_tag(namespace)
                if not hmac.compare_digest(saved['credential_tag'], tag):
                    raise ValueError()
                entries = saved['sessions']
                if not isinstance(entries, dict) or len(entries) > 1024:
                    raise ValueError()
                restored = {}
                for key, entry in entries.items():
                    created, csrf = entry['created'], entry['csrf']
                    if (not re.fullmatch(r'[0-9a-f]{64}', key) or type(created) not in (int, float)
                            or not math.isfinite(created) or not isinstance(csrf, str)
                            or not re.fullmatch(r'[A-Za-z0-9_-]{43}', csrf)):
                        raise ValueError()
                    restored[bytes.fromhex(key)] = dict(created=created, touched=created, csrf=csrf, authenticated=True, remembered=True)
                self.entries = restored
            except (ValueError, KeyError, TypeError, UnicodeError):
                # Corrupt storage or changed credentials require a fresh sign-in.
                self.entries = {}
                self.salt = secrets.token_hex(32)
        self.credential_tag = self._credential_tag(namespace)
        self._prune(self.clock())
        self._save()

    def _save(self):
        if self.path is None:
            return
        saved = {key.hex(): {'created': entry['created'], 'csrf': entry['csrf']}
                 for key, entry in self.entries.items() if entry['remembered']}
        if saved != self.persisted:
            atomic_json(self.path, {'format': 1, 'salt': self.salt, 'credential_tag': self.credential_tag, 'sessions': saved})
            self.persisted = saved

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
            lifetime = REMEMBER_LIFETIME if entry['remembered'] else SESSION_LIFETIME if entry['authenticated'] else LOGIN_LIFETIME
            if (now < entry['created'] or now - entry['created'] >= lifetime
                    or (not entry['remembered'] and now - entry['touched'] >= SESSION_IDLE)):
                del self.entries[key]

    def lookup(self, value):
        with self.lock:
            now = self.clock()
            self._prune(now)
            self._save()
            entry = self.entries.get(self.key(value)) if value else None
            if entry:
                entry['touched'] = now
                return entry.copy()
        return None

    def issue(self, authenticated=False, previous='', remember=False):
        with self.lock:
            now = self.clock()
            self._prune(now)
            self.entries.pop(self.key(previous), None)
            if len(self.entries) >= 1024:
                del self.entries[min(self.entries, key=lambda key: (self.entries[key]['authenticated'], self.entries[key]['touched']))]
            value = secrets.token_urlsafe(32)
            entry = dict(created=now, touched=now, authenticated=authenticated, remembered=bool(authenticated and remember), csrf=secrets.token_urlsafe(32))
            self.entries[self.key(value)] = entry
            self._save()
            return value, entry.copy()

    def revoke(self, value):
        with self.lock:
            key = self.key(value)
            entry = self.entries.pop(key, None)
            try:
                self._save()
            except OSError:
                # Keep logout retryable if durable revocation could not be saved.
                if entry:
                    self.entries[key] = entry
                raise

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

    def cookie(self, value, clear=False, remember=False):
        cookie = SimpleCookie()
        cookie[self.cookie_name] = value
        item = cookie[self.cookie_name]
        item['path'] = '/'
        item['httponly'] = True
        item['samesite'] = 'Strict'
        item['max-age'] = 0 if clear else REMEMBER_LIFETIME if remember else SESSION_LIFETIME
        if self.secure:
            item['secure'] = True
        return item.OutputString()
