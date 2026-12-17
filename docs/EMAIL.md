# Container email delivery

From beta.6, notification setup and delivery run inside the same Docker container on Unraid and other hosts. Fresh installations need no host helper, plugin, cron job, extra container or manually edited configuration file. Full weekly/monthly reports are in the email body, including every configured account; they require no dashboard link. Existing verification, scheduling and notification-frequency choices are preserved.

## Configure and activate

In **Settings → Email delivery**, choose:

- **Resend API:** enter your API key, sender address on your verified Resend domain and recipient. Use a sending-only key, restricted to the sending domain if desired. The app calls `https://api.resend.com/emails` directly with TLS verification and refuses redirects. See [Resend setup](https://resend.com/docs/api-reference/emails/send-email) and [sending domains](https://resend.com/docs/dashboard/domains/introduction).
- **SMTP:** enter server hostname, port, TLS (usually 465) or STARTTLS (usually 587), username/password if required, sender and recipient. Certificates are verified. Use the credentials or app password required by your mail provider. Existing SMTP JSON settings remain compatible; the dashboard migration enables the new persistent queue.

Choose your **Email service**, then click **Save email settings** and **Send setup test**. Saving/testing a candidate leaves the current email delivery active. Check the actual recipient inbox, tick **I received the test email**, then **Enable these email settings**. A provider-accepted test and matching settings are required. Activation preserves the notification cadence, removes any retired host settings, and recovers queued private-pilot messages into the container queue automatically. Previously queued notifications retain their event IDs and are delivered once through the new worker under normal operation. Delivery cannot guarantee exactly once across crashes.

Once email is on, the service and recipient are shown at a glance. Edit the visible connection fields to change them, or use **Send test email** to test the active setup. Saved credentials are never displayed. Leave the credential field blank to retain it for that provider. Changing an SMTP server/login requires entering its password again. Credentials are private mode-600 plaintext files under `/config/keys`, not encrypted by this application; keep the configuration volume private and backed up. No credentials or unrestricted provider diagnostics are put into page output or logs.

On the separate **Settings → Notifications** tab, choose **No reports**, **After every successful backup**, **Weekly** or **Monthly** under **Backup reports**, then **Save notification preferences**. Problem alerts remain separate from reports. The visible **Account activity** checkbox enables no-new-media warnings; enter 1 to 3650 days when enabled, or uncheck it to turn off the global warning. New installs default to Monthly summary and a 30-day activity warning. Reports are due at 00:00 in the backup time zone: monthly on the first, weekly on the selected day. There is no separate report-time setting; older saved report times are ignored. Delivery follows the next reporting and email-worker checks, and waits for an active backup to finish. Immediate failed/interrupted/stopped alerts remain enabled once delivery is configured. Quiet-library warnings are independent of verification.

## Delivery and retries

### Recovery after a backup failure

Changing-library errors first use the app's automatic account retries: three attempts total, with one-minute and five-minute waits. No failure message is sent for an intermediate source change. If retries are exhausted, the run fails normally and sends its failure alert. This automatic retry does not apply to authentication, storage, ownership or corruption errors.

When email delivery is enabled, the first fully verified backup after a failed or interrupted run sends **Backup recovered** immediately, independently of No reports, Weekly or Monthly. The email includes the first problem time, recovery time and each account's newly verified originals and size. Multiple failures remain one unresolved episode until every enabled account in a run verifies. The recovery email replaces that run's ordinary success email when After every successful backup is selected; later successful runs follow the saved report preference again.

An intentionally stopped backup does not open a recovery episode. Stopping a later retry also does not erase an existing failure. A subsequent failure after recovery opens a new episode. Updating does not resend old recoveries; an existing unresolved failure can be closed by the next fully verified run.

Recovery events are committed in the same local history transaction as the verified run, then queued by the normal in-container reporter. A restart before queueing preserves the event. Queueing failures retry after ten minutes, and queued messages use the existing delivery retries and stable event IDs. Recovery email does not enable disabled delivery; no new recovery event is created while email is off. Already retained messages wait while delivery is off, like other queued email. Delivery acceptance still cannot prove inbox receipt.

### Background delivery

The container queues messages durably before a background worker sends them. It checks every 30 seconds, retries failures with increasing delays up to one hour, and retains unsent messages across container recreation with the same config volume. Failed messages and their fixed diagnostics are visible in Settings; **Email delivery → Delivery status** shows pending counts and the latest report status; accepted run notifications update history. Changing and activating credentials makes retained messages eligible at the next worker check. The delivery worker has its own lock and does not hold the backup lock. Notifications can be turned off in the dashboard while retaining the queue.

Resend uses a stable idempotency key for each queued event and a fixed payload across retries. Resend retains these keys for [24 hours](https://resend.com/docs/dashboard/emails/idempotency-keys). SMTP Message-IDs and local receipts reduce accidental repeats but are not an exactly-once delivery guarantee. A crash after remote acceptance before local acknowledgement can repeat email, particularly beyond Resend's window. Acceptance by SMTP or Resend is not proof of inbox receipt; the migration's explicit checkbox records your confirmation of the test.

The app and its email provider must be reachable for delivery. An independent monitor is still needed for an offline app or host.

## Remove an existing Unraid host helper

This is a one-time retirement procedure for the private Unraid pilot, not a setup step for users. The host backend, enable/forward commands, pilot installer and offline bundles are removed from beta.7. Complete the following procedure while running beta.6 before upgrading that private pilot. Use the [beta.6 setup instructions](https://github.com/cozened/immich-local-backup/blob/v0.1.0-beta.6/docs/EMAIL.md) to configure, test and activate Resend/SMTP on that pilot. Wait for Pending emails to reach zero. The retired helper stops receiving new queue entries once the app switches to direct email. Any old queued events move to the new queue before their old files are removed.

On Unraid, download and preview the cleanup script:

```bash
curl --fail --location --proto '=https' --tlsv1.2 \
  https://raw.githubusercontent.com/cozened/immich-local-backup/v0.1.0-beta.6/packaging/unraid-cleanup.sh \
  -o /tmp/immich-local-backup-cleanup.sh &&
bash /tmp/immich-local-backup-cleanup.sh
```

After reviewing the preview:

```bash
bash /tmp/immich-local-backup-cleanup.sh --apply
```

The script targets the normal `immich-local-backup` container. It checks the app's confirmed test/setup and empty queues, locks against an active legacy forwarder, and refuses unknown helper files, symlinks or modified cron entries. It removes only the known host helper/path file and its current/legacy cron files, refreshes Unraid cron, and preserves other plugin jobs. A cron refresh failure restores the saved cron entries and leaves the helper intact. A private recovery copy in `/tmp` remains until reboot. The script never removes a container, Docker template, application config, account key, archive or backup schedule. If it refuses unfamiliar files, inspect those files rather than removing unrelated server content.
