# SPDX-License-Identifier: AGPL-3.0-only
"""Task-based settings pages with ordinary links styled as navigation tabs."""
import datetime as dt
import html
from zoneinfo import ZoneInfo

from . import email_settings, reporting
from .email_queue import describe
from .storage import safe_path
from .schedule import WEEKDAYS


TABS = (('/settings', 'Backup schedule'), ('/settings/notifications', 'Notifications'),
        ('/settings/email', 'Email delivery'))


def esc(value):
    return html.escape(str(value), quote=True)


def render(config, directory, schedule_status, busy, form, format_time, route='/settings'):
    links = ''.join(f'<a href="{path}"{" aria-current=\"page\"" if path == route else ""}>{label}</a>' for path, label in TABS)
    content = '<div class="settings-page"><nav class="settings-tabs" aria-label="Settings">' + links + '</nav>'
    if route == '/settings/notifications':
        content += _notifications(config, busy, form)
    elif route == '/settings/email':
        content += _email(config, directory, busy, form, format_time)
    else:
        content += _schedule(config, schedule_status, busy, form)
    return content + '</div>'


def _schedule(config, schedule_status, busy, form):
    checked = lambda value: ' checked' if value else ''
    frequency = config.get('schedule_frequency', 'daily')
    choices = ''.join(f'<option value="{value}"{" selected" if frequency == value else ""}>{label}</option>' for value, label in (('daily', 'Daily'), ('weekly', 'Weekly')))
    weekdays = ''.join(f'<label class="check"><input type="checkbox" name="weekday_{day}"{checked(day in config.get("schedule_days", [0]))}>{name}</label>' for day, name in enumerate(WEEKDAYS))
    fields = ('<label class="check schedule-switch"><input type="checkbox" name="schedule_enabled"' + checked(config.get('schedule_enabled', True)) + '>Automatic backups</label>'
              '<div class="settings-row">'
              f'<div><label for="frequency">Repeat</label><select id="frequency" name="schedule_frequency">{choices}</select></div>'
              f'<div><label for="daily">Start time</label><input id="daily" name="daily_at" type="time" required value="{esc(config.get("daily_at", "03:00"))}"></div></div>'
              f'<fieldset id="weekly-days"><legend>Run on</legend><div class="weekdays">{weekdays}</div></fieldset>'
              f'<label for="timezone">Time zone</label><input id="timezone" name="timezone" required maxlength="100" value="{esc(config.get("timezone", "UTC"))}">'
              '<p class="help-text">A missed time catches up later on the same scheduled day. Missed earlier days are skipped. Allow up to 30 seconds for a run to start.</p>')
    return ('<section class="card"><h2>Backup schedule</h2>'
            f'<p class="help-text">{esc(schedule_status)}</p>' + form('/settings/save', fields, 'Save backup schedule', 'primary', busy) + '</section>'
            '<section class="card settings-storage"><h2>Backup storage</h2>'
            '<p class="help-text">Backups use the archive folder you selected in Docker or Unraid. To change it, edit your container settings and keep your existing archives and configuration.</p></section>')


