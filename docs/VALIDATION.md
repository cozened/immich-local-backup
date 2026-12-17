# MVP validation — 2026-12-06

Private development prototype. Evidence below is limited to what was executed; it is not a production or public-release certification.

## Passed

- Docker amd64 image built locally: `immich-local-backup:0.1.0-dev`. Base manifests and upstream engine commit pinned in Dockerfile.
- Pinned upstream Go suite and three additional engine regression tests passed during the image build. Local patch checks unsafe names/templates/symlinks, disables redirects, compares download SHA-1 before finalization, and checks file synchronization/close errors. Original unmodified upstream tests had also passed with the race detector during the initial investigation; the patched Docker build uses ordinary `go test ./...`, not the race detector.
- **40 Python tests passed**, including actual archiver subprocesses against the synthetic HTTP service. Tests cover checksums, corrupt/missing originals, source identity changes, incremental downloads, filename collisions, remote deletion retention, missing destination/low space, overlapping-run locks, process timeout, interruption status, stale-running recovery, orphan preservation, sidecar reconstruction, pagination/redirect rejection, four-account continuation after failure, SMTP adapter success/failure, dashboard authentication, and daily schedule/DST behavior. Seven r2 tests add transfer-time progress counters, exclusion of metadata/quarantine from counts, secret-free notification outbox/acknowledgement and queue-write failures, success/failure notification kinds, and account-addition locking/preservation/rollback. Eleven r3 HTTP/process tests cover authenticated forms, CSRF/origin/body bounds, absence of key values from pages/errors, account addition/toggling/rotation identity checks, busy-job mutation rejection, schedule validation/disablement, connection test scope, actual-engine GUI success, run-scoped pause/resume/stop, retained partial bytes, checksum-phase control, timeout exclusion of paused time, and clean SIGTERM shutdown of a paused GUI job.
- Actual upstream **Immich v3.4.2** started with disposable Postgres/Valkey volumes, loopback-only port 18283 and memory limits. Four non-admin synthetic accounts each received an original generated PNG; one also received a generated one-second H.264 MP4.
- Each account backed up through the patched engine using only `user.read`, `asset.read`, and `asset.download`. Second runs verified existing originals. All five archive originals matched expected SHA-256.
- Original bytes were uploaded from the archive into a newly created recovery account. Downloading those recovered originals yielded the same five SHA-256 hashes. This validates original-media recovery, not album or metadata reconstruction. Temporary source service remained online, but the recovery uploads read local archive bytes rather than source originals.
- Runtime smoke: non-root image, read-only root filesystem, dropped capabilities, no new privileges, isolated network, only synthetic config/archive mounts. Health and authenticated dashboard both returned 200. The smoke service was stopped afterwards.
- Docker Compose configuration validated; Python syntax and Unraid template XML parsed.
- Prepared Unraid installer/bridge passed ten isolated tests with a fake Docker CLI and no Docker socket: checksum failure, nested-path rejection, preservation of unrelated existing data, and setup with spaces/XML-special characters in paths. Setup generates the exact user template and creates a stopped container. The r2/r3 cases cover fixed notification messages/severities, acknowledgement only after successful invocation, rejection of hostile output, five-minute cron/helper installation, preservation during upgrade, and refusal to upgrade an active backup. The r3 checks also verify stopped-run warnings and replacement of an existing bridge helper while preserving its cron file. This validates helper flow with fake host commands, not actual Unraid notification delivery.

## How to reproduce

Application suite with the built image:

```bash
docker run --rm --user 1000:1000 --mount type=bind,src="$PWD",dst=/app,readonly \
  -e ILB_TEST_ENGINE=/usr/local/bin/immich-archiver \
  -e ILB_TEST_SOURCE=yes \
  --entrypoint python immich-local-backup:0.1.0-dev -m unittest discover -v
```

For the disposable real server:

```bash
docker compose -p ilb-integration -f tests/immich.compose.yaml up -d
docker run --rm --network ilb-integration_default \
  --mount type=bind,src="$PWD",dst=/app,readonly \
  -e ILB_INTEGRATION_DISPOSABLE=yes --entrypoint python \
  immich-local-backup:0.1.0-dev -m tests.live_smoke
docker compose -p ilb-integration -f tests/immich.compose.yaml down -v
```

The test requires a fresh empty disposable server, creates synthetic users and writes test media, and refuses to run without the explicit environment flag. Server hostname is hard-coded to the disposable Compose service. Never adapt it to production. For video coverage, generate a small H.264 MP4 with ffmpeg, mount it read-only into the test runner, and set `ILB_TEST_VIDEO` to its container path. Without that variable the test covers four PNG originals.

On SELinux, the disposable read-only source test mounts used `--security-opt label=disable`. Production Compose instead labels dedicated mounts with `Z`. Do not relabel source or family libraries unnecessarily.

## Not yet validated / limitations

- User-reported pilot on Erebus/Unraid: run `20261206T151628Z-78257d0b` returned verified for the first pilot account: 32,842 files, 271,936,974,583 bytes, 32,746 current assets. The user confirmed files are present. This is a supplied runtime result, not an independently inspected archive or a restore test. No family keys/media were provided to development tests.
- App SMTP remains mock-tested only. The user reported that the r2 Unraid notification test worked and supplied a screenshot of its warning. This confirms the browser notification path from that report; actual email receipt was not confirmed. Confirm the desired channels with test-notification before depending on alerts.
- Native arm64, Unraid r3 GUI/controls, email delivery and bridge reboot persistence, SMB/NFS mounts, extended load and seven daily cycles remain pending. The original Unraid backup has one user-reported success and r2 has a user-reported browser notification; neither validates r3 control behavior on Erebus.
- Real HEIC/RAW/Live Photo fixtures, large/long videos, locked/partner content and multi-thousand-asset real-server libraries still need tests. Live Photo missing-component detection is unit-tested, not proven as a complete real Live Photo round trip.
- No actual disk-full/inode-exhaustion or host power-loss fault injection; low-space prevention and interrupted-process/state handling have narrower test coverage.
- All retained originals are re-read for integrity; library-scale performance has no controlled benchmark. Metadata manifests/history have no automatic pruning. Secrets are private plaintext files; there is no encrypted-secret database. r5 adds authenticated first-use web setup.
- The key scopes/read-only model avoid job-control/database access. Hosted-fork compatibility and archive completeness are limited by what the account's API exposes.
- No public release, CI runner, remote repository, registry publication, upstream issue or support message was created. AGPL-3.0-only was approved and applied on 2026-12-06. Private upstream coordination and public-release distribution checks remain release tasks.

