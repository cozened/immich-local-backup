# Immich Local Backup

A Docker-first application for verified original photos and videos from remote Immich accounts. Unraid is an optional template using the same image.

**Early beta, not a stable release.** Originals come first. Albums, database export, full account reconstruction and automatic archive pruning are outside this version.

## Standalone deployment requirement

The application must be a complete, standalone Docker container. Normal installation and operation must use the dashboard or standard container settings: select configuration/archive mounts and a web port, then enter account and notification-provider settings. Scheduling, verification, reporting and notification delivery must run inside the container. Normal Docker image updates must update all application components without a separate host update step.

Required features must not depend on custom host scripts, host cron entries, host package installation, an Unraid plugin, a second companion container, manual configuration-file edits, or privileged access to host services/the Docker socket. Unraid is an optional installation template for the same portable application. A user's existing Immich server and chosen external email/notification provider are configured services, not extra host software we install.

**Email setup:** Resend and SMTP are configured and tested in the dashboard and delivered by an in-container worker. The private pilot's retired host integration has a guarded one-time cleanup script; it is not part of new installations. See [email setup and migration](docs/EMAIL.md).

**Reporting direction:** send the full monthly report directly in the email, including backup results, new originals and storage added per account, and inactivity warnings. Reading the report must not require a dashboard link or dashboard access. Immediate issue alerts remain separate. Email delivery uses the configured mail provider. Reports include every configured account directly in the email.

## Implemented

- Independent account keys/folders, daily or selected-weekday scheduling, manual runs and persistent history.
- Password-protected dashboard with first-use setup, account/key management, schedule settings, Start/Pause/Resume/Stop and readable progress/history. Local initialization remains available.
- Pinned PixelUnion immich-archiver with an explicit local hardening patch.
- Download checksums, full archive SHA-1/SHA-256 verification and retained-file integrity checks.
- Remote-deleted files remain local. Metadata generations remain in manifests without automatic pruning.
- Missing destination detection, free-space reserve, identity checks, locking and timeout/cancellation.
- Interrupted-write orphan preservation and recovery of missing sidecars from verified history.
- Immediate issue alerts with optional weekly/monthly per-account summaries and configurable no-new-media warnings. Dashboard-configured Resend HTTPS API or SMTP with persistent queued delivery/retries; delivery disabled until configured.
- Secret-free progress stages/counters in terminal, status command and dashboard; local account-addition command remains available.
- Non-root application, read-only container root and no Docker socket. Native first-use setup has a limited root bootstrap for empty mount folders, then drops privileges.

## Install

