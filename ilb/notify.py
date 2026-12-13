# SPDX-License-Identifier: AGPL-3.0-only
import smtplib
import ssl
import time
from email.message import EmailMessage
from .storage import BackupError, private_text, safe_path


def send(config, config_dir, subject, body, *, kind="failed", run_id=None, details=None, event_id=None):
    if config.get("unraid", {}).get("enabled"):
        from .unraid import queue
        try:
            return queue(config_dir, kind, run_id, details=details, event_id=event_id)
        except Exception:
            return "Unraid notification queue failed; check config storage"
    settings = config.get("email")
    if not settings or not settings.get("enabled"):
        return "disabled"
    try:
        message = EmailMessage()
        message["From"] = settings["from"]
        message["To"] = settings["to"]
        message["Subject"] = "Immich Local Backup: " + subject
        message.set_content(body)
    except (KeyError, ValueError, TypeError):
        return "Email configuration invalid"
    last_error = ""
    for attempt in range(3):
        try:
            mode = settings.get("security", "starttls")
            context = ssl.create_default_context()
            if mode == "tls":
                client = smtplib.SMTP_SSL(settings["host"], settings.get("port", 465), timeout=15, context=context)
            elif mode == "starttls":
                client = smtplib.SMTP(settings["host"], settings.get("port", 587), timeout=15)
            else:
                raise BackupError("Email security must be tls or starttls")
            with client as smtp:
                if mode == "starttls":
                    smtp.starttls(context=context)
                if settings.get("username"):
                    password = private_text(safe_path(config_dir, settings["password_file"]))
                    smtp.login(settings["username"], password)
                refused = smtp.send_message(message)
                if refused:
                    raise BackupError("Email recipient rejected")
            return "sent"
        except Exception:
            # SMTP responses can echo credentials or message content.
            last_error = "Email delivery failed; check SMTP configuration/connectivity"
            if attempt < 2:
                time.sleep(attempt + 1)
    return last_error
