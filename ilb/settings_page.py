# SPDX-License-Identifier: AGPL-3.0-only
"""Settings presentation: schedule, email setup and notification preferences."""
import datetime as dt
import html

from . import email_settings, reporting
from .email_queue import describe
from .storage import safe_path
from .schedule import WEEKDAYS


def esc(value):
    return html.escape(str(value), quote=True)


def render(config, directory, schedule_status, busy, form, format_time):
    checked = lambda value: ' checked' if value else ''
    frequency = config.get('schedule_frequency', 'daily')
    choices = ''.join(f'<option value="{value}"{" selected" if frequency == value else ""}>{label}</option>' for value, label in (('daily', 'Daily'), ('weekly', 'Weekly')))
    weekdays = ''.join(f'<label class="check"><input type="checkbox" name="weekday_{day}"{checked(day in config.get("schedule_days", [0]))}>{name}</label>' for day, name in enumerate(WEEKDAYS))
    fields = ('<label class="check schedule-switch"><input type="checkbox" name="schedule_enabled"' + checked(config.get('schedule_enabled', True)) + '>Automatic backups</label>'
              '<div class="schedule-fields"><div class="settings-row">'
              f'<div><label for="frequency">Repeat</label><select id="frequency" name="schedule_frequency">{choices}</select></div>'
              f'<div><label for="daily">Start time</label><input id="daily" name="daily_at" type="time" required value="{esc(config.get("daily_at", "03:00"))}"></div></div>'
              f'<fieldset id="weekly-days"><legend>Run on</legend><div class="weekdays">{weekdays}</div></fieldset>'
              f'<details class="settings-extra"><summary>Time zone <span class="detail-value">{esc(config.get("timezone", "UTC"))}</span></summary><label for="timezone">Time zone</label><input id="timezone" name="timezone" required maxlength="100" value="{esc(config.get("timezone", "UTC"))}">'
              '<p class="help-text">A missed time catches up later on the same scheduled day. Missed earlier days are skipped. Allow up to 30 seconds for a run to start.</p></details></div>')
    content = ('<div class="settings-page"><section class="card"><h2>Backup schedule</h2>'
               f'<p class="help-text">{esc(schedule_status)}</p>' + form('/settings/save', fields, 'Save schedule', 'primary', busy) + '</section>')
    content += _email(config, directory, busy, form, format_time)
    content += ('<details class="card settings-storage"><summary>Storage</summary>'
                '<p>Backups use the archive folder you selected in Docker or Unraid. Change that folder in your container settings, keeping the existing files and configuration together.</p></details></div>')
    return content