The source and Linux amd64 container image are public. See the [beta releases](https://github.com/cozened/immich-local-backup/releases) for version notes:

```bash
docker pull ghcr.io/cozened/immich-local-backup:beta
```

For installation through the Unraid Docker tab, see [Unraid installation instructions](docs/UNRAID.md). A Community Apps listing is pending. The source-build route below remains available.

Requires Docker with Compose. Create dedicated empty folders, owned by the runtime UID/GID (default 1000:1000). Do not select an existing Immich upload directory.

```bash
mkdir -p config backups
chmod 700 config
docker compose build
docker compose run --rm backup init
docker compose run --rm backup run
docker compose up -d
```

To select other host folders or permissions, create a private `.env` before initialization:

```dotenv
PUID=1000
PGID=1000
CONFIG_DIR=./config
BACKUP_DIR=./backups
LISTEN_ADDRESS=127.0.0.1
WEB_PORT=8080
```

Bind-mount folders must already exist. Use dedicated directories: Compose applies private SELinux `Z` labels. Do not relabel a share used by unrelated containers.

A fresh installation defaults to username `admin` and shared password `immich-backup`. Changing it is optional. Set `ILB_ADMIN_PASSWORD` (at least 4 characters) and `ILB_ADMIN_USERNAME` for your own login. Nonempty values also update an existing dashboard login on startup; blank values retain the saved login. Set them in a private Compose `.env` or the Unraid Admin username/password fields. The r5 `ILB_SETUP_PASSWORD` variable remains supported for first use only. Web setup keeps daily scheduling disabled until a supervised first run.

Initialization requires your own server URL (for example, `https://x.pixelunion.eu`), account labels (for example, `John Doe`) and private keys. Labels can contain spaces and uppercase letters and become the archive folder names. It creates a destination marker, not a backup. Integration tests verified `user.read`, `asset.read` and `asset.download` on ordinary upstream Immich v3.4.2 users; hosted forks may differ. Administrator/database permissions are unnecessary.

The dashboard is at http://127.0.0.1:8080. See [GUI operation](docs/GUI.md) for login configuration, account management, schedule settings and job controls. The fresh-install default login is `admin` / `immich-backup`; existing logins are preserved. Unchanged older logins use `config/dashboard-token`; new and updated credentials are saved together in private `config/dashboard-auth.json`. Sign in on the dashboard login page; standard username/password autofill is supported. Sessions use private cookies and include Sign out. Set `ILB_COOKIE_SECURE=true` when using an HTTPS reverse proxy. Use an SSH tunnel or TLS reverse proxy beyond a trusted local connection. Do not expose this prototype directly to the Internet.

## Schedule and notifications

Edit `config/settings.json`. Default: daily at 03:00 in `Atlantic/Reykjavik`. In the dashboard choose Daily or Weekly and select one or more weekdays. Overview and Settings show the next run. Existing settings without `schedule_frequency` remain daily; weekly JSON uses `"schedule_frequency": "weekly"` and `"schedule_days": [0, 3]` for Monday and Thursday (Monday=0, Sunday=6). The existing `daily_at` field is the start time in both modes. Settings reload every 30 seconds. Accounts run sequentially. A backup started before today's scheduled time does not suppress that occurrence. A run started at or after the configured time counts for it, including failed/stopped runs, so the scheduler does not retry the same occurrence repeatedly. Moving the time later today allows another run. Starting/enabling the service after an unhandled time catches up once on that selected day. Missed earlier days are not replayed. On a DST change, repeated times use their first occurrence and nonexistent times shift forward by the clock change.

Settings separates Backup schedule, Notifications and Email delivery into three tabs. The login page and sidebar show the installed build version. Fresh installations default to monthly summaries and a 30-day no-new-media warning. Monthly reports are due at 00:00 on the first; weekly reports at 00:00 on the selected weekday, in the backup time zone. This also replaces older saved report times; other notification preferences are preserved. Delivery remains disabled until a backend is configured.

When email is enabled, a failure or interruption is followed by one **Backup recovered** email after the first fully verified backup, independent of the report cadence. It includes problem/recovery times and each account's new-original counts and sizes. Intentional stops alone do not trigger recovery alerts. Events survive restarts and use the existing container email queue; no additional setup is required.

Library changes during a backup retry automatically per account: up to three attempts, with one-minute and five-minute waits. Retained downloads are reused and full verification is repeated. Pause/Stop remain available, and a failure alert is sent only if retries are exhausted. Other errors still fail normally; future scheduled backups remain independent.

Configure email in **Settings → Email delivery**: choose Resend API or SMTP, save, send the setup test, confirm it arrived and activate. Settings include all provider credentials and addresses; no host helper or config-file edits are required. Existing delivery remains active until the tested replacement is explicitly activated. Full weekly/monthly reports stay in the email body. See [email setup, retries and legacy Unraid cleanup](docs/EMAIL.md).

Delivery is queued persistently under `/config` and handled by a background worker inside the container. Provider failures appear in Settings and retry automatically. Queued messages and local acceptance receipts survive normal container updates with the same config volume. Email acceptance does not guarantee inbox receipt. `/healthz` checks web-service liveness; independent monitoring is needed for an offline host/app.

## Manual operation and recovery

```bash
docker compose run --rm backup run
docker compose run --rm backup status
docker compose run --rm backup add-account
```

Originals are ordinary files under `/backups/<account>/<year>/<year>-<month>/`. Copy/open them without our application or a PixelUnion account. To rebuild a photo service, upload originals into a new account. Do not assume JSON sidecars recreate albums or Immich state.

Keep sidecars and `<account>/.ilb` when moving an archive: these include source identity, SHA-256 hashes, metadata generations and preserved orphan files. Protect `/config` separately: it contains API keys, schedule, dashboard password and history. **Secrets are private plaintext files in this MVP**, not encrypted by the app. Archive encryption is not implemented.

Detected corruption or missing previously archived media fails the job; it is not silently overwritten. Restore a good copy from another backup, or inspect/quarantine damage manually before retrying. This archive does not protect against loss of its own disk.

Progress reports listing, transfer and verification stages with counts and timestamps. During transfer, local original/partial bytes are observed approximately every 30 seconds; existing files are included. They are not a percentage or integrity result. The overview refreshes automatically while a job is active. Pause suspends local work, and Stop retains files while marking the run incomplete. Both also control scheduled/CLI jobs using the same config folder.

Engine output is suppressed rather than storing arbitrary server responses/credentials; history contains account-level diagnostics and exit codes. Structured per-asset diagnostics are future work. Do not run an independent archiver concurrently against managed folders.

## Validation and updates

See [validation results](docs/VALIDATION.md), [web setup](docs/GUI.md), and [release instructions](docs/RELEASING.md).

```bash
python3 -m unittest discover -v
```

Actual-engine cases need `ILB_TEST_ENGINE` pointing to the patched executable. For the complete suite in Docker:

```bash
docker run --rm --user 1000:1000 --mount type=bind,src="$PWD",dst=/app,readonly \
  -e ILB_TEST_ENGINE=/usr/local/bin/immich-archiver \
  -e ILB_TEST_SOURCE=yes \
  --entrypoint python immich-local-backup:0.1.0-dev -m unittest discover -v
```

Development used `--security-opt label=disable` for this disposable test on SELinux, with only read-only source mounted. This is not needed in the deployed Compose service with correctly labeled dedicated mounts.

Base images and the upstream revision are pinned. Do not fetch new engines automatically at runtime. Before upgrading, preserve configuration and archive manifests. No schema migration/rollback framework exists yet. Only Linux amd64 has been exercised; native arm64 remains pending. User-operated Unraid pilot checks include verified large-library backups, opening archived photos and videos through SMB, automatic notification forwarding after the host cron repair, and an automatic backup start. A [fresh Linux VM installation and reboot](docs/FRESH-INSTALL-VM.md) passed using the published image. Unraid host reboot persistence and longer reliability trials remain pending. [Unraid setup](docs/UNRAID.md).

Every run fully reads retained media for integrity; large libraries incur substantial disk I/O. Source changes during a run prevent a verified-success commit. This is not a point-in-time database snapshot. Partner timeline entries are excluded from each account’s backup; configure the owning account separately to back up those originals. Partner-only pages and owned Live Photo components are covered by synthetic integration tests. Real Live Photos, long-duration video, locked content, actual SMTP delivery and a seven-day reliability trial still need validation.

## Upstream and publication

Engine: [PixelUnion immich-archiver](https://github.com/pixelunioneu/immich-archiver), revision `05d0522d0bf35a2440d624a9735df8edfb4e8a5f`. Local changes, including archive permission inheritance: `engine/hardening.patch`. Corresponding source, patch, regression tests and AGPL license accompany the image at `/usr/share/immich-archiver-source`.

The original application code, documentation and packaging are licensed under **GNU AGPL version 3 only (AGPL-3.0-only)**; see [LICENSE](LICENSE) and [third-party notices](NOTICE.md). The dashboard offers the exact bundled source and license. The source archive includes build inputs and the pinned modified archiver, never runtime keys or backed-up media.

GitHub is the selected source host: `cozened/immich-local-backup`; images use `ghcr.io/cozened/immich-local-backup`. The source repository and beta container image are public. The workflow tests pushes/PRs and publishes images only for explicit beta releases after tests pass. See [release instructions](docs/RELEASING.md). Native registry installation/upgrade on Unraid and Community Apps review remain release checks. Private research artifacts and runtime data are excluded from this repository and prepared source.
