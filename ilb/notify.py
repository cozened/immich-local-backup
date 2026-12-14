# SPDX-License-Identifier: AGPL-3.0-only
import json
import re
import smtplib
import ssl
import time
import urllib.error
import urllib.request
from email.message import EmailMessage
from .storage import BackupError, private_text, safe_path

RESEND_URL = 'https://api.resend.com/emails'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def transport(settings, config_dir, subject, body, ident=None):
    """Return only fixed diagnostics; provider responses must never reach logs/UI."""
    if settings.get('provider', 'smtp') == 'resend':
        try:
            from .email_settings import validate
            validate(settings)
            key = private_text(safe_path(config_dir, settings['password_file']))
            data = json.dumps({'from': settings['from'], 'to': [settings['to']],
                               'subject': 'Immich Local Backup: ' + subject, 'text': body}).encode()
            headers = {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json', 'User-Agent': 'Immich-Local-Backup'}
            if ident:
                headers['Idempotency-Key'] = 'ilb-' + ident
            request = urllib.request.Request(RESEND_URL, data=data, headers=headers, method='POST')
            opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
            with opener.open(request, timeout=15) as response:
                result = json.loads(response.read(16385))
                if response.status not in (200, 201) or not re.fullmatch(r'[0-9a-fA-F-]{36}', result.get('id', '')):
                    raise ValueError()
            return 'sent'
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            if code in (400, 401, 403, 422):
                return 'Resend rejected the email; check API key, verified sender domain and recipient'
            if code == 429:
                return 'Resend rate or account limit reached; delivery will retry if queued'
            return 'Resend delivery failed; check provider availability and settings'
        except Exception:
            return 'Resend delivery failed; check settings, TLS and connectivity'
    try:
        message = EmailMessage()
        message['From'] = settings['from']
        message['To'] = settings['to']
        message['Subject'] = 'Immich Local Backup: ' + subject
        message.set_content(body)
        if ident:
            message['Message-ID'] = f'<{ident}@immich-local-backup.invalid>'
    except (KeyError, ValueError, TypeError):
        return 'Email configuration invalid'
    for attempt in range(3):
        try:
            security = settings.get('security', 'starttls')
            context = ssl.create_default_context()
            if security == 'tls':
                client = smtplib.SMTP_SSL(settings['host'], settings.get('port', 465), timeout=15, context=context)
            elif security == 'starttls':
                client = smtplib.SMTP(settings['host'], settings.get('port', 587), timeout=15)
            else:
                raise BackupError('Email security must be tls or starttls')
            with client as smtp:
                if security == 'starttls':
                    smtp.starttls(context=context)
                if settings.get('username'):
                    smtp.login(settings['username'], private_text(safe_path(config_dir, settings['password_file'])))
                if smtp.send_message(message):
                    raise BackupError('Email recipient rejected')
            return 'sent'
        except Exception:
            if attempt < 2:
                time.sleep(attempt + 1)
    return 'Email delivery failed; check SMTP configuration/connectivity'


def send(config, config_dir, subject, body, *, kind='failed', run_id=None, details=None, event_id=None):
    if config.get('unraid', {}).get('enabled'):
        from .unraid import queue
        try:
            return queue(config_dir, kind, run_id, details=details, event_id=event_id)
        except Exception:
            return 'Unraid notification queue failed; check config storage'
    settings = config.get('email', {})
    if not settings.get('enabled'):
        return 'disabled'
    if settings.get('managed'):
        from .email_queue import enqueue, status
        try:
            ident = enqueue(config_dir, subject, body, kind, run_id, event_id)
            return status(config_dir, ident)
        except Exception:
            return 'Email queue unavailable; check configuration storage'
    return transport(settings, config_dir, subject, body, event_id)
