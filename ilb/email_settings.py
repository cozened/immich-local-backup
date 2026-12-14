# SPDX-License-Identifier: AGPL-3.0-only
"""Dashboard-managed, private email settings and explicit delivery migration."""
import datetime as dt
import hashlib
import json
import re
import uuid
from pathlib import Path

from .storage import BackupError, atomic_json, private_text, safe_path


def validate(settings):
    if settings.get('provider', 'smtp') not in ('smtp', 'resend'):
        raise BackupError('Choose Resend or SMTP')
    for field in ('from', 'to'):
        value = settings.get(field, '')
        if not isinstance(value, str) or len(value) > 254 or not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}", value):
            raise BackupError('Enter a single sender and recipient email address, without display names')
    if settings.get('provider', 'smtp') == 'smtp':
        host = settings.get('host', '')
        if not isinstance(host, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,253}', host):
            raise BackupError('Enter an SMTP hostname or IP address without a URL or port')
        if type(settings.get('port')) is not int or not 1 <= settings['port'] <= 65535:
            raise BackupError('SMTP port must be between 1 and 65535')
        if settings.get('security') not in ('tls', 'starttls'):
            raise BackupError('Choose TLS or STARTTLS')
        user = settings.get('username', '')
        if not isinstance(user, str) or len(user) > 254 or any(c in user for c in '\r\n\x00'):
            raise BackupError('Enter a valid SMTP username')


def fingerprint(directory, settings):
    validate(settings)
    value = dict(settings)
    key = value.pop('password_file', None)
    value['secret_hash'] = hashlib.sha256(private_text(safe_path(directory, key)).encode()).hexdigest() if key else ''
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def save(directory, fields):
    from .runner import load_config, lock
    from .accounts import write_key
    directory = Path(directory)
    settings = {key: fields.get(key, '').strip() for key in ('provider', 'from', 'to')}
    settings.update(enabled=True, managed=True)
    if settings['provider'] == 'smtp':
        settings.update(host=fields.get('host', '').strip(), port=int(fields.get('port', '587')),
                        security=fields.get('security', 'starttls'), username=fields.get('username', '').strip())
    validate(settings)
    secret = fields.get('secret', '')
    if len(secret) > 4096 or secret != secret.strip() or any(c in secret for c in '\r\n\x00'):
        raise BackupError('Enter a valid API key or SMTP password')
    if settings['provider'] == 'resend' and secret and (not secret.isascii() or any(c.isspace() for c in secret)):
        raise BackupError('Enter a single Resend API key without spaces')
    with lock(directory):
        config = load_config(directory)
        previous = config.get('email_pending') or config.get('email', {})
        same = previous.get('provider', 'smtp') == settings['provider']
        if settings['provider'] == 'smtp':
            same = same and all(settings.get(k) == previous.get(k) for k in ('host', 'username'))
        path = None
        if secret:
            relative = f'keys/email-{uuid.uuid4().hex}.key'
            path = safe_path(directory, relative)
            path.parent.mkdir(exist_ok=True, mode=0o700)
            write_key(path, secret)
            settings['password_file'] = relative
        elif same and previous.get('password_file'):
            settings['password_file'] = previous['password_file']
        elif settings['provider'] == 'resend' or settings.get('username'):
            raise BackupError('Enter the API key or password; a changed SMTP server/login requires its password again')
        config['email_pending'] = settings
        try:
            atomic_json(directory / 'settings.json', config)
        except BaseException:
            saved = json.loads((directory / 'settings.json').read_text())
            if path and saved.get('email_pending', {}).get('password_file') != settings.get('password_file'):
                path.unlink(missing_ok=True)
            raise


def test(directory):
    from .runner import load_config
    from .notify import transport
    config = load_config(directory)
    settings = config.get('email_pending') or config.get('email', {})
    if not settings.get('enabled'):
        raise BackupError('Save email settings first')
    ident = uuid.uuid4().hex
    result = transport(settings, directory, 'test notification',
                       'This is an Immich Local Backup email delivery test. No backup was performed.', ident)
    if result != 'sent':
        raise BackupError(result)
    atomic_json(safe_path(directory, 'email-test.json'), {'fingerprint': fingerprint(directory, settings),
                'accepted_at': dt.datetime.now(dt.timezone.utc).isoformat()})
    return result


def tested(directory, settings):
    path = safe_path(directory, 'email-test.json')
    return path.exists() and json.loads(path.read_text()).get('fingerprint') == fingerprint(directory, settings)


def activate(directory, confirmed):
    from .runner import load_config, lock
    directory = Path(directory)
    if not confirmed:
        raise BackupError('Confirm that the test email arrived before switching delivery')
    with lock(directory):
        config = load_config(directory)
        settings = config.get('email_pending') or config.get('email', {})
        if not tested(directory, settings):
            raise BackupError('Send a successful test with these email settings first')
        # Freeze legacy success preference before disabling its old backend.
        from .reporting import mode
        config.setdefault('notification_mode', mode(config))
        config['email'] = settings
        config.pop('email_pending', None)
        config.setdefault('unraid', {})['enabled'] = False
        config['email_confirmed'] = fingerprint(directory, settings)
        atomic_json(directory / 'settings.json', config)


def migration_ready(directory):
    from .runner import load_config
    from .unraid import pending
    config = load_config(directory)
    settings = config.get('email', {})
    if config.get('unraid', {}).get('enabled') or not settings.get('enabled') or not settings.get('managed'):
        return False
    if config.get('email_confirmed') != fingerprint(directory, settings) or not tested(directory, settings):
        return False
    if list(pending(directory)):
        return False
    return not any(safe_path(directory, 'email-outbox').glob('*.json'))


def disable(directory, confirmed):
    from .runner import load_config, lock
    if not confirmed:
        raise BackupError('Confirm turning off email delivery; queued messages will be retained')
    with lock(directory):
        config = load_config(directory)
        config.setdefault('email', {})['enabled'] = False
        atomic_json(Path(directory) / 'settings.json', config)