## Release gates

G1 has a demonstrated real-source happy path and fault-test subset; full engine qualification has remaining cases above. G2 still needs the user's storage, credentials, real notification test and a supervised first family run. G3/public beta is not passed. G4/full library recovery is intentionally deferred under the reduced MVP scope.

## r2 notification design limits

Automated Unraid dispatch tests use a fake notifier and fake update_cron inside an isolated root container, with no Docker socket. No email was sent by development tests. An acknowledgement means the host notifier returned successfully; its API does not confirm email or agent receipt. Actual Unraid settings and the supervised test-notification are required before relying on alerts. The helper does not detect a stopped app or missed daily backups independently.

## r3 browser/runtime check

The dashboard was opened in an actual browser against a local disposable container with two synthetic accounts and the patched engine, not family keys/media. Account Test connection succeeded via a real form submission; a GUI-started two-account backup progressed from Running to Verified with automatic refresh. Preview screenshots are saved in dist outside the installer archive. Actual browser form submission caught and corrected the initial no-referrer/Origin-null incompatibility; final forms retain CSRF/origin checks with a same-origin referrer policy. The final image is exercised as UID 99/GID 100 with a read-only root and tmpfs configuration/archive mounts. Native Unraid GUI testing remains the next pilot step. The public-release gate remains open: upstream coordination, CI/registry publication, extended reliability and independent review are not completed by these tests. Application licensing has been settled as AGPL-3.0-only.

## r4 licensing/source package — 2026-12-06

AGPL-3.0-only approved by the project owner and applied to the original application, documentation and packaging. Root LICENSE is the unmodified GNU AGPL v3 text; third-party notices remain. The image has an SPDX license label and contains a curated corresponding-source archive with application/build inputs and the pinned modified archiver source. Runtime data folders and research notes are not copied into that source stage.

Two additional source-offer tests passed against the final built image: authenticated fixed-path license/source downloads, and exact application-code/license matching plus an allowlist check excluding runtime keys/config/media. The existing dashboard authentication test and all ten isolated Unraid helper tests also passed. The pinned Go suite reran successfully during the image build. No new live account backup or external publication was performed for this licensing update.

## r5 native installation and release tooling — 2026-12-06

The application/source/release suite passed **50 tests as UID 1000**, including actual patched-engine subprocesses. A separate disposable root container passed **12 installer/bridge tests and three bootstrap tests** without a Docker socket. These are 65 distinct tests across the two environments. Root-only tests are deliberately skipped in the application run. New coverage includes authenticated first-use setup, private key/password preservation, refusal to adopt unknown storage, retry after a failed settings commit, curated source/template generation, and preventing image pushes after test failure.

The actual native-template runtime smoke passed on local Linux Docker using read-only root, CHOWN/SETUID/SETGID/KILL only, no new privileges, Docker init, loopback-only HTTP and fresh tmpfs config/archive mounts. The application ran as UID 99/GID 100 with zero effective capabilities. Authenticated HTTP form setup created a single synthetic account, mode-600 keys/password, matching destination marker and a disabled schedule. SIGTERM reached the app through init and exited cleanly without a forced kill. No family data, remote API requests, host config/archive mounts or email were involved. This is an HTTP integration test, not an r5 browser or native Erebus test.

Reproduce the disposable native check from the project root:

```bash
python3 tests/native_smoke.py --image immich-local-backup:0.1.0-dev --disposable
```

The `install-template` helper was tested with fake Unraid/Docker commands for XML paths, preserving the existing container/data, password-field handling and the restricted bootstrap flags. The notification bridge was tested against the actual-running-container path as well as its stopped-service fallback. Native Unraid template editing, first-use setup, host reboot, registry update and real notification delivery remain supervised pilot checks.

Release preparation produces Codeberg source plus an optional small GitHub template mirror with license, icon, repository profile and a `beta` image reference. Mock command execution verified build/tests before pushes, failure stopping publication, and version/beta ordering. The publisher also gates pushes on the disposable native runtime smoke. No real registry push, Codeberg/GitHub repository, CA submission/approval or CI runner was created. Image/source publication requires the owner's actual namespaces and local registry login; the code does not embed or request tokens in chat.

## r6 dashboard login configuration — 2026-12-07

Both Unraid templates expose Admin username and masked Admin password variables. Nonempty values update the dashboard login on startup; blank values preserve saved credentials. Existing `backup`/`dashboard-token` installations and the r5 first-use password remain compatible. Custom credentials are committed as one private mode-600 JSON file. A separate credential lock allows startup/login updates independently of a CLI backup's run lock.

**54 application/source/release tests passed as UID 1000, plus 15 isolated installer/bootstrap tests** (69 distinct tests). Four new cases cover first-use custom credentials and blank-field persistence, legacy-to-custom rotation without changing account keys/storage settings, failure leaving the prior credential pair intact, rejecting invalid inputs without exposing passwords, and HTTP acceptance of the custom login with rejection of the old login. The actual native-template Docker smoke also passed using a custom username/password, private saved credentials, UID 99/GID 100, no application capabilities and clean init-forwarded shutdown. No real keys, family media or remote API requests were used. Native Erebus settings editing remains a user pilot check.

## GitHub release preparation — 2026-12-07

GitHub account `cozened` selected as the primary owner; a private `cozened/immich-local-backup` repository was created. GitHub/GHCR preparation, a verification-only release command and a pinned checkout workflow were added. Push/PR/manual CI verifies without publishing; explicit beta releases use a separate package-write job to build/test before pushing images.

The prepared GitHub tree built and passed **55 application/source/release tests plus 15 isolated installer/bootstrap tests** (70 distinct tests), followed by the actual native-container setup/shutdown check. Verification made no registry push. Local SELinux verification uses the existing source-only label-disable pattern instead of relabeling the checkout. CI execution, public package visibility, anonymous registry pulls, Community Applications scanning/review and installation from a registry remain separate checks. No family credentials, media, research notes or external support messages were published.

