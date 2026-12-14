# Web dashboard (beta)

Open your configured status port (8097 in the Unraid helper). Fresh installations default to username `admin` and password `immich-backup`, with changing it optional. Existing logins remain valid until changed. Since r6, **Unraid → Docker → Immich Local Backup → Edit** has **Admin username** and **Admin password** fields. Enter the desired login and click Apply. From r8, passwords must be at least 4 characters. Nonempty fields replace the saved values when the container starts; blank fields keep their saved values. You can change either field independently. Apply recreates/restarts the container, so finish or stop an active backup first. These are the backup dashboard credentials; they do not change any Immich account.

The `bash unraid-test.sh password` command displays the saved login locally. New and updated credentials are kept together in private mode-600 `dashboard-auth.json`; untouched older installations still use `backup` and `dashboard-token`. Clearing the Unraid fields after a successful login does not remove the saved login. Without the helper, `docker exec immich-local-backup python -m ilb.entrypoint password` displays the login locally. The password field is masked in Unraid; it is still a container environment setting and a private plaintext value on disk. Use a trusted LAN or an HTTPS reverse proxy; login credentials, session cookies and submitted API keys require TLS beyond a trusted local connection.

## Dashboard sign-in

From r9, use the Sign in page. Standard `username` and `current-password` autocomplete fields support browser/password-manager autofill, using the same saved login as before. HTTP Basic popups are no longer used. Sign out revokes the current browser session and does not stop a backup.

Sessions expire after 30 minutes without an authenticated request, 12 hours total, or a service restart. Sign in again with your saved credentials. Session values contain no password or API key and are not saved to disk.

Cookies are HttpOnly, SameSite=Strict and limited to the app host/path. For an HTTPS reverse proxy, set `ILB_COOKIE_SECURE=true` (Unraid: **HTTPS cookies**) so cookies are sent only over HTTPS. Leave it false for direct HTTP on your LAN; enabling it there prevents login. Proxy request headers cannot change this setting.

## URL errors and parallel dashboards (beta.2)

Malformed server addresses, invalid IPv6 syntax and invalid ports show an error without saving setup or ending the login session. Use the full server address, for example `https://x.pixelunion.eu`. Missing a domain suffix can still produce a syntactically valid address; setup saves locally without a remote request, and **Test connection** reports unreachable servers while keeping the account and session. Local hostnames, HTTP, custom ports and IPv6 remain supported.

From `0.1.0-beta.2`, each installation has a stable private cookie namespace in `dashboard-cookie.json`. This prevents a test dashboard on another port of the same host from replacing the main dashboard's cookie. Session values remain in memory and expire on restart. When still using `0.1.0-beta.1`, use a private browser window for a second installation until updating.

## Overview

Dashboard sizes use decimal kB, MB, GB and TB (1 GB = 1,000,000,000 bytes), consistently across totals, account cards, progress and backup history. Stored byte counts are unchanged.

- **Start backup** runs all enabled accounts in the service, independently of the browser. Closing the page does not stop it. CLI, schedule and GUI all share the same cross-process lock.
- **Pause** suspends the local downloader and cooperatively pauses listing, recovery and checksum verification. It never pauses jobs on the remote Immich server. Current filesystem operations or an API request may finish before the pause is acknowledged; an API attempt has a 60-second timeout.
- **Resume** continues the same paused run. Time paused does not count toward the downloader timeout. This is an in-process pause, not a resumable session across container restarts.
- **Stop** ends the current run, keeps completed originals, and marks the result `stopped`, never verified. Partial downloads may be retried from the beginning. Use Start for a new verification/backup run; there is no byte-level resume guarantee.
- The overview refreshes every five seconds while a job is active. Transfer counters refresh around every 30 seconds, and completed-file checksum counters around every ten seconds. A long single-file read or blocked I/O can delay an update. A file count is not an integrity result.

Pause, resume and stop also control jobs started by the daily scheduler or CLI, provided they use the same configuration folder and r3 code. Controls carry the specific run ID; an old page cannot stop a newer run. Stop does not turn off the daily schedule. Disable daily backups under Settings if you want future automatic runs stopped too.

