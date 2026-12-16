# SPDX-License-Identifier: AGPL-3.0-only
"""Authenticated first-use setup. Settings are the final commit marker."""
import json
import fcntl
import os
import re
import secrets
import uuid
from contextlib import contextmanager
from pathlib import Path

from .accounts import key_value, write_key
from .api import Client
from .labels import validate_label
from .runner import lock
from .reporting import INITIAL_SETTINGS
from .storage import BackupError, atomic_json, private_text, safe_path


def valid_username(value):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.@-]{0,63}', value):
        raise BackupError('Dashboard username must contain 1–64 letters, numbers, dots, underscores, @ or hyphens and start with a letter or number')
    return value


def saved_credentials(directory):
    directory = Path(directory)
    path = safe_path(directory, 'dashboard-auth.json')
    if path.exists():
        try:
            saved = json.loads(private_text(path))
            username, password = saved['username'], saved['password']
            valid_username(username)
            if not isinstance(password, str) or not password or password != password.strip() or any(c in password for c in '\r\n\x00'):
                raise ValueError()
            return username, password
        except (ValueError, KeyError, TypeError, BackupError):
            raise BackupError('Saved dashboard credentials are invalid; check the private configuration') from None
    return 'backup', private_text(safe_path(directory, 'dashboard-token'))


@contextmanager
def credential_lock(directory):
    path = safe_path(directory, 'dashboard-auth.lock')
    with os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), 'w') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BackupError('Dashboard login settings are busy; retry startup') from None
        yield


def dashboard_cookie_namespace(directory):
    """Keep independent installs on one hostname from replacing each other's cookies."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with credential_lock(directory):
        path = safe_path(directory, 'dashboard-cookie.json')
        if path.exists():
            try:
                namespace = json.loads(private_text(path))['namespace']
                if not isinstance(namespace, str) or not re.fullmatch(r'[0-9a-f]{32}', namespace):
                    raise ValueError()
            except (ValueError, KeyError, TypeError):
                raise BackupError('Saved dashboard cookie configuration is invalid') from None
        else:
            namespace = secrets.token_hex(16)
            atomic_json(path, {'namespace': namespace})
        return namespace


DEFAULT_DASHBOARD_USERNAME = 'admin'
DEFAULT_DASHBOARD_PASSWORD = 'immich-backup'


def dashboard_credentials(directory, on_default=None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not (directory / 'settings.json').exists():
        allowed = {'dashboard-token', 'dashboard-auth.json', 'dashboard-auth.lock', 'dashboard-cookie.json', 'dashboard-sessions.json', 'run.lock', 'keys', 'setup-pending.json', 'history.sqlite', 'history.sqlite-wal', 'history.sqlite-shm'}
        if any(p.name not in allowed for p in directory.iterdir()):
            raise BackupError('Configuration folder contains other data; choose an empty dedicated application folder')
    username_override = os.environ.pop('ILB_ADMIN_USERNAME', '')
    password_override = os.environ.pop('ILB_ADMIN_PASSWORD', '')
    initial_password = os.environ.pop('ILB_SETUP_PASSWORD', '')  # r5 compatibility: first use only.
    if username_override:
        valid_username(username_override)
    if password_override and not valid_password(password_override):
        raise BackupError('Dashboard password must contain 4–4096 characters, without leading/trailing whitespace or newlines')
    defaulted = False
    with credential_lock(directory):
        auth = safe_path(directory, 'dashboard-auth.json')
        legacy = safe_path(directory, 'dashboard-token')
        exists = auth.exists() or legacy.exists()
        username, password = saved_credentials(directory) if exists else (DEFAULT_DASHBOARD_USERNAME, '')
        username = username_override or username
        password = password_override or password or initial_password
        if not exists and not password:
            if (directory / 'settings.json').exists():
                raise BackupError('Saved dashboard credentials are missing; restore them or set ILB_ADMIN_PASSWORD explicitly')
            password = DEFAULT_DASHBOARD_PASSWORD
            defaulted = True
        if not exists and not valid_password(password):
            raise BackupError('First start: set ILB_ADMIN_PASSWORD to at least 4 characters, or initialize locally with init')
        if username_override or password_override:
            # Commit the pair atomically: an interrupted rotation never mixes two logins.
            if not auth.exists() or saved_credentials(directory) != (username, password):
                atomic_json(auth, {'username': username, 'password': password})
        elif not exists:
            atomic_json(auth, {'username': username, 'password': password})
    if defaulted and on_default:
        on_default(username, password)
    return username, password


def valid_password(value):
    return 4 <= len(value) <= 4096 and value == value.strip() and not any(c in value for c in '\r\n\x00')


def dashboard_token(directory):
    return dashboard_credentials(directory)[1]


def initialize(directory, archive_root, name, url, key):
    directory, archive = Path(directory), Path(archive_root).absolute()
    validate_label(name)
    Client(url, 'validation-only')
    key = key_value(key)
    with lock(directory):
        settings = safe_path(directory, 'settings.json')
        if settings.exists():
            raise BackupError('Setup is already complete; use Accounts to add users')
        saved_credentials(directory)
        marker = safe_path(archive, '.immich-local-backup')
        pending_path = safe_path(directory, 'setup-pending.json')
        pending = json.loads(pending_path.read_text()) if pending_path.exists() else {'destination_id': str(uuid.uuid4())}
        if marker.exists() and marker.read_text().strip() != pending['destination_id']:
            raise BackupError('Storage already belongs to an archive; restore its existing configuration')
        if any(p.name != '.immich-local-backup' for p in archive.iterdir()):
            raise BackupError('Choose an empty dedicated backup folder, or restore the configuration for this archive')
        atomic_json(pending_path, pending)
        if not marker.exists():
            write_key(marker, pending['destination_id'])
        keys = safe_path(directory, 'keys')
        keys.mkdir(exist_ok=True, mode=0o700)
        # A unique staged key lets setup be retried after a crash before settings commit.
        relative = f'keys/{name}-{uuid.uuid4().hex}.key'
        target = safe_path(directory, relative)
        write_key(target, key)
        config = {
            **INITIAL_SETTINGS, 'format': 1, 'accounts': [{'name': name, 'url': url, 'key_file': relative, 'enabled': True}],
            'backup_root': str(archive), 'destination_id': pending['destination_id'],
            'schedule_enabled': False, 'daily_at': '03:00', 'timezone': 'Atlantic/Reykjavik',
            'minimum_free_bytes': 2 * 1024**3, 'job_timeout_hours': 48, 'email': {'enabled': False}}
        try:
            atomic_json(settings, config)
        except BaseException:
            # Do not remove a key if a failing directory fsync followed a successful replace.
            try:
                saved = json.loads(settings.read_text()) if settings.exists() else {}
                if not any(a.get('key_file') == relative for a in saved.get('accounts', [])):
                    target.unlink()
            except (OSError, ValueError):
                pass
            raise
        pending_path.unlink(missing_ok=True)