## r7 shared default and path entry — 2026-12-07

At the owner's explicit request, fresh installations default to `backup` / `immich-backup` and changing it is optional. Blank fields preserve saved credentials on existing installations. A missing credential file on an already configured library requires explicit recovery rather than silently applying the shared default. The local `password` command displays the saved login without changing it. Custom passwords are not emitted in startup logs; first-start logging identifies only a newly created shared default.

**56 application/source/release tests and 16 isolated installer/bootstrap tests passed** (72 distinct tests), plus native-container checks with both explicit custom credentials and the shared default. Default login, CLI display, authenticated setup, private saved credentials, zero application capabilities and clean shutdown passed in actual disposable Docker containers. Existing login preservation, optional rotation and explicit recovery are covered by unit/HTTP tests.

The real-terminal path regression passed after replacing prefilled Readline inputs with bracketed defaults and an empty input line. Running the same case against the original helper reproduced the concatenated path failure. This fixes future input; it does not move or rewrite an existing archive. The user reported that Erebus currently mounts the combined path and the intended destination is absent. Its live backup, notification delivery, copied-data validation and any subsequent relocation remain user-side checks; development has not moved family originals or changed Erebus's mounts.


## r8 consistent dashboard login — 2026-12-08

Fresh Docker, Compose, Unraid browser and command-line setups now use `admin` / `immich-backup`. Custom passwords accept 4–4096 characters. New credentials are saved as a private atomic username/password pair; existing `backup` token logins and custom logins are retained. CLI initialization now uses the same credential setup as browser startup, including the admin environment overrides. Both Unraid templates and the current user documentation describe the same defaults and minimum.

The final application/source suite ran 73 tests: 57 passed, with the 16 root-only checks skipped there. Those 16 installer/bootstrap checks passed separately in a disposable root container. Coverage includes four-character first use, persistence across blank restarts, HTTP login, rejecting shorter passwords without replacing a saved login, old token compatibility, fresh defaults, and CLI defaults/custom overrides. Native container checks validate both explicit four-character authentication and the shared default, private files, PUID/PGID, disabled first-use scheduling, and graceful shutdown. No family originals or keys were used.

Erebus remains a user-operated r6 deployment until upgraded. Its archive copy checksum comparison completed successfully with directory timestamp differences only, and the user confirmed Docker's archive source is `/mnt/user/Backup/Immich/PixelUnion`. The first reported run at the new location was interrupted before verification; diagnostics and a successful supervised run are still pending. The old archive remains preserved, and notification delivery is not confirmed. These login changes do not establish backup success on Erebus.


## r9 form login and browser sessions — 2026-12-08

Replaced HTTP Basic prompts with a normal Sign in form using standard username/current-password autocomplete and a Sign out action. Saved credentials, account configuration and archives are unchanged. Successful login rotates the random cookie and CSRF value; session values contain no password/API key and only their SHA256 lookup keys are stored in bounded process memory. Sessions have a 30-minute idle limit and 12-hour absolute limit, and all expire on service restart. Authenticated and sign-in forms use session-bound CSRF values and same-origin checks. Failed logins are generic and rate-limited. Cookies are HttpOnly and SameSite=Strict, with an explicit Secure-cookie setting for HTTPS deployments. The helper preserves that preference during upgrades.

The application/source/release suite ran 81 tests (65 passed, 16 root-only checks skipped there). The 16 installer/bootstrap checks passed separately in a disposable root container. Eight new HTTP/session checks cover password-manager field markup, lack of Basic challenges, protected routes, session rotation, forged/replayed cookies, logout revocation, per-session login CSRF and origin checks, wrong-credential throttling, expiry, restart invalidation, storage bounds and explicit Secure cookies. Existing GUI, backup, archiver and source-offer tests now authenticate through the real form. Native container checks passed with both a four-character custom password and the shared default, including login, authenticated setup, logout, private files and graceful shutdown.

A real in-app browser test against a local disposable tmpfs container confirmed the sign-in page renders, normal form submission opens authenticated setup, and Sign out returns to the login page. No family API keys or photos were used. Password-manager autocomplete attributes were inspected and HTTP-tested; individual third-party password-manager extensions were not tested. The local preview is removed after testing. Erebus's active backup was not stopped or upgraded by this development work.

Independent missed-backup monitoring (for example, a Healthchecks.io check notified only after all enabled accounts are verified) is recommended next, but is not implemented in r9. `/healthz` is an unauthenticated liveness check, not a backup-success or notification-delivery guarantee.


## r10 About page — 2026-12-08

Added an authenticated About page with backup/verification flow, PixelUnion immich-archiver credit and pinned revision, local engine changes, retained originals, file-based recovery, scope limitations, notification limits and source/license links. Navigation includes About both before initial account setup and during normal operation; the page does not read archive contents or change backup state.

The existing HTTP checks now include authenticated/unauthenticated About access and secret-free output. The application/source suite passed 65 tests (16 root-only checks skipped there); the 16 installer/bootstrap checks passed separately. Both native-container modes passed with About available before first-account setup. A real browser sign-in and navigation check confirmed the page layout and links. No new test case was added for static prose. Runtime source matching and bundle checksums are checked on the final artifact. No Erebus container, active family backup or remote Immich data was changed.


## r11 decimal storage display — 2026-12-08

Changed the shared dashboard size formatter to decimal kB/MB/GB/TB, affecting overview totals, account cards, progress and recent history consistently. Manually checked zero, the decimal unit boundaries through TB, and the reported the two pilot accounts archive byte counts (273.7 GB and 4.8 GB). No persisted byte counts or media files are converted. The final source offer and existing dashboard HTTP checks are verified against the updated image. The preceding r10 full-suite results remain historical; this display-only change does not add new tests or rerun the backup suite.

## r12 archive permission inheritance — 2026-12-08

New archive directories inherit the selected destination's access bits or default ACL; originals and sidecars inherit its read/write access without executable bits. The archiver runs with a child-only umask derived from that destination. Configuration, API keys, login credentials, internal manifests and state remain private. Startup preserves an existing archive mount's permissions, and the Unraid helper creates new archive paths using their host parent's access. Existing archive files and directories are not recursively rewritten during upgrade.