A paused job still holds the run lock. Configuration changes and upgrades stay blocked until it completes or is stopped. Stopping the service requests a clean stop for GUI-started jobs and allows up to 75 seconds for their worker to finish; forced container/host termination can leave a run interrupted. The next new backup rechecks retained data.

## Accounts

Fresh setup shows `https://x.pixelunion.eu` as an example only; enter your own server URL. When adding another account, the form starts with your existing configured server URL.

Existing account entries appear automatically; no reinitialization or re-entry of keys is needed.

- Add any number of accounts using a unique folder label (for example, `John Doe`), your server URL and a private API key. Labels accept 1–40 ASCII letters, numbers, spaces, underscores and hyphens, start with a letter and cannot end with a space. Labels differing only by letter case are treated as duplicates. The archive folder keeps the label exactly as entered; existing labels and folders are unchanged.
- Saved keys are **write-only in the browser**. Forms never render existing key values or include submitted keys in redirects, errors or logs. Keys remain private mode-600 plaintext files on local storage, not encrypted by the app.
- Test connection checks account identity and photo listing, without downloading an original or writing remotely. It does not prove original-download permission or backup completeness.
- Replace API key validates the new key against the archive's bound server/user identity. It rejects another user's key. Before any archive identity has been established, replacement is allowed for an empty account destination so an initially mistyped/revoked key can be fixed.
- Disable backups retains the key, original files and archive identity. It excludes that account from future runs.
- From beta.3, open **Remove account**, tick the confirmation, then click **Remove account**. This removes the account from future backups and deletes its app-managed API key unless another configured account uses that same key file. Custom/unmanaged key paths are retained. Original photos/videos, sidecars, archive identities, manifests and history are always kept; nothing is deleted remotely. Removal is blocked while a backup is active.
- Removing the last account disables automatic scheduling and leaves the dashboard usable with zero accounts, including after a restart. Add an account again through Accounts or the CLI; re-enable scheduling when ready. A retained archive still enforces its bound server/user identity if the same label is added again. A different spelling that collides only by letter case is refused.
- Account folder labels and the source server of an established account are fixed; add a separate label for another source. Settings/account mutations are refused while a backup is active.

Keys need `user.read`, `asset.read`, and `asset.download`. Adding a key makes no remote request; use Test connection and then a supervised backup.

## Settings

Choose **Daily** or **Weekly**, a start time, an IANA time zone (for example `Atlantic/Reykjavik`), automatic scheduling on/off. Notification preferences are saved separately, so changing the backup schedule keeps your notification choices. Weekly supports one or more weekdays; for example, select Monday and Thursday for two backups each week. Defaults and existing configurations remain daily at 03:00 Atlantic/Reykjavik unless you change them. Overview and Settings show the next automatic run, a due/waiting message, or that automatic backups are disabled. Weekday choices appear immediately when Weekly is selected and are hidden in Daily mode. Switching modes keeps the checked days, including when saving Daily and returning to Weekly later. Weekly days are ignored by daily scheduling. From r15, a backup started before the daily time does not skip a later scheduled run that day. A run started at or after the configured time counts for that occurrence, including failed or stopped runs. Moving the daily time later today allows another automatic run. Enabling a past time may start a catch-up run on the same selected day. Weekly backups do not replay missed earlier days; on an unselected day the next chosen weekday is shown. Settings reload every 30 seconds, so allow up to 30 seconds after the chosen minute. The idle overview refreshes every 30 seconds while scheduling is enabled; active runs refresh every five seconds.

From beta.4, Notifications offers **Issues only**, **Every successful backup**, **Weekly summary**, or **Monthly summary**. Failures, interrupted runs and requested stops still notify immediately. Weekly reports cover the preceding calendar week ending on the chosen weekday; monthly reports cover the preceding month and are sent on the first. Both use the summary time and backup time zone. The first report starts when that mode is enabled. The dashboard shows the next summary and last report dispatch. A running backup delays the next reporting check; report delivery has a separate lock so it cannot block Start or account settings. Restart catch-up sends only the latest missed period, not a backlog.

Summaries include run outcomes and newly verified original counts/bytes for each currently configured account. An initial backup counts its whole library; unchanged runs add zero, and retained remote deletions do not add again. Legacy runs have no new-file counts and are marked unavailable. Counts come from committed verified account results, including successful accounts in a partially failed run. A stopped or failed account is not counted as a verified addition. A crash between writing a manifest and recording its account result can undercount that run's additions; this does not change file verification.