def _email(config, directory, busy, form, format_time):
    active = config.get('email', {})
    enabled = active.get('enabled', False)
    pending = config.get('email_pending')
    values = pending or active
    provider_name = lambda settings: 'Resend' if settings.get('provider') == 'resend' else 'SMTP'
    state = 'On' if enabled else ('Not enabled' if pending else 'Off')
    content = '<section class="card"><div class="settings-header"><h2>Email notifications</h2><span class="badge' + (' verified' if enabled else '') + '">' + state + '</span></div>'
    if enabled:
        content += '<div class="email-status"><div><strong>' + provider_name(active) + '</strong><p class="help-text wrap">To ' + esc(active.get('to', '')) + '</p></div>'
        if not pending:
            content += form('/settings/test-notification', '', 'Send test email', disabled=busy)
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
                content += '<details class="settings-extra"><summary>Test email missing?</summary><p class="help-text">Check spam and the recipient address. Provider acceptance does not confirm inbox delivery.</p>' + form('/settings/email-test', '', 'Send another test', disabled=busy) + '</details>'
            else:
                content += form('/settings/email-test', '', 'Send setup test', 'primary', busy)
            content += '</div>'
    if enabled or pending:
        editor_label = 'Edit email settings' if pending else 'Change email settings'
        content += '<details class="email-editor"><summary>' + editor_label + '</summary>' + _provider_form(values, busy, form) + '</details>'
    else:
        content += _provider_form(values, busy, form)
    content += '<div class="settings-divider"><h3>What to send</h3>'
    if not enabled:
        content += '<p class="help-text">You can save your preferences now. Emails start after setup is complete.</p>'
    choices = ''.join(f'<option value="{value}"{" selected" if reporting.mode(config) == value else ""}>{reporting.MODES[value]}</option>' for value in ('issues_only', 'every_success', 'weekly', 'monthly'))
    days = ''.join(f'<option value="{day}"{" selected" if config.get("summary_weekday", 0) == day else ""}>{name}</option>' for day, name in enumerate(WEEKDAYS))
    quiet_days = config.get('no_new_media_days', 0)
    quiet_label = f'After {quiet_days} days' if quiet_days else 'Off'
    fields = (f'<div class="settings-report-fields"><div><label for="notification-mode">Email me</label><select id="notification-mode" name="notification_mode">{choices}</select></div>'
              '<div id="summary-weekday"><label for="summary-day">Day</label>'
              f'<select id="summary-day" name="summary_weekday">{days}</select></div>'
              f'<div id="summary-time"><label for="summary-at">Report time</label><input id="summary-at" type="time" name="summary_at" required value="{esc(config.get("summary_at", "09:00"))}"></div></div>'
              '<p class="help-text">Failed, interrupted and stopped backups always send an alert.</p>'
              '<p class="help-text report-monthly">Sent on the first of each month, in ' + esc(config.get('timezone', 'UTC')) + '.</p>'
              '<p class="help-text report-weekly">A weekly report for each account, in ' + esc(config.get('timezone', 'UTC')) + '.</p>'
              f'<details class="settings-extra"><summary>No new media alert <span class="detail-value">{esc(quiet_label)}</span></summary>'
              f'<label for="quiet-days">Warn after this many days</label><input id="quiet-days" type="number" name="no_new_media_days" required min="0" max="3650" value="{esc(quiet_days)}">'
              '<p class="help-text">Warn when an account has no new photos or videos. Set 0 to turn this off. Individual accounts can override this under Accounts. A quiet library may be normal; this does not mean a backup failed.</p></details>')
    content += form('/settings/notifications', fields, 'Save preferences', 'primary', busy)
    upcoming = reporting.next_summary(config, dt.datetime.now(dt.timezone.utc))
    if upcoming and enabled:
        content += '<p class="help-text next-report">Next report: ' + esc(format_time(upcoming, config.get('timezone', 'UTC'))) + '</p>'
    content += '</div>'
    queued = list(safe_path(directory, 'email-outbox').glob('*.json'))
    if queued:
        count = f'{len(queued)} email' + ('s' if len(queued) != 1 else '')
        content += '<p class="notice email-queue">' + count + ' waiting. ' + esc((describe(directory, queued[0].stem) or 'Delivery status updated; refresh this page').removeprefix('queued for email; ')) + '</p>'
    content += '<details class="settings-extra"><summary>Delivery details</summary><p class="help-text">Pending emails: ' + str(len(queued)) + '. Unsent emails retry automatically while email is enabled. Keep the app running to send alerts and reports.</p>'
    last = reporting.read_state(directory).get('last_delivery')
    if last:
        result = (describe(directory, last['event_id']) if last.get('event_id') else None) or last['result']
        content += '<p class="help-text">Last report: ' + esc(result) + ' · ' + esc(format_time(last['at'], config.get('timezone', 'UTC'))) + '</p>'
    content += '<p class="help-text">Use an independent monitor to detect an offline app or server.</p></details>'
    if enabled:
        content += '<details class="settings-extra"><summary>Turn off email</summary>' + form('/settings/email-disable', '<label class="check"><input type="checkbox" name="confirm" value="disable" required>Stop sending emails and keep any queued messages.</label>', 'Turn off email', 'danger', busy) + '</details>'
    return content + '</section>'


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
