# Fresh Linux VM installation — 2026-12-08

Result: **passed** using the published first beta, rather than a development build. No family account, API key, production archive or existing application configuration was used.

## Environment

- Disposable QEMU/KVM VM: two virtual CPUs, 2 GiB RAM, 12 GB temporary disk, no host folder mounts.
- Official Ubuntu Minimal 24.04.5 LTS image, verified against the publisher's SHA-256 list; kernel `6.8.0-151-generic`.
- Fresh distribution Docker installation: `29.1.3`, overlayfs storage. No registry credentials or cached application image.
- Anonymous pull of `ghcr.io/cozened/immich-local-backup:beta` returned digest `sha256:6d11a1872e3a5b251505e44f8fd4f1e7f6348d2f813ccd4c46d7444688f7337c`, matching the image downloaded on Erebus.
- Container flags from the native Unraid XML. Separate empty guest bind mounts for configuration and archives; PUID/PGID 99/100. The synthetic API fixture was reachable only for this VM test.

## Checks

| Check | Observed result |
| --- | --- |
| Fresh default login and custom login | Both passed the image's native setup/authentication/shutdown checks. Default `admin` / `immich-backup`; separate custom four-character password. |
| Startup privileges and storage | Application UID/GID 99/100, zero effective capabilities, read-only container root. Configuration directory mode 700 and API key mode 600. |
| First-use browser forms | Setup and connection-test HTTP forms succeeded for label `John Doe`. Setup made no remote requests and left scheduling disabled. |
| First manual backup | GUI Start downloaded two synthetic PNG originals and one valid H.264 MP4. All three matched the fixture's SHA-256 values and the run reached Verified. |
| Archive access | New directories inherited mode 777 and media mode 666 from the selected test destination. A separate unprivileged UID could read every original through the container's archive mount. |
| Container recreation | Stopping, removing and recreating the container with the same two bind mounts preserved login, key, account and history. A second run verified without downloading originals again. |
| Corruption handling | Deliberately changing an archived original produced Failed history. Restoring its exact bytes allowed the next backup to verify. |
| Remote deletion | Removing an asset from the synthetic API inventory preserved all three local originals with unchanged checksums. |
| Weekly schedule | Saving a selected-weekday schedule through the HTTP form started a real backup at the next configured minute, despite earlier manual runs. That run verified and queued a success event. |
| VM reboot | A full guest OS reboot restarted the container automatically. The same login worked; six history records and all original checksums survived. |
| Source offer and key handling | Authenticated source download matched the bundled source archive; anonymous access required login. The test API key was absent from account pages and application logs. |

Six backup runs completed: five Verified and one deliberately Failed during the corruption check. Source API requests consisted only of GETs and metadata-search POSTs. Success/failure notifications were exercised through the application's Unraid outbox; no email receipt is claimed by this VM check.

The VM ran the existing native smoke checks from the image's corresponding source archive and an additional disposable guest-side HTTP/backup/reboot harness. Local evidence is retained under `dist/fresh-vm-20261208/`: test logs, environment details, structured results, harnesses, the synthetic MP4 and evidence checksums. The VM was powered off, and its temporary disks and SSH key were removed after collecting results.

## Limits and remaining release checks

This verifies a fresh Linux/Docker installation with the native template's runtime flags. Ubuntu does not emulate Unraid's Docker Manager, SMB share controls, flash configuration, cron installation or host notification service. The API fixture exercises real application and bundled archiver processes, but is not a new compatibility test against a live Immich server; see the earlier integration results in [validation](VALIDATION.md).

Before Community Apps submission, confirm the registry-based backup on Erebus finishes Verified, receives its success notification, and complete a fresh installation through Unraid's Docker UI using separate empty folders. Unraid reboot persistence and longer reliability testing remain pending. No Community Apps review or approval is implied.
