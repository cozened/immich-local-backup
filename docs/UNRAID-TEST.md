# Direct Unraid pilot

This bundle contains the locally tested **x86_64** image, a guided installer/helper and an Unraid template. No image registry, Compose plugin or User Scripts plugin is required. It is a locally built beta bundle, not a stable release.

## Copy and extract

Copy the `.tar.gz` bundle to a convenient Unraid share using SMB or SCP. For example, place it in `/mnt/user/downloads/`. Avoid `/boot` for the large image.

Open the Unraid terminal as root and run (adjust the path to where you copied it):

```bash
cd /mnt/user/downloads
tar -xzf immich-local-backup-unraid-test-20261208-r17.tar.gz
cd immich-local-backup-unraid-test-20261208-r17
bash unraid-test.sh setup
```

The installer verifies the bundle, asks for **configuration folder, backup folder and web port**, loads the bundled image, and prompts locally for account labels and keys. You can configure any number of accounts. Enter your own server URL (example: `https://x.pixelunion.eu`) and labels (example: `John Doe`); no personal server or account is preselected. Labels support spaces and uppercase letters. For a first trial, enter only one account, using a separate test destination. This still downloads that account's whole library; use a dedicated test account for a genuinely small transfer.

For a fresh installation through the Docker tab and browser instead, use `bash unraid-test.sh install-template` in place of `setup`, then follow `NATIVE-UNRAID.md`. If another installation is running, give the new test container a different name, dedicated empty folders and a different port (for example 8098). Never run two containers against the same config/archive pair. Existing installations should follow the r5 upgrade instructions below.

Each API key needs `user.read`, `asset.read`, and `asset.download`. No administrator/database privileges needed. Never paste keys into chat. Secrets are held in private local files; the application does not encrypt them at rest.

Choose dedicated empty folders, not an existing Immich upload folder. Defaults:

- Configuration: `/mnt/user/appdata/immich-local-backup`
- Originals: `/mnt/user/backups/immich-local-backup`
- Status page port: `8097`

The empty selected folders are assigned UID 99/GID 100. The installer never recursively changes ownership of existing data. Existing managed folders are validated, not reset. It creates a user template and a **stopped** container: setup itself sends no requests to Immich and starts no backup.

## First backup

```bash
bash unraid-test.sh run
```

This contacts your configured accounts and downloads originals. The terminal stays occupied until the job finishes. It may take hours for a full library. Success includes `status: verified`; failures produce a nonzero exit code and account-level diagnostics. Keep the terminal connected for the first test (or use a persistent terminal session).

Then check:

```bash
bash unraid-test.sh status
```

Open a few originals directly from the chosen backup share, including a video. Rerun the backup to test incremental behavior. No remote files are edited or deleted. Locally archived media stays after remote deletion.

## Start the status page and daily schedule

After a successful manual run:

```bash
bash unraid-test.sh start
bash unraid-test.sh password
```

Open `http://YOUR-UNRAID-IP:8097/` (or your selected port). Fresh username: `admin`; the helper shows the saved login, including any retained older username. Use a trusted LAN, SSH tunnel or TLS proxy; do not forward the port from the Internet.

The Docker tab should show the container; the matching template is installed under user templates. Default schedule: 03:00 Atlantic/Reykjavik. Change it under Settings in the dashboard. From r15, a backup started earlier than the chosen daily time does not skip that later occurrence. A run started at or after it counts, so failed/stopped jobs are not automatically repeated for that occurrence. Starting/enabling the service after an unhandled time catches up once. New browser-based setups leave scheduling disabled until you enable it.

Notifications are **disabled initially**. For the optional Unraid bridge, follow the r2 section below. Alternatively configure separate SMTP using the included `APP-README.md` instructions and then run:

```bash
bash unraid-test.sh test-email
```

Until the test succeeds, rely on terminal results/status rather than assuming email is working. A stopped host cannot send alerts.

## Stop or replace

```bash
bash unraid-test.sh stop
```

This stops the container without deleting config or media. This test bundle has no registry auto-updates. To replace an existing prototype, stop/remove only its container deliberately, preserve the two data folders, and review the new version's instructions. The helper will not replace existing containers/templates automatically.

Read `VALIDATION.md` for exact tested coverage. Native Unraid execution, your actual keys/storage, real email delivery and long-term reliability are the tests this pilot is intended to establish.

## Update the existing 20261206 pilot to r2

The r2 bundle adds progress, a host notification bridge and local account addition. Keep the original bundle and do not rerun `setup` over your existing installation.

For example, copy the **r2 archive** alongside the first bundle, then:

