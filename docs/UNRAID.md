# Optional Unraid setup

The XML uses the same Docker image and needs no User Scripts or Unraid notification plugin. The user reported a successful first Unraid backup. For the current bundled installer, in-place update and optional native notifications, use [the direct pilot instructions](UNRAID-TEST.md).

For a fresh Docker-tab installation with browser setup, use the r5 bundle's [native installation instructions](RELEASING.md). The manual route below is optional.

There is no public image or Community Apps listing. Build `immich-local-backup:0.1.0-dev` on Unraid, or export the locally built image and load it there.

1. Create dedicated empty configuration/archive folders using Unraid's share tools. Choose storage policy and enough space. Never select an existing production Immich upload folder.
2. Make those specific folders writable by UID 99/GID 100. Keep configuration private. If using other IDs, change the template and initialization command together.
3. Initialize locally from the Unraid terminal, substituting the desired host paths:

```bash
docker run --rm -it --user 99:100 \
  -v /mnt/user/appdata/immich-local-backup:/config \
  -v /mnt/user/backups/immich-local-backup:/backups \
  immich-local-backup:0.1.0-dev init
```

4. Add `packaging/unraid.xml` through your version's user-template workflow, or create equivalent container settings manually. The local image must exist first; select the same folder mappings and a free status-page port.
5. Run a manual backup before relying on schedules:

```bash
docker exec immich-local-backup python -m ilb.entrypoint run
```

6. Fresh dashboard username: `admin` (existing logins are retained). Display the saved login locally with `docker exec immich-local-backup python -m ilb.entrypoint password`. Custom passwords need at least 4 characters. Configure SMTP in `settings.json` and test:

```bash
docker exec immich-local-backup python -m ilb.entrypoint test-email
```

The local pilot image does not receive registry update notifications. The [release tooling](RELEASING.md) prepares versioned images and a beta update channel once a registry is selected and publication is completed. Preserve config/archive data when replacing the container. Stop it before moving folders, retain ownership and archive access permissions, and update mappings together. Use TLS or an SSH tunnel when appropriate; do not expose it to the public Internet.
