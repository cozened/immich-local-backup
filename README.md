# Immich Local Backup

A Docker-first application for verified original photos and videos from remote Immich accounts. Unraid is an optional template using the same image.

**Private MVP, not a public stable release.** Originals come first. Albums, database export, full account reconstruction and automatic archive pruning are outside this version.

## Implemented

- Independent account keys/folders, daily scheduling, manual runs and persistent history.
- Password-protected dashboard with first-use setup, account/key management, schedule settings, Start/Pause/Resume/Stop and readable progress/history. Local initialization remains available.
- Pinned PixelUnion immich-archiver with an explicit local hardening patch.
- Download checksums, full archive SHA-1/SHA-256 verification and retained-file integrity checks.
- Remote-deleted files remain local. Metadata generations remain in manifests without automatic pruning.
- Missing destination detection, free-space reserve, identity checks, locking and timeout/cancellation.
- Interrupted-write orphan preservation and recovery of missing sidecars from verified history.
- SMTP failure alerts or an optional Unraid host bridge using existing email/agent settings. Disabled until configured.
- Secret-free progress stages/counters in terminal, status command and dashboard; local account-addition command remains available.
- Non-root application, read-only container root and no Docker socket. Native first-use setup has a limited root bootstrap for empty mount folders, then drops privileges.

## Install

For native Docker-tab setup and registry publication, see [Unraid installation/release instructions](docs/RELEASING.md).

For the self-contained Unraid image/installer bundle, see [direct Unraid pilot](docs/UNRAID-TEST.md).

Requires Docker with Compose. Create dedicated empty folders, owned by the runtime UID/GID (default 1000:1000). Do not select an existing Immich upload directory.

```bash
mkdir -p config backups
chmod 700 config backups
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

A fresh installation defaults to username `backup` and shared password `immich-backup`. Changing it is optional. Set `ILB_ADMIN_PASSWORD` (at least 12 characters) and `ILB_ADMIN_USERNAME` for your own login. Nonempty values also update an existing dashboard login on startup; blank values retain the saved login. Set them in a private Compose `.env` or the Unraid Admin username/password fields. The r5 `ILB_SETUP_PASSWORD` variable remains supported for first use only. Web setup keeps daily scheduling disabled until a supervised first run.

Initialization prompts privately for the URL, account labels (defaults: tomas, gigja, jonthor, odinn) and keys. It creates a destination marker, not a backup. Integration tests verified `user.read`, `asset.read` and `asset.download` on ordinary upstream Immich v3.4.2 users; hosted forks may differ. Administrator/database permissions are unnecessary.

The dashboard is at http://127.0.0.1:8080. See [GUI operation](docs/GUI.md) for login configuration, account management, schedule settings and job controls. The fresh-install default login is `backup` / `immich-backup`; existing logins are preserved. Unchanged older logins use `config/dashboard-token`; custom credentials are saved together in private `config/dashboard-auth.json`. Basic authentication requires an SSH tunnel or TLS reverse proxy beyond a trusted local connection. Do not expose this prototype directly to the Internet.

## Schedule and notifications

Edit `config/settings.json`. Default: daily at 03:00 in `Atlantic/Reykjavik`. Settings reload every 30 seconds. Accounts run sequentially. The scheduler catches up once after today's scheduled time; manual runs count for that day. It does not keep retrying a failed whole job on the same day: fix the cause and run manually.

On Unraid, the [pilot helper](docs/UNRAID-TEST.md) can reuse existing host notifications without sharing SMTP credentials with the container. Use `enable-notifications` and confirm receipt with `test-notification`. Failures are alerts; successful runs are notices (optional). This backend takes precedence over app SMTP.

For other Docker hosts, merge this into the `email` configuration:

```json
{
  "enabled": true,
  "host": "smtp.example.com",
  "port": 587,
  "security": "starttls",
  "from": "backup@example.com",
  "to": "you@example.com",
  "username": "backup@example.com",
  "password_file": "keys/smtp-password"
}
```

Write the SMTP password locally to the named file, mode 600, owned by the container UID. Implicit TLS uses `security: "tls"`, port 465. Certificates are verified. Test delivery:

```bash
docker compose run --rm backup test-email
```

With app SMTP, failures/interruptions trigger an alert with three delivery attempts. Notification failure remains visible separately. There is no weekly digest yet. A stopped host cannot email: use an independent monitor for host-down alerts. `/healthz` checks service liveness, not backup freshness.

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

Base images and the upstream revision are pinned. Do not fetch new engines automatically at runtime. Before upgrading, preserve configuration and archive manifests. No schema migration/rollback framework exists yet. Only Linux amd64 has been exercised; native arm64 remains pending. The user reported one successful large-library Unraid backup; r2 notification delivery/reboot behavior needs a supervised test. [Unraid setup](docs/UNRAID.md).

Every run fully reads retained media for integrity; large libraries incur substantial disk I/O. Source changes during a run prevent a verified-success commit. This is not a point-in-time database snapshot. Real Live Photos, long-duration video, locked/partner content, actual SMTP delivery and a seven-day reliability trial still need validation.

## Upstream and publication

Engine: [PixelUnion immich-archiver](https://github.com/pixelunioneu/immich-archiver), revision `05d0522d0bf35a2440d624a9735df8edfb4e8a5f`. Local changes: `engine/hardening.patch`. Corresponding source, patch, regression tests and AGPL license accompany the image at `/usr/share/immich-archiver-source`.

The original application code, documentation and packaging are licensed under **GNU AGPL version 3 only (AGPL-3.0-only)**; see [LICENSE](LICENSE) and [third-party notices](NOTICE.md). The dashboard offers the exact bundled source and license. The source archive includes build inputs and the pinned modified archiver, never runtime keys or backed-up media.

GitHub is the selected source host: `cozened/immich-local-backup`; images use `ghcr.io/cozened/immich-local-backup`. The pilot can remain private. The workflow tests pushes/PRs and publishes images only for explicit beta releases after tests pass. See [release instructions](docs/RELEASING.md). Before public distribution, finish release gates and privately coordinate security findings upstream. Research artifacts are excluded from prepared source. No external support or security messages have been sent.
