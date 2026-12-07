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

- User-reported pilot on Erebus/Unraid: run `20261206T151628Z-78257d0b` returned verified for Tomas: 32,842 files, 271,936,974,583 bytes, 32,746 current assets. The user confirmed files are present. This is a supplied runtime result, not an independently inspected archive or a restore test. No family keys/media were provided to development tests.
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