```bash
cd /mnt/user/downloads
tar -xzf immich-local-backup-unraid-test-20261206-r2.tar.gz
cp immich-local-backup-unraid-test-20261206/.unraid-test.paths immich-local-backup-unraid-test-20261206-r2/
cd immich-local-backup-unraid-test-20261206-r2
bash unraid-test.sh upgrade
```

Upgrade verifies checksums, refuses an active backup using the shared run lock, loads the new local image and replaces only the managed container/template. It leaves the replacement **stopped**. Existing settings, keys, history and originals are retained. The generic helper also supports custom folders: copy `.unraid-test.paths` from your actual old extracted bundle before upgrading.

### Reuse Unraid email and notification agents

In Unraid **Settings → Notification Settings**, test the existing mail configuration and enable the delivery methods you want for **Alerts**, **Warnings**, and optionally **Notices**. A successful command invocation does not prove that mail arrived.

```bash
bash unraid-test.sh enable-notifications
bash unraid-test.sh test-notification
```

The first command installs a small shell helper and folder settings in `/boot/config/plugins/immich-local-backup/`. From r14, its cron entry is `/boot/config/plugins/dynamix/immich-local-backup.cron`, because this Docker helper is not a registered Unraid plugin. It calls Unraid's `update_cron` and confirms the exact entry appears in `/etc/cron.d/root` before reporting success. No image or API/SMTP credentials are copied to flash. The cron entry checks every five minutes; native Unraid reboot persistence still needs a supervised check. No User Scripts plugin is required. The backup's Docker scheduler remains responsible for daily backups.

The container writes a data-only outbox in `/config/unraid-outbox`; the host bridge hands validated messages to Unraid's own `notify` script. Failures/interruptions are **Alerts**, successful verified runs are **Notices**, and `test-notification` is a **Warning**. In current registry versions, choose **Issues only** under Settings to stop successful-run emails. Weekly/monthly summaries and no-new-media warnings require the [updated helper](UNRAID.md#notification-helper-upgrade-for-beta4). Older pilots use `unraid.notify_success: false` in `settings.json`. When enabled, this replaces the app's separate SMTP delivery. The test does not create a backup; confirm the warning actually arrives through your chosen channels.

The bridge acknowledges after the notifier returns successfully, not after email receipt. Unraid's notifier does not provide an end-to-end receipt. A host crash between dispatch and acknowledgement can duplicate a notification; an unsuccessful invocation keeps the event queued. The bridge needs Docker running and cannot alert about a powered-off host. This version does not independently detect a stopped backup container or a missed daily run.

Once the test arrives:

```bash
bash unraid-test.sh start
```

### See progress

`run` prints JSON events with the account, stage and timestamp. `status` and the protected dashboard show the last event. While downloading, local original counts/bytes and `.part` bytes update approximately every 30 seconds. Listing reports page/asset counts; checksum verification reports file/byte checks approximately every ten seconds as files finish. Existing originals count toward local totals. These are observations, not a download percentage or verified completion. A very large file can take time between checksum updates. Engine output stays suppressed; API keys and filenames are not included in progress events.

### Add family accounts

```bash
bash unraid-test.sh add-account
```

Run for another account when its key is available, entering the key privately, or use Accounts in the dashboard. Any number of unique labels is supported. The command refuses while a backup is active and preserves existing configuration; it makes no remote request. New accounts are included in the next scheduled run, or use `run` for an immediate supervised backup.

### Disable the host bridge