def _notifications(config, busy, form):
    enabled = config.get('email', {}).get('enabled', False)
    content = '<section class="card"><h2>Notifications</h2>'
    if not enabled:
        content += '<p class="notice">Email delivery is off. You can save preferences now, then <a href="/settings/email">set up email delivery</a>.</p>'
    choices = ''.join(f'<option value="{value}"{" selected" if reporting.mode(config) == value else ""}>{label}</option>' for value, label in
                      (('issues_only', 'No reports'), ('every_success', 'After every successful backup'), ('weekly', 'Weekly'), ('monthly', 'Monthly')))
    days = ''.join(f'<option value="{day}"{" selected" if config.get("summary_weekday", 0) == day else ""}>{name}</option>' for day, name in enumerate(WEEKDAYS))
    quiet_days = config.get('no_new_media_days', 0)
    fields = ('<h3>Problem alerts and recovery</h3><p class="help-text">Failed, interrupted and stopped backups are always emailed when delivery is enabled. '
              'After a failure or interruption, the first fully verified backup sends one recovery email, regardless of your report schedule. '
              'Stopping a backup intentionally does not trigger a recovery email.</p>'
              '<div class="settings-divider"><h3>Backup reports</h3>'
              f'<div class="settings-report-fields"><div><label for="notification-mode">Send a report</label><select id="notification-mode" name="notification_mode">{choices}</select></div>'
              '<div id="summary-weekday"><label for="summary-day">Day of the week</label>'
              f'<select id="summary-day" name="summary_weekday">{days}</select></div></div>'
              '<p class="help-text report-monthly">Sent at 00:00 on the first of each month, in ' + esc(config.get('timezone', 'UTC')) + '.</p>'
              '<p class="help-text report-weekly">Sent at 00:00 on the selected day, in ' + esc(config.get('timezone', 'UTC')) + '.</p>')
    upcoming = reporting.next_summary(config, dt.datetime.now(dt.timezone.utc))
    if upcoming and enabled:
        report_date = dt.datetime.fromisoformat(upcoming).astimezone(ZoneInfo(config.get('timezone', 'UTC'))).strftime('%d %b %Y')
        fields += '<p class="help-text">Next report: ' + esc(report_date) + ' (saved schedule).</p>'
    fields += ('</div><div class="settings-divider"><h3>Account activity</h3>'
               '<input type="hidden" name="activity_preferences" value="1">'
               f'<label class="check"><input id="activity-enabled" type="checkbox" name="activity_enabled"{" checked" if quiet_days else ""}>Warn if an account has no new photos or videos</label>'
               '<div class="activity-days">'
               f'<label for="quiet-days">Days without new media</label><input id="quiet-days" name="no_new_media_days" inputmode="numeric" maxlength="4" value="{esc(quiet_days or 30)}">'
               '<p class="help-text">Enter 1 to 3650 days. Individual accounts can override this under Accounts.</p></div>'
               '<p class="help-text">A quiet library may be normal. This warning does not mean a backup failed.</p></div>')
    return content + form('/settings/notifications', fields, 'Save notification preferences', 'primary', busy) + '</section>'


def _email(config, directory, busy, form, format_time):
    active = config.get('email', {})
    enabled = active.get('enabled', False)
    pending = config.get('email_pending')
    values = pending or active
    provider_name = lambda settings: 'Resend' if settings.get('provider') == 'resend' else 'SMTP'
    state = 'On' if enabled else ('Not enabled' if pending else 'Off')
    content = '<section class="card"><div class="settings-header"><h2>Email delivery</h2><span class="badge' + (' verified' if enabled else '') + '">' + state + '</span></div>'
    if enabled:
        content += '<div class="email-status"><div><strong>' + provider_name(active) + '</strong><p class="help-text wrap">To ' + esc(active.get('to', '')) + '</p></div>'
        if not pending:
            content += form('/settings/test-notification', '', 'Send test email')
        content += '</div>'
    elif not pending:
        content += '<p class="help-text">Set up email to receive alerts and backup reports.</p>'
    if pending or not enabled:
        tested = bool(pending and email_settings.tested(directory, pending))
        step = 3 if tested else (2 if pending else 1)
        content += '<ol class="email-steps" aria-label="Email setup">' + ''.join(f'<li{" aria-current=\"step\"" if step == i else ""}><span>{i}</span>{label}</li>' for i, label in enumerate(('Set up', 'Send test', 'Enable'), 1)) + '</ol>'
        if pending:
            content += '<div class="email-next"><h3>' + ('Confirm your test email' if tested else 'Test your email settings') + '</h3>'
            content += '<p class="help-text">' + provider_name(pending) + ' will send to ' + esc(pending['to']) + '.' + (' Current email stays on until you enable these settings.' if enabled else '') + '</p>'
            if tested:
                content += form('/settings/email-activate', '<label class="check"><input type="checkbox" name="confirm" value="received" required>I received the test email.</label>', 'Enable these email settings', 'primary', busy)
                content += '<p class="help-text">Missing the test? Check spam and the recipient address.</p>' + form('/settings/email-test', '', 'Send another test', disabled=busy)
            else:
                content += form('/settings/email-test', '', 'Send setup test', 'primary', busy)
            content += '</div>'
    content += '<div class="settings-divider"><h3>' + ('Edit connection' if enabled or pending else 'Connection settings') + '</h3>' + _provider_form(values, busy, form) + '</div></section>'
    queued = list(safe_path(directory, 'email-outbox').glob('*.json'))
    content += '<section class="card"><h2>Delivery status</h2>'
    content += '<p class="help-text">' + (str(len(queued)) + ' email' + ('s' if len(queued) != 1 else '') + ' waiting to send.' if queued else 'No emails waiting to send.') + '</p>'
    if queued:
        content += '<p class="notice email-queue">' + esc(describe(directory, queued[0].stem) or 'Delivery status updated; refresh this page') + '</p>'
    last = reporting.read_state(directory).get('last_delivery')
    if last:
        result = (describe(directory, last['event_id']) if last.get('event_id') else None) or last['result']
        content += '<p class="help-text">Last report: ' + esc(result) + ' · ' + esc(format_time(last['at'], config.get('timezone', 'UTC'))) + '</p>'
    content += '<details class="settings-extra"><summary>How delivery works</summary><p class="help-text">Unsent emails retry automatically while email is enabled. Keep the app running to send alerts and reports. Provider acceptance does not confirm inbox receipt. Use an independent monitor to detect an offline app or server.</p></details></section>'
    if enabled:
        content += '<section class="card"><h2>Disable email</h2><p class="help-text">Stops all email alerts and reports. Your settings and queued messages are kept.</p>' + form('/settings/email-disable', '<label class="check"><input type="checkbox" name="confirm" value="disable" required>I want to disable email delivery.</label>', 'Disable email', 'danger', busy) + '</section>'
    return content


