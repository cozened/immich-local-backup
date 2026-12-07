# Web dashboard (r3 private pilot)

Open your configured status port (8097 in the Unraid helper). Fresh installations default to username `backup` and password `immich-backup`, with changing it optional. Existing logins remain valid until changed. In r6, **Unraid → Docker → Immich Local Backup → Edit** has **Admin username** and **Admin password** fields. Enter the desired login and click Apply. Passwords must be at least 12 characters. Nonempty fields replace the saved values when the container starts; blank fields keep their saved values. You can change either field independently. Apply recreates/restarts the container, so finish or stop an active backup first. These are the backup dashboard credentials; they do not change any Immich account.

The `bash unraid-test.sh password` command displays the saved login locally. Custom credentials are kept together in private mode-600 `dashboard-auth.json`; untouched older installations still use `backup` and `dashboard-token`. Clearing the Unraid fields after a successful login does not remove the saved login. Without the helper, `docker exec immich-local-backup python -m ilb.entrypoint password` displays the login locally. The password field is masked in Unraid; it is still a container environment setting and a private plaintext value on disk. Use a trusted LAN or an HTTPS reverse proxy; HTTP Basic authentication and submitted API keys require TLS beyond a trusted local connection.

## Overview

- **Start backup** runs all enabled accounts in the service, independently of the browser. Closing the page does not stop it. CLI, schedule and GUI all share the same cross-process lock.
- **Pause** suspends the local downloader and cooperatively pauses listing, recovery and checksum verification. It never pauses jobs on the remote Immich server. Current filesystem operations or an API request may finish before the pause is acknowledged; an API attempt has a 60-second timeout.
- **Resume** continues the same paused run. Time paused does not count toward the downloader timeout. This is an in-process pause, not a resumable session across container restarts.
- **Stop** ends the current run, keeps completed originals, and marks the result `stopped`, never verified. Partial downloads may be retried from the beginning. Use Start for a new verification/backup run; there is no byte-level resume guarantee.
- The overview refreshes every five seconds while a job is active. Transfer counters refresh around every 30 seconds, and completed-file checksum counters around every ten seconds. A long single-file read or blocked I/O can delay an update. A file count is not an integrity result.

Pause, resume and stop also control jobs started by the daily scheduler or CLI, provided they use the same configuration folder and r3 code. Controls carry the specific run ID; an old page cannot stop a newer run. Stop does not turn off the daily schedule. Disable daily backups under Settings if you want future automatic runs stopped too.

A paused job still holds the run lock. Configuration changes and upgrades stay blocked until it completes or is stopped. Stopping the service requests a clean stop for GUI-started jobs and allows up to 75 seconds for their worker to finish; forced container/host termination can leave a run interrupted. The next new backup rechecks retained data.

## Accounts

Existing Tomas/Jonthor entries appear automatically; no reinitialization or re-entry of keys is needed.

- Add any number of accounts using a unique lowercase folder label, server URL and private API key.
- Saved keys are **write-only in the browser**. Forms never render existing key values or include submitted keys in redirects, errors or logs. Keys remain private mode-600 plaintext files on local storage, not encrypted by the app.
- Test connection checks account identity and photo listing, without downloading an original or writing remotely. It does not prove original-download permission or backup completeness.
- Replace API key validates the new key against the archive's bound server/user identity. It rejects another user's key. Before any archive identity has been established, replacement is allowed for an empty account destination so an initially mistyped/revoked key can be fixed.
- Disable backups retains the key, original files and archive identity. It excludes that account from future runs. Deleting archives or keys is deliberately not a dashboard action in this version.
- Account folder labels and the source server of an established account are fixed; add a separate label for another source. Settings/account mutations are refused while a backup is active.

Keys need `user.read`, `asset.read`, and `asset.download`. Adding a key makes no remote request; use Test connection and then a supervised backup.

## Settings

Set the daily time, IANA time zone (for example `Atlantic/Reykjavik`), daily scheduling on/off and success notifications. Defaults remain daily at 03:00 Atlantic/Reykjavik. Enabling a schedule after today's time may start a catch-up run; a manual run counts for that day.

Test notification uses your configured backend. The Unraid host bridge picks up queued messages within five minutes and routes them using Unraid's categories: success notice, stopped/test warning, failed/interrupted alert. An acknowledgement means handed to Unraid, not proof that email arrived. The bridge itself is installed/upgraded on the host; the container cannot configure host SMTP or run privileged host commands.

Storage mounts use Docker/Unraid settings. Fresh containers support authenticated initial account setup in the webpage, using the admin login configured in Unraid. Existing accounts and files are retained. The dashboard does not browse arbitrary host folders or grant itself new host access. A stopped host/app is not independently monitored by this version.

## Request protection

Every state-changing action requires dashboard authentication, a per-service random CSRF token and a bounded form POST. GET requests never change settings or job state. Responses use no-store caching, escaping, a restrictive content policy and same-origin referrer policy. No API-key reveal endpoint exists. These checks are covered by synthetic HTTP tests; this is not a third-party security audit or a public Internet deployment recommendation.

## License and source

The footer links to the GNU AGPL-3.0-only license and the exact source archive supplied with the image. Downloads require the existing dashboard login. The archive contains application/build inputs and the pinned modified immich-archiver, not your runtime configuration, credentials or photos. When changing/distributing the application, rebuild the image so the offered source matches the running code.