The application/source/release suite ran 86 tests: 69 passed and 17 root-only checks were skipped there. Those 17 installer/bootstrap checks passed separately in a disposable root container. Four new archive-permission tests exercise five destination modes, existing-directory preservation, Linux default ACL inheritance, private configuration and state, and downloads through the actual patched Go engine. Root checks also prove a second share user can read archive metadata while being denied private credentials. The pinned Go suite passed during the patched engine build. Both native-container modes passed authenticated setup, preserved archive mount permissions, private credentials, application UID/GID with zero effective capabilities, and clean init-forwarded shutdown. No family API keys or remote Immich requests were used in these automated checks.

On Erebus, the user reported a successful two-account verified run on r8, then stopped an extra exploratory run. After a separately scoped manual ownership/mode repair of the archive, the user reported that a photo opens through the share. Video playback and access to a newly downloaded original after upgrading to r12 remain pilot checks. Development did not directly modify Erebus. Notification test receipt was reported by the user; unattended forwarding of a completed run still needs confirmation.

## r13 generic setup examples and spaced labels — 2026-12-08

Removed personal account/server examples from setup, current documentation and synthetic test fixtures. Fresh browser setup uses an empty required URL with `https://x.pixelunion.eu` as its placeholder; CLI initialization also requires an explicit URL. Additional-account forms retain the user's already configured server as a convenience. Labels such as `John Doe` are accepted consistently in web/CLI setup, account addition and stored configuration. The exact label remains the folder name; no existing account or folder is renamed. Case-only duplicates are rejected to avoid SMB ambiguity.

The application/source/release suite ran 89 tests: 72 passed, with 17 root-only checks skipped there. The 17 installer/bootstrap checks passed separately. New cases cover rejection of traversal, separators, control characters, invalid boundary spaces and case-only duplicates without saving keys; existing label compatibility; and refusal to initialize an unspecified server. Existing HTTP/CLI checks now create an account named `John Doe`, and actual Go-engine download/permission tests use an archive folder with that space. Both native-container setup/authentication/shutdown modes passed with disposable storage. No family keys, media or remote server requests were used. Final source matching and bundle checksums are verified separately after packaging; no r13 Erebus upgrade has been performed by development.

## r14 Unraid notification cron registration — 2026-12-08

The user supplied Erebus's actual `/usr/local/sbin/update_cron`. It concatenates `dynamix/*.cron` and cron files belonging to registered `/var/log/plugins/*.plg` plugins; it ignores the unregistered Docker helper's own directory. Earlier helper tests substituted an unconditional-success update command and did not catch that integration error. An empty `crontab -l` alone was also an insufficient diagnostic: this installation generates `/etc/cron.d/root` using `crontab -c /etc/cron.d`.

The helper now atomically installs its named entry at `/boot/config/plugins/dynamix/immich-local-backup.cron`, removes its own legacy file, runs `update_cron`, and checks the exact generated entry before reporting registration success. Existing bridge upgrades migrate either the legacy or already repaired layout. The helper and folder settings remain in their separate application folder; other plugins' source cron files are not edited.

All **20 isolated installer/bootstrap tests passed**. The tests now use the supplied shell script's actual directory-selection logic with registered-plugin fixtures and a substitute crontab writer inside the disposable container. Coverage reproduces the ignored legacy folder, verifies migration and repeat-install idempotence, preserves an unrelated registered plugin job, rejects a silent registration failure, and refreshes a bridge already repaired manually. The application, archiver and backup schedule logic are unchanged from r13; their full r13 results above remain historical rather than a new r14 full-suite claim. Final corresponding-source matching and bundle checksums are checked against the packaged image.

The user performed the scoped cron-file relocation on Erebus and supplied output confirming the five-minute entry appears in `/etc/cron.d/root`. As the backlog drained, the user supplied two verified-notification emails with different Event IDs and then the latest run's updated status: handed to Unraid, finished 08 December 2026 at 16:47:15 GMT. This establishes user-reported automatic forwarding, email receipt and acknowledgement of that run after the cron repair. It is not an independently observed test or a guarantee of future delivery. Reboot persistence and the next eligible scheduled backup remain pilot checks. Development has no direct remote access and did not modify Erebus itself.

## r15 honour later same-day backup schedules — 2026-12-08

Replaced the calendar-date guard with a comparison against today's configured local-time occurrence. An earlier run no longer suppresses a later time that day; a run started at or after the configured time still counts, including failures/stops, preventing repeated automatic retries. A later saved time creates another eligible occurrence without deleting history. UTC comparisons preserve first-occurrence behavior during repeated DST hours; nonexistent times shift forward by the clock change. The overview now refreshes every 30 seconds while scheduling is enabled and idle, and every five seconds while a backup is active. Settings/account forms are not automatically refreshed.

The full application/source/release suite ran **96 tests: 76 passed and 20 isolated root-only checks were skipped there**. Those **20 installer/bootstrap checks passed separately**. Four new scheduler cases cover the supplied same-day timing scenario through the actual scheduler loop and persisted history, moving the time later, restart deduplication, failed/stopped occurrence suppression, a local date across UTC midnight, and both DST transitions. Existing HTTP checks verify the idle overview refresh and no refresh of the Settings form. Both native-container authentication/setup/shutdown modes passed.

A separate real-clock check ran the actual service and bundled Go engine in a disposable read-only-root container with a private network-none loopback synthetic Immich server and tmpfs data. It seeded earlier backup history, configured the next clock minute, observed an automatic start no earlier than that minute, verified three downloaded originals in a spaced account folder, and checked the queued success event links to the new run. No manual Start action, mocked service clock, family key/media, remote API, host runtime mount, exposed host port or actual email was used. This establishes local automatic execution, not an r15 Erebus pilot result. The existing r14 cron-regression checks remain passing. Final corresponding-source matching and bundle checksums are verified after packaging.

## r16 daily/weekly schedules and next-run display — 2026-12-08