From beta.5, fresh web and CLI installations default to **Monthly summary** at **09:00** in the backup time zone, with **No-new-media warning after days** set to **30**. Notification delivery remains disabled until you configure SMTP or the Unraid helper. Existing installations keep their saved preferences, including older off/zero settings. Set the warning threshold to 0 to turn it off. For example, 30 sends one warning after 30 days with no newly backed-up originals, starting from a known new addition or the first verified backup observed by this reporting version. New additions reset the warning. Accounts → New-media monitoring can override the global threshold: blank inherits it; 0 disables it. Disabled accounts do not warn. These are upload/activity hints, not evidence of corrupt or missing backups. Quiet libraries may be expected. The same account is also flagged in summaries and on Accounts. Changing notification preferences never changes backup integrity status.

Existing installations retain their previous successful-run email behavior until you save a different notification mode. From beta.6, configure/test/activate Resend or SMTP under Email delivery to send directly from the container. Older Unraid installations keep their bridge until that migration; the old-bridge capability gate applies only while using it. See [email setup and cleanup](EMAIL.md). Reporting needs the app running; an external monitor is still required to detect an offline app/host. SMTP/report failures retry after ten minutes. Delivery deduplication survives ordinary restarts, but a crash after delivery before its local acknowledgement can cause a repeat. Existing backup-failure SMTP retry behavior is unchanged.

Email delivery now has dashboard forms for Resend and SMTP, a setup test and explicit received-email confirmation before activation. Saved secrets are never displayed. The worker persists/retries queued messages independently of backup controls; failures and pending counts appear in Settings. See [email delivery](EMAIL.md).

Test notification uses your configured backend. The Unraid host bridge picks up queued messages within five minutes and routes them using Unraid's categories: success notice, stopped/test warning, failed/interrupted alert. An acknowledgement means handed to Unraid, not proof that email arrived. From r14, bridge installation checks its generated entry in `/etc/cron.d/root`; that check establishes registration, not delivery. The bridge itself is installed/upgraded on the host; the container cannot configure host SMTP or run privileged host commands.

Storage mounts use Docker/Unraid settings. Fresh containers support authenticated initial account setup in the webpage, using the admin login configured in Unraid. Existing accounts and files are retained. The dashboard does not browse arbitrary host folders or grant itself new host access. A stopped host/app is not independently monitored by this version.

## Archive share access

New account/date folders and media follow the selected archive folder's permissions and default ACLs. Directory access is inherited; ordinary files inherit read/write access without execute bits. The archiver gets its own creation mask, so API keys, dashboard credentials and configuration stay private. Internal `.ilb` state and the archive marker stay private too.

For Unraid SMB access, pre-create/select an archive folder with the access you want. The app preserves that destination's permissions and uses PUID/PGID for ownership (normally nobody/users, 99/100). Container bind mounts cannot inspect the host folder above their mount; host parent/share access is managed in Unraid. Existing archives are not automatically rewritten on upgrade, so an older owner-only archive may need a scoped repair. Keep untrusted writers out of the archive.

## Request protection

Every state-changing action requires dashboard authentication, a random CSRF token bound to that browser session and a bounded form POST. GET requests never change settings or job state. Responses use no-store caching, escaping, a restrictive content policy and same-origin referrer policy. No API-key reveal endpoint exists. These checks are covered by synthetic HTTP tests; this is not a third-party security audit or a public Internet deployment recommendation.

## About

The About page explains how downloads and verification work, file retention, and recovery by opening or re-uploading originals. It credits PixelUnion's immich-archiver, links to the pinned upstream revision, and describes our local engine changes and the app's role. It also explains the original-media scope, database/album restore limitations, notification-delivery limits, and links to the bundled source and license. The page is available after sign-in, including during first-time setup and while a backup is running.

## License and source

The footer links to the GNU AGPL-3.0-only license and the exact source archive supplied with the image. Downloads require the existing dashboard login. The archive contains application/build inputs and the pinned modified immich-archiver, not your runtime configuration, credentials or photos. When changing/distributing the application, rebuild the image so the offered source matches the running code.