def _provider_form(values, busy, form):
    provider = values.get('provider', 'smtp' if values.get('host') else 'resend')
    options = ''.join(f'<option value="{value}"{" selected" if provider == value else ""}>{label}</option>' for value, label in (('resend', 'Resend API'), ('smtp', 'SMTP server')))
    fields = (f'<label for="email-provider">Email service</label><select id="email-provider" name="provider">{options}</select>'
              '<p class="help-text resend-fields">Use a sending-only API key and a sender address on your verified Resend domain.</p>'
              '<div class="settings-row">'
              f'<div><label for="email-from">Sender address</label><input id="email-from" name="from" type="email" required maxlength="254" value="{esc(values.get("from", ""))}" placeholder="backup@example.com"></div>'
              f'<div><label for="email-to">Send emails to</label><input id="email-to" name="to" type="email" required maxlength="254" value="{esc(values.get("to", ""))}" placeholder="you@example.com"></div></div>'
              '<div class="smtp-fields"><div class="settings-row">'
              f'<div><label for="email-host">SMTP server</label><input id="email-host" name="host" maxlength="253" value="{esc(values.get("host", ""))}" placeholder="smtp.example.com"></div>'
              f'<div><label for="email-port">Port</label><input id="email-port" name="port" inputmode="numeric" maxlength="5" value="{esc(values.get("port", 587))}"></div></div>'
              '<label for="email-security">Connection</label><select id="email-security" name="security">' + ''.join(f'<option value="{value}"{" selected" if values.get("security", "starttls") == value else ""}>{label}</option>' for value, label in (('starttls', 'STARTTLS (usually port 587)'), ('tls', 'TLS (usually port 465)'))) + '</select>'
              f'<label for="email-user">Username (if required)</label><input id="email-user" name="username" maxlength="254" autocomplete="username" value="{esc(values.get("username", ""))}"></div>'
              '<label for="email-secret"><span class="resend-fields">API key</span><span class="smtp-fields">Password (if required)</span></label><input id="email-secret" name="secret" type="password" maxlength="4096" autocomplete="new-password">'
              '<p class="help-text">Saved privately and never displayed. Leave blank to keep a saved credential.<span class="smtp-fields"> Changing the SMTP server or username requires its password again.</span></p>')
    return form('/settings/email-save', fields, 'Save email settings', 'primary', busy)