For beta.6 and later, configure and test direct Resend/SMTP delivery in the dashboard, activate it, then use the [guarded cleanup script](EMAIL.md#remove-an-existing-unraid-host-helper). The manual instructions below describe older pilots.

Remove only `/boot/config/plugins/dynamix/immich-local-backup.cron` (and the legacy `/boot/config/plugins/immich-local-backup/notifications.cron`, if present), then run `/usr/local/sbin/update_cron`. Set `unraid.enabled` to `false` in the private `settings.json`. If you want the app's own SMTP instead, configure and test it separately. Never remove your configuration or archive folders to disable notifications.

## Update r2 to r3: web account and job management

Copy the r3 archive alongside your existing extracted r2 bundle. Wait for an active backup to finish, or stop it from its existing terminal/container deliberately; the upgrade refuses an active run.

```bash
cd /mnt/user/downloads
tar -xzf immich-local-backup-unraid-test-20261206-r3.tar.gz
cp immich-local-backup-unraid-test-20261206-r2/.unraid-test.paths immich-local-backup-unraid-test-20261206-r3/
cd immich-local-backup-unraid-test-20261206-r3
bash unraid-test.sh upgrade
bash unraid-test.sh start
```

The container is replaced, not the data folders. Existing accounts, keys, dashboard password, histories, schedule and originals remain. If the r2 notification bridge was installed, upgrade replaces its small host helper and preserves its cron file so stopped-run warnings and the new image tag work. Do not rerun `setup` on an existing installation.

Open the same port 8097 and login. **Overview** offers Start/Pause/Resume/Stop and automatic progress refresh. **Accounts** lets you add accounts, replace keys, test identity/listing and enable/disable future backups. **Settings** controls schedule and tests notifications. Existing keys are never displayed. See included `GUI.md` for exact behavior and limitations.

For a new installation, the bundle's `setup` command still initializes the first account locally. Additional accounts and ongoing operation use the web interface. No public registry or Community Apps listing exists yet; this bundle is a private, locally built pilot, not a public stable release.


## Update r3 to r4: license and matching source

The application is licensed under GNU AGPL version 3 only (AGPL-3.0-only). The r4 bundle includes LICENSE and source.tar.gz, and its dashboard footer offers matching source and license downloads. Runtime API keys, dashboard passwords, configuration and media are never included in that archive.

```bash
cd /mnt/user/downloads
tar -xzf immich-local-backup-unraid-test-20261206-r4.tar.gz
cp immich-local-backup-unraid-test-20261206-r3/.unraid-test.paths immich-local-backup-unraid-test-20261206-r4/
cd immich-local-backup-unraid-test-20261206-r4
bash unraid-test.sh upgrade
bash unraid-test.sh start
```

The same preservation and active-backup lock checks apply. If still on r2, copy its .unraid-test.paths instead; no intermediate upgrade is required. Nothing is published to Codeberg or a registry by this process. The package remains a supervised pilot.


## r5: Docker-tab installation and update-channel preparation

The bundle includes `unraid-native.xml` and `NATIVE-UNRAID.md`. Run `bash unraid-test.sh install-template` to load the local image and register the native user template without touching a running container. New installations can complete account setup through the webpage. Use the same exact config/archive folders for an existing installation.

To migrate an existing pilot, extract r5, copy `.unraid-test.paths` from your currently working bundle into r5, then run `bash unraid-test.sh upgrade` and `bash unraid-test.sh start`. Existing keys, passwords, files and schedules are retained. Upgrading also updates an installed notification bridge. `install-template` can then register the GUI-first template for future native Docker edits.

For example, if r2 is your current working installation:

```bash
cd /mnt/user/downloads
tar -xzf immich-local-backup-unraid-test-20261206-r5.tar.gz
cp immich-local-backup-unraid-test-20261206-r2/.unraid-test.paths immich-local-backup-unraid-test-20261206-r5/
cd immich-local-backup-unraid-test-20261206-r5
bash unraid-test.sh upgrade
bash unraid-test.sh start
```

Use the actual working bundle name in the `cp` command if you already upgraded beyond r2. No intermediate upgrade is required. For the native template, run `bash unraid-test.sh install-template` afterwards and keep the same paths and port. It registers the template but does not replace the running container.

No account namespace or registry credential is embedded in this bundle. Community Applications still requires a published image, public GitHub template mirror and portal review. The release tooling prepares those files with real account names and gates image pushes on tests; no repository/image or listing is published merely by installing this bundle.

## r6: admin login in Unraid settings

Copy the r6 archive alongside your working bundle. Copy `.unraid-test.paths` from that working bundle to r6, then upgrade. Example if you installed r5:

```bash
cd /mnt/user/downloads
tar -xzf immich-local-backup-unraid-test-20261207-r6.tar.gz
cp immich-local-backup-unraid-test-20261206-r5/.unraid-test.paths immich-local-backup-unraid-test-20261207-r6/
cd immich-local-backup-unraid-test-20261207-r6
bash unraid-test.sh upgrade
bash unraid-test.sh start
```

If still on r2/r3/r4, use that working folder in the `cp` command; no intermediate upgrade is needed. Existing login, accounts, API keys, media and schedules are preserved.

In **Unraid → Docker → Immich Local Backup → Edit**, set **Admin username** and **Admin password**, then Apply. The password must be at least 4 characters. Either nonempty field updates the saved value on startup; a blank field preserves its saved value. New blank usernames default to `admin`. Finish or stop a backup before applying container changes. If an older Edit page lacks the new fields, add variables named `ILB_ADMIN_USERNAME` and `ILB_ADMIN_PASSWORD` (password masked) to the r6 container. See `GUI.md` for login persistence and legacy compatibility.


## r7: shared default login and terminal path entry

In r7, fresh installations used `backup` / `immich-backup` when no login was supplied; r8 changes the fresh username to `admin`. Changing that shared default is optional. Existing r3/r6 passwords are preserved. The first-start log identifies a newly created default login, and `bash unraid-test.sh password` (or `docker exec immich-local-backup python -m ilb.entrypoint password`) displays the saved login locally. Keep the service on a trusted network or protect it with an authenticated HTTPS proxy when using the shared default.

Terminal folder/port prompts now show defaults in brackets with an empty input line. Press Enter to accept a default, or paste the complete desired value. This prevents a pasted absolute path being appended to a prefilled Readline value. A real-terminal regression test covers this case.

Existing combined paths are not rewritten or moved by an upgrade. The running container's archive source can be checked read-only with:

```bash
docker inspect immich-local-backup --format '{{range .Mounts}}{{if eq .Destination "/backups"}}{{.Source}}{{end}}{{end}}'
```

If it contains two joined paths, finish the running backup before planning a move. Preserve originals, dotfiles, marker, ownership and manifests together; update the Docker mount and the helper's BACKUP_DIR setting as a matched change. The optional installed notification bridge has its own .unraid-test.paths copy which must also be updated. Do not just replace the mapping with an empty folder. Cross-share copies may require additional space; verify the copied archive before retiring its old location.

To upgrade r6 without relocating storage, extract r7, copy the working r6 .unraid-test.paths into it, then run upgrade and start. Wait for any active backup to finish. Do not rerun setup, and do not expect this upgrade to change a saved password or relocate existing files.


## r8: consistent admin login and four-character passwords — 2026-12-08

Custom dashboard passwords now accept 4–4096 characters. Leading/trailing whitespace, newlines and NUL characters remain invalid. All fresh installations use username `admin` and shared password `immich-backup`, whether initialized through Docker, Compose, the Unraid browser setup or the command-line helper. New credentials are stored together in `dashboard-auth.json`. Existing logins (including legacy `backup`) are preserved; set Admin username to `admin` explicitly to rename one.

For an existing r6/r7 installation, wait for any backup to finish, extract r8, and copy the working installation's `.unraid-test.paths` into the new bundle. Run `bash unraid-test.sh upgrade`, then `bash unraid-test.sh start`. Do not run setup again. After upgrading, set the desired password under **Unraid → Docker → Immich Local Backup → Edit → Admin password**, then Apply. The four-character minimum requires the r8 image; older images still require 12 characters.


## r9: password-manager-friendly sign-in — 2026-12-08

The dashboard now has a normal Sign in page and a Sign out button. It uses the existing saved username/password; fresh defaults remain `admin` / `immich-backup`, with a four-character custom password minimum. Login, setup and management forms all use browser-session CSRF protection. HTTP Basic popups are removed.

Wait until the running backup completes before upgrading. Copy the current working `.unraid-test.paths` into the extracted r9 bundle, run `bash unraid-test.sh upgrade`, then `bash unraid-test.sh start`. No initial setup or API-key re-entry is needed. Open the WebUI and sign in. The upgrade retains account configuration, archive paths, credentials and backup history.

For direct HTTP on your LAN, leave **HTTPS cookies** false. Enable it only when opening the app through an HTTPS reverse proxy. Sessions expire after 30 minutes idle, 12 hours total, or a service restart. Signing out or closing the browser does not stop a running backup.


## r10: About and backup explanation — 2026-12-08

A new authenticated About page explains how backups work, credits PixelUnion's immich-archiver with the pinned revision and local changes, and describes original-file recovery, file retention, backup scope, notifications and licensing. It is available during initial setup and normal operation. The r9 sign-in page and existing credentials remain unchanged.

After the active backup finishes, upgrade directly from the current working bundle to r10: copy its `.unraid-test.paths` into the extracted r10 folder, run `bash unraid-test.sh upgrade`, then `bash unraid-test.sh start`. No intermediate r8/r9 upgrade or fresh setup is needed.


## r11: familiar storage units — 2026-12-08

Dashboard totals, account cards, progress and history now use decimal kB/MB/GB/TB. One GB is 1,000,000,000 bytes. For example, 273,705,220,852 bytes displays as 273.7 GB rather than 254.9 GiB. This changes presentation only; originals and stored byte counts are unchanged. Upgrade after the active backup completes, using the existing working paths as above.


## r12: archive permission inheritance — 2026-12-08

New archive directories and media follow the destination folder's access permissions, including default ACLs, while config, API keys and dashboard credentials stay private. The host helper inherits access for newly created archive paths. Native container startup preserves the chosen archive mount's permissions; pre-create it through Unraid when you need specific share access.

Existing archive files and their owners are not silently rewritten during upgrade. Repair the existing archive separately while stopped if its older owner-only permissions prevent SMB browsing. Do not apply archive repairs to the configuration folder. On Unraid the application normally owns files as UID 99/GID 100 (nobody/users); share users get access through the archive folder permissions and Unraid's SMB share settings.

## r13: generic examples and labels with spaces — 2026-12-08

Account examples now use `John Doe`, and the server example is `https://x.pixelunion.eu`. Fresh setup requires your own server URL; the example is a placeholder, not a preselected connection. Adding another account still offers the server already saved in your own configuration.

Labels support uppercase ASCII letters and spaces, so `John Doe` creates an archive folder named `John Doe`. Labels are 1–40 characters, start with a letter, and otherwise allow ASCII letters, digits, spaces, underscores and hyphens, without a trailing space. Case-only duplicates are refused for SMB compatibility. Existing labels, folder names, configured servers, API keys and history are retained.

Upgrade directly from the current working bundle: copy its `.unraid-test.paths` into the extracted r13 folder, run `bash unraid-test.sh upgrade`, then `bash unraid-test.sh start`. Do not rerun setup. Finish or stop any active backup before upgrading.


## r14: register the notification bridge correctly — 2026-12-08

Erebus's actual `update_cron` scans `dynamix` and folders belonging to installed `.plg` plugins. Earlier bundles stored the notification cron file in an unregistered folder, so it was ignored. r14 stores just our named cron entry in `dynamix`, retains the helper/settings in their own folder, removes our legacy cron file, rebuilds the generated schedule, and verifies registration before reporting success. Other plugins' cron files are not changed.

An upgrade migrates an existing bridge automatically, including one already repaired manually. You can also run `bash unraid-test.sh enable-notifications` from r14 to install or refresh it. Check with:

```bash
grep -F immich-local-backup /etc/cron.d/root
```

`crontab -l` alone is not a sufficient check on this Unraid installation. Registration does not prove the cron daemon executed the helper or that a notification arrived. Let the next five-minute tick forward an existing queued event, then check its dashboard status and actual delivery. In r14 the backup schedule still uses a once-per-calendar-day guard. r15 replaces that behavior as described below.


## r15: honour a later scheduled time today — 2026-12-08

An earlier backup no longer suppresses a later configured daily time. For example, after a 14:44 run, saving 19:57 starts another backup at that time, within the scheduler's 30-second poll interval. A run started at or after the configured time counts for that occurrence, regardless of success/failure/stop, preventing repeated retries. Moving the time later again allows another run; moving it earlier than the latest start does not. Existing history and settings need no migration.

The overview refreshes while idle when daily scheduling is enabled, so the running state appears automatically. For a controlled same-day test, disable daily backups before upgrading if the saved time has already passed. Upgrade with the current working `.unraid-test.paths`, then start the service, enable daily backups, choose a time one or two minutes ahead in the selected time zone, and Save settings. Keep the service running and allow up to 30 seconds after that minute.

Enabling a past time or starting the service after an unhandled occurrence can run a catch-up backup immediately. A run already active at the chosen time is not overlapped; scheduling rechecks after its lock is released. For daylight-saving transitions, a repeated time uses its first occurrence; a nonexistent time shifts forward by the clock change.


## r16: daily and weekly schedules — 2026-12-08

Settings now offers Daily or Weekly, one or more weekly days, a start time and a time zone. Existing configurations stay daily. Weekly requires at least one day, and the selected days are ignored in Daily mode. Overview and Settings show the next automatic run or a due/waiting/disabled message. The scheduler still checks every 30 seconds.

For example, Weekly with Monday and Thursday at 03:00 backs up on those two local-calendar days. A missed time catches up later on the same selected day. If the app is off for the whole selected day, it waits for the next selected day rather than replaying old days. A run started at or after the selected time counts for that occurrence, including failed/stopped runs; earlier runs do not skip a later time. DST behavior is unchanged.

Finish the active backup before upgrading. Extract r16 and copy your current working `.unraid-test.paths` into it, then run upgrade and start; no fresh setup is needed. For a controlled schedule test, disable automatic backups before upgrading if today's saved time has already passed, then enable them afterward with Daily or Weekly including today and a start time two minutes ahead.


## r17: show weekday choices only for Weekly — 2026-12-08

The weekly-day fieldset is hidden while Daily is selected and appears immediately when switching to Weekly. Checked days are retained while hidden, so switching back, or saving Daily and returning to Weekly later, preserves the choices. This is a CSS-only presentation change; no script permissions, scheduling semantics or stored settings are changed. Upgrade after the current backup finishes, retaining the working `.unraid-test.paths` as above.