Added Daily and Weekly modes, one or more selected local weekdays, and a shared schedule validator/calculator used by execution and the next-run display. Configurations without the new fields retain daily behavior and the existing `daily_at` start time. Weekly requires at least one valid day. Overview and Settings show the next selected day/time, a due/waiting message, or disabled/no-enabled-account status. Catch-up is limited to the same selected day; earlier missed days are not replayed. R15 occurrence deduplication, disabled schedules, failure/stop handling and DST rules remain in place.

The application/source/release suite ran **102 tests: 82 passed with 20 root-only checks skipped**. The **20 isolated installer/bootstrap checks passed separately**, for 102 distinct passing tests. Six added cases cover selected weekdays, multiple weekdays, unselected-day suppression, same-day catch-up, weekly restart deduplication, UTC/local week boundaries, next-run messages, legacy daily settings, validation and HTTP round trips through all seven checkboxes. Existing asynchronous stop coverage now waits for the queued notification, which is committed after terminal run status, and checks its linked run ID. Both native-container setup/authentication/shutdown modes passed.

The real-clock disposable service test also passed in Weekly mode with today's weekday selected and the next clock minute configured: no manual Start action or mocked service clock was used. The actual bundled engine downloaded and verified three synthetic originals and queued a linked success event. The network-none container used loopback synthetic API traffic, read-only source/root and tmpfs data; no family keys/media or host runtime mounts were involved.

A browser preview using disposable accounts saved Weekly with Monday and Thursday, retained both checked days after submission, and displayed Thursday 10 December 2026 at 03:00 GMT as the next run. The form layout was visually inspected and a screenshot saved separately. The preview tab/container were removed. No Erebus settings or active backup were changed. The user reported r15 now starts automatically on Erebus; completion of that particular run and an r16 host upgrade remain user-side checks. Final source matching and bundle checksums are verified after packaging.

## r17 conditional weekday visibility — 2026-12-08

A CSS selector hides the weekly fieldset when Daily is selected and reveals it immediately for Weekly. Checked controls remain enabled and submitted while hidden, retaining selections through mode changes and saving. No JavaScript, content-policy relaxation, scheduler changes or settings migration are introduced.

A real disposable-browser check verified Daily hides the fieldset, Weekly reveals it, and selected Monday/Thursday survive switching to Daily, saving, and returning to Weekly. The Daily layout was visually inspected and a screenshot saved separately. The preview tab and tmpfs container were removed. The existing weekly form/validation and request-protection HTTP checks both passed. This presentation-only update does not rerun the full r16 backup/engine suite or add implementation-mirroring unit tests. Final source matching and bundle checksums are verified after packaging. No Erebus settings, accounts or active backups were changed by development.


## First public container — 2026-12-08

GitHub published `v0.1.0-beta.1` from commit `73400b34a78f3a8582cdc5d77e0cdb4ef6e0a29b`; its build/test/push workflow passed. The user downloaded `ghcr.io/cozened/immich-local-backup:beta` on Erebus. An independent anonymous manifest request returned HTTP 200 with the same digest: `sha256:6d11a1872e3a5b251505e44f8fd4f1e7f6348d2f813ccd4c46d7444688f7337c`. This confirms public image access; it does not yet confirm registry-based Unraid installation or upgrading the running pilot. The public native template now selects GHCR; the offline prototype template uses a non-XML example suffix to avoid duplicate app discovery. Community Apps submission/review and host reboot persistence remain pending.

The template promotion passed four release-tool checks, sixteen isolated root installer checks, shell syntax validation, and a scan confirming there is exactly one app XML pointing to the public GHCR image. Application/runtime code is unchanged from the published beta.

## Fresh published image in a Linux VM — 2026-12-08

A clean Ubuntu 24.04.5 QEMU/KVM VM with a fresh Docker installation anonymously pulled the published beta digest. Native first-use checks passed for both shared-default and custom logins. A separate fresh bind-mounted installation passed GUI setup, a three-original photo/video backup, archive access by another UID, container recreation and incremental verification, deliberate corruption detection and recovery, remote-deletion retention, weekly automatic start, and a full guest OS reboot with automatic container startup and persisted login/history/checksums. Five runs verified; one intentionally failed during the corruption test. The authenticated source download matched the image's corresponding source archive.

See the [fresh VM report](FRESH-INSTALL-VM.md) for environment, evidence and limits. The VM was powered off and its disks/key removed. This is a Linux/Docker check, not an Unraid Docker Manager or host-notification integration test. Unraid registry-run completion, fresh Docker-tab installation, host reboot persistence and Community Apps review remain pending.

## Beta.2 URL and parallel-session regressions — 2026-12-08

The first beta reproduced a cookie collision when two independent dashboards used the same hostname on different ports. A single shared browser cookie jar lost authentication across the two services. A missing domain suffix did not itself revoke a session: it is syntactically valid, saves locally without an API request, and an unreachable-server connection test reports an error while retaining the saved account/session.

The beta.2 source stores a stable random cookie namespace per configuration directory in private `dashboard-cookie.json`, preserving independent cookies for parallel installations. Session tokens remain process-local. Malformed IPv6, invalid/nonnumeric/out-of-range/zero ports, unsupported schemes, whitespace/backslashes, query strings and credential-bearing URLs produce a setup error without saving account/key/archive state. Local HTTP hostnames, IP addresses, custom ports and IPv6 remain supported. No DNS or API request is introduced during setup.

Three new HTTP regression tests cover malformed-URL correction in the same session, a simulated DNS failure after saving an incomplete domain, and two installations sharing one browser cookie jar including independent logout. The complete local beta.2 candidate verification passed **105 distinct tests**: 85 in the application run, with 20 root-only cases skipped there and passed separately. Both native-container default/custom-login setup/shutdown checks passed. A further check with two actual native-template containers on different localhost ports and empty tmpfs storage kept both signed in together after malformed-URL submissions. These checks used synthetic credentials and made no requests to family servers.

Candidate verification log: `/tmp/ilb-beta2-url-session-verify.log`; parallel-container log: `/tmp/ilb-parallel-container-smoke.log`. These local checks built `ghcr.io/cozened/immich-local-backup:0.1.0-beta.2` without pushing it. Publishing its GitHub release runs the build/tests again before publishing the versioned image and moving the public `:beta` channel. Older beta.1 installations need a separate/private browser window for parallel dashboards until upgraded.

The user confirmed the existing Erebus installation completed a registry-image backup as Verified and received its automatic success notification. The user subsequently confirmed the separate fresh installation through Unraid Docker Manager also completed a Verified backup. No Unraid reboot or Community Apps approval is claimed.

Beta.2 publication completed from source `805527dfe7860779b7acc5043fd53afd644c1b78`. [GitHub workflow 48186545654](https://github.com/cozened/immich-local-backup/actions/runs/48186545654) passed its build/tests and registry pushes. Independent anonymous registry requests confirmed both `:0.1.0-beta.2` and `:beta` serve digest `sha256:bdbb55bc0f841ba47ed6c34bc8915bc948e0582d6862dea89a795a0b568f810e`; its image configuration reports version `0.1.0-beta.2` and architecture `amd64`. The release is now available through normal Unraid Docker updates.

## Beta.3 account removal and CI progress regression — 2026-12-08

Accounts now has a confirmed Remove account action. Removal uses the shared backup lock and commits the account-list change before deleting an unshared app-managed key. Photos/videos, metadata sidecars, identities, manifests, destination markers and history are retained. Shared or custom key paths are kept. Removing the last account disables scheduling while keeping the dashboard/configuration valid with zero accounts; new accounts can be added through the GUI or CLI. Retained identities still prevent reassignment to another Immich user, and case-only collisions with retained archive labels are refused.

Seven additional regression tests cover authentication/CSRF/origin/confirmation and active-lock refusals, unchanged media/history, removal of the last account and adding another, failed configuration commit retaining the key, shared/unmanaged keys, retained archive identity, CLI addition with zero accounts, retained-label case protection, and empty-list schema validation. The application suite passed **112 distinct tests** across the non-root run (92 passed, 20 root-only skipped) and the separate 20 root installer/bootstrap checks.

An earlier source CI run, [48186162156](https://github.com/cozened/immich-local-backup/actions/runs/48186162156), failed the progress test because it assumed a `.part` file would still be the final progress snapshot after the synthetic downloader completed. The published beta.2 workflow and later source runs passed. The test now makes the actual child downloader wait until partial-file/byte progress has been observed before finalizing its file; it validates the in-transfer event and the completed original without assuming the last sample occurs before rename. Ten repeated focused runs passed. No production progress or download behavior was changed for this test fix.

Native smoke checks now use disposable persistent Docker volumes, refresh an ephemeral host port after restart, and wait only for the specific startup-recovery lock before first setup. This makes the new restart check exercise retained configuration rather than tmpfs, which disappears on stop. Both custom and default login modes passed setup, last-account removal, private-key cleanup, destination retention, restart with zero accounts, login and graceful shutdown. Test containers/volumes were removed; no production account or archive was changed.

Beta.3 was published from `6201beeeea6dd74af65535ff455d2d93d5ab8ac7`. The [source check](https://github.com/cozened/immich-local-backup/actions/runs/48189212985) and [publication workflow](https://github.com/cozened/immich-local-backup/actions/runs/48189281540) both passed. Anonymous GHCR requests confirmed `:0.1.0-beta.3` and `:beta` share digest `sha256:6230c3e30b505666de338e552879ce67c56b9d19289a20df5a8cb5c197b3d9e0`, with image version `0.1.0-beta.3`. Local final verification: `/tmp/ilb-beta3-account-removal-final-verify.log`.

## Beta.4 notification cadence and activity reporting (2026-12-13)

Added issues-only/every-success/weekly/monthly choices, verified new-original counts per account, global and per-account inactivity thresholds, persistent report deduplication/retry state and an updated Unraid data-only bridge. Existing successful-run preferences are retained until changed; failure/interruption/stop alerts remain immediate. Reporting failure is isolated from file-verification status.

Deterministic clock tests cover month/leap-year boundaries, weekly weekdays, DST, local period dates, next-summary times, initial enablement, latest-period catch-up, legacy unknown counts, partial-run account additions, SMTP failure/retry suppression, quiet-account warnings/reset/disabled overrides, active-backup deferral and restart deduplication. Reporting uses a separate lock so notification delivery cannot block backup controls. HTTP tests cover preference/account forms, CSRF/authentication, preserving preferences when changing backup schedules, invalid input and the old-bridge capability gate. Actual pinned-engine tests check initial additions, unchanged incremental zero counts and retained-deletion zero counts. Isolated root tests forward detailed reports as one quoted argument and refuse oversized/control-character payloads without acknowledging them. Native fresh setup/restart checks preserve existing accounts/auth/history behavior.

**126 distinct tests passed** across the non-root application/engine/source run, isolated root helper/bootstrap run and the added HTTP acknowledgement check. Both native-container fresh setup/restart/login smoke checks also passed. The browser check saved monthly reporting with a 30-day threshold and verified weekday visibility. Tests use synthetic local media and a fake Unraid notifier; no family API keys or email are involved. Weekly/monthly time behavior is verified with injected dates rather than waiting a calendar month. Real Unraid delivery of the new detailed reports remains a supervised upgrade check. An offline app/host still requires independent monitoring. SMTP/host acknowledgement cannot guarantee exactly-once email delivery after a crash.

## Beta.5 quiet notification defaults (2026-12-13)

Fresh web and CLI setup now share monthly summaries at 09:00 in the backup time zone and a 30-day no-new-media warning. Delivery is still disabled until configured. Existing configurations are not merged with new defaults, preserving explicit preferences and legacy successful-run behavior. Enabling an old Unraid helper refuses these detailed-report defaults before committing settings; the current helper enables them without changing notification preferences.

Setup tests check both initialization paths, disabled delivery, old-helper refusal without a settings change, current-helper enablement and preservation of legacy preferences. The unchanged calendar, activity-monitoring and delivery tests cover the selected behavior. Publication verification also runs the full application/engine/source suite, isolated root helper/bootstrap suite and both native setup/restart smoke checks.

## Beta.6 standalone Resend/SMTP and legacy Unraid cleanup — 2026-12-14

Dashboard forms stage private Resend/SMTP settings, test provider acceptance and require the user's explicit received-email confirmation before activation. Existing notification settings/backends remain active until that point. Activation preserves the cadence, retires new legacy outbox exports and migrates queued messages durably to the in-container queue. A dedicated background worker persists attempts and receipts, retries failures, updates history, and runs independently of backup controls. Resend uses the fixed HTTPS endpoint, certificate verification, no redirects and stable idempotency keys; direct email summaries include every account without the legacy bridge's truncation. No webhook, public dashboard URL or second container is required.

New tests use a real local synthetic HTTP email endpoint for request/response and redirect checks, mock SMTP TLS/authentication, and cover staged setup, confirmation/capability checks, secret-free pages/errors, credential reuse and changed-host refusal, failed-provider retries across worker restarts, immediate retry after credential changes, disabling delivery without deleting messages, durable legacy migration, full 100-account reports, receipts/history and backup-lock independence. An actual service subprocess delivers a previously queued email through the local synthetic provider, then restarts without sending it again. Tests send no production email and use no real keys.

The cleanup script's root tests run only inside a disposable container without a Docker socket, using fake Unraid/Docker commands. They cover not-ready refusal, preview-only behavior, scoped deletion, idempotency, unrelated cron/data preservation, unfamiliar files/modified cron refusal, and restoration after cron-refresh failure. Real Unraid cleanup remains a user-executed migration after an actual confirmed test email. SMTP and remote acceptance are not exactly-once/inbox-receipt guarantees; the documented Resend idempotency window is 24 hours.

## Beta.7 retirement of private-pilot host integration — 2026-12-14

The owner confirmed a real Resend test email, successful activation and monthly-preference save on Erebus. The guarded cleanup initially refused an extra path-settings backup; after preserving it outside the helper folder, the supplied apply output confirmed removal of the helper and cron entries with container, accounts, configuration, schedules and archives untouched. These are user-reported results, not independent access to that host.

Removed the pilot installer, offline bundle builder/template, host notification backend and its enable/export/acknowledgement commands, host capability gate and upgrade instructions. The native Unraid Docker template remains and describes direct email. Only read-only recovery of previously queued pilot messages and the guarded retirement check/script remain; there is no installer or host-dispatch path. Historical validation sections above record tests of earlier versions, not current setup requirements.

Regression coverage now uses the container email outbox and receipts for verified/failed/stopped runs, summaries, activity warnings and scheduler notifications. Stale host settings cannot block monthly preferences or take precedence over direct email. Release-source checks require the native template and exclude the retired installer/backend. Cleanup tests use static retired-file fixtures and a fake Docker readiness check; no helper is installed to exercise them. Full release verification also exercises the pinned archiver, source offer, bootstrap and both fresh-install/restart login modes.

## Beta.8 simpler settings presentation — 2026-12-14

Grouped schedule controls into a compact card and combined provider setup, delivery status and reporting preferences into Email notifications. A single service selector shows only relevant Resend/SMTP controls. Setup progresses through save, test and received-email confirmation; an active setup collapses provider editing. While a replacement is pending, the active provider's separate test action is hidden so the next setup action is unambiguous. Notification frequency/time sit together; time-zone details, inactivity thresholds, delivery diagnostics, disabling email and storage guidance expand as needed. Existing endpoints, credentials, configuration values and backup/reporting semantics are retained.

Browser checks use a loopback-only disposable container, synthetic accounts/media and a local fake Resend endpoint. Real form submissions exercised weekly weekday saves, daily schedule enablement, Resend setup/test/confirmation, monthly/weekly/issues-only preferences and the active email test action. Switching from SMTP with an irrelevant invalid port to Resend did not block submission. Desktop and 390px mobile layouts were inspected; mobile document width matched viewport width without horizontal overflow. No real credential or external email was used. Existing authenticated HTTP tests cover setup privacy, confirmation, busy locks, provider failure, preferences and receipt diagnostics; full release checks also exercise the engine/source and native-template fresh-install/restart paths.

## Calendar reports at midnight — 2026-12-14

Removed the report-time field and fixed weekly/monthly boundaries to 00:00 in the backup time zone. Older saved times are ignored; saving preferences removes the retired value without resetting the reporting start. Existing reporting state retains its observed period when only the time changes. The next-report display uses a date only.

Targeted reporting, authenticated dashboard and setup checks ran 46 tests: 45 passed and one engine-dependent test was skipped because ILB_TEST_ENGINE was not configured. Coverage includes immediately before/at midnight, leap-year month ends, weekly daylight-saving boundaries, year rollover, legacy-time migration, report deduplication, preserved preference history and fresh defaults. Browser form submissions in a disposable local preview verified weekly Friday saves and monthly saves, conditional weekday visibility, the midnight wording and the next-report date. Preview media, accounts and email delivery were synthetic. This change has not yet undergone full release verification or been published.

## Settings tabs and installed version — 2026-12-15

Split Settings into Backup schedule, Notifications and Email delivery, using ordinary links with aria-current page rather than JavaScript tab roles. POST success and validation-error responses return to the relevant page. Core schedule/connection/activity controls are visible; only supporting delivery help expands. Report choices explicitly separate successful-backup reports from always-on problem alerts. The activity checkbox saves zero when disabled, accepts 1–3650 when enabled, and ignores the inactive hidden threshold. Existing numeric-only forms remain compatible. Docker exports its APP_VERSION build argument to the application, which displays the version on sign-in and beneath Sign out across the dashboard.

Regression coverage adds authenticated tab navigation, isolated forms and configuration preservation, per-tab save/error handling, activity warning enable/disable validation and escaped version display. Full container verification ran 130 tests (eight root-only tests skipped in that non-root pass), followed by all eight root-only cleanup/bootstrap tests. Both native-template fresh-install/login/restart/shutdown scenarios passed. Browser checks used the built container with synthetic media, accounts and a local fake email service: weekly Friday save, activity disable, monthly preferences, visible delivery fields, login/sidebar version, and responsive layouts. No production data or external email was used. The image is prepared locally; no publication has been performed.

## Beta.10 mobile time-field sizing — 2026-12-15

The owner reported the Start time field extending beyond its form on an iPhone. Schedule/email grid columns now use zero minimum tracks, their cells can shrink, and time inputs have explicit inline-size limits with native appearance reset. The WebKit date/time value is left-aligned. The native time input and saved schedule behavior are retained.

Existing dashboard checks ran 25 tests: 24 passed and the engine-dependent test was skipped in the local source-only pass. A disposable browser preview at 390px verified equal 301px time/select widths, no horizontal overflow, and a successful 20:00 schedule save. The preview used synthetic accounts and media. These browser checks used Chromium at phone size, not an actual iPhone/WebKit runtime; device confirmation remains pending. The release workflow supplies the complete built-container, root-only and native-install checks.

## Partner timeline ownership filtering — 2026-12-16

A user-reported backup stopped because metadata search included another owner’s media. The owner confirmed partner sharing with partner media shown in the timeline. Immich v3.4.2 SearchService.getUserIdsToSearch includes those partner IDs, so this is supported source behavior rather than evidence of a bad API key.

The Python inventory and bundled archiver now select each authenticated account’s own media across all result pages. Unknown ownership fails closed; partner-only pages do not terminate pagination. The engine resolves its identity through users/me for personal-library searches and rejects cross-owner Live Photo video components before downloading them. Existing account binding, checksums, retained originals and source-change detection remain in force. Partner media must be backed up through its owning account’s configured key.

Tests use synthetic HTTP responses, not the family server or real API keys. They cover partner-only pages, unsafe partner filenames excluded before download, unknown owners, UUID case, repeat backups without duplicate downloads, partner-only metadata changes, owned-library changes preventing a verified commit, and owned versus foreign Live Photo components. Added Go regressions exercise the actual client, including invalid identity/ownership. Full local verification runs the modified Go engine tests, 134 application tests (eight root-only skips), the eight root-only tests, and both fresh-install/login/restart/shutdown checks. This fix was published in beta.11; a backup on the live hosted instance remains a supervised user check.

## Remembered dashboard login — 2026-12-16

The sign-in form offers an optional, initially unchecked **Keep me signed in for 30 days** checkbox. Remembered sessions use a fixed 30-day lifetime and survive service/container restarts through private, atomic `dashboard-sessions.json` storage in the existing configuration volume. Only token hashes are stored; random browser tokens contain no password or API key. Short/anonymous sessions remain process-local. Stored sessions are bound to the current username, password and installation namespace, so a credential change clears old logins permanently. Logout persists revocation before reporting success and remains retryable on a storage failure. The ordinary idle/absolute limits, CSRF checks, cookie flags, login throttling and bounded session count remain in place.

Deterministic and real HTTP tests cover the opt-in form, fixed expiry, idle bypass only for remembered logins, restart continuity, durable logout, short/anonymous session exclusion, credential changes including Unraid overrides, clock rollback, namespace changes, corrupt/private/symlink storage handling, token-hash privacy, CSRF authentication and failed logout writes. The full disposable-container verification passed application/engine/source checks and root bootstrap/cleanup checks. Both default-password and custom-login native Unraid-template smoke tests saved a private remembered session, restarted the real container and accessed Accounts with the original browser cookie without signing in again. No production credentials, family media or email were used.

Local verification log: `/tmp/ilb-beta12-remember-verify.log`; prepared manifest: `/tmp/ilb-beta12-remember-candidate/release.json`.

## Recovery email after failed backups — 2026-12-17

The first fully verified run after one or more failed/interrupted runs records a recovery event in the same SQLite transaction as its terminal result. Intentional stops do not open an episode or clear a real previous failure. The reporter dispatches the event through the existing Resend/SMTP queue independently of report cadence. A stable run/event ID and persistent dispatch marker prevent ordinary repeated ticks or a restart between queueing and acknowledgement from creating another message. Queueing failures retry after ten minutes; provider failures retain normal email-worker retries. A recovery replaces the per-run success email in every-success mode. Disabled email stays disabled. Existing unresolved history is eligible for the next recovery, without backfilling historical recoveries.

Ten new synthetic tests cover all four report modes, repeated and partial failures, intentional stops before/after a genuine failure, interruptions and abandoned-run startup recovery, restart-before-queueing, queue/acknowledgement crash windows with queued and accepted receipts, queue/provider failures, disabled delivery, legacy history, private-diagnostic exclusion and invalid account/counter details. The full local release verification passed **154 distinct application tests**: eight root-only cases skipped in the non-root pass and passed separately. Engine/source checks and both default/custom-login native-container setup/restart/shutdown scenarios also passed. No family server or production email was used.

Local verification log: `/tmp/ilb-beta13-recovery-verify.log`; prepared manifest: `/tmp/ilb-beta13-recovery-candidate/release.json`.

## Automatic retry for changing libraries — 2026-12-17

Inventory changes now raise a typed transient error distinct from authentication, ownership, storage and corruption failures. A run retries only the affected account, allowing three attempts total with 60-second and 300-second cooperative waits. Every attempt repeats the existing identity, source-inventory and checksum checks. Downloaded files are retained and stable originals reused. The dashboard shows the next attempt and wait; successful account results record the automatic retry count. Pause/Stop remain run-scoped during waits, with paused time excluded from the delay. Intermediate source changes do not create terminal failed history or email; exhausting retries fails that account once and continues the remaining accounts. A real previous failure still receives its recovery email when the final run verifies.

Eight focused tests cover account isolation, bounded attempts/backoff, permanent-error exclusion, duplicate-inventory classification, stop semantics, recovery-email integration, paused-time accounting and real pause/stop control during a retry wait. A ninth test runs the actual patched archiver: a new original arriving after the first inventory triggers one retry, downloads only that extra original, and verifies all four retained originals with correct new-file counts. Continuous owned-metadata changes exhaust three attempts without advancing the previously verified manifest or redownloading the originals; retained bytes still match the saved hashes.

Full local release verification passed **163 distinct application tests** (eight root-only cases skipped in that pass and passed separately), engine/source checks and both default/custom-login native-container setup/restart/shutdown scenarios. Tests used synthetic local media and APIs, no family server or production email. Local log: `/tmp/ilb-beta14-source-retry-verify.log`; manifest: `/tmp/ilb-beta14-source-retry-candidate/release.json`.
