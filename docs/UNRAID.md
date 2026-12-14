# Unraid installation

The public Linux amd64 image is `ghcr.io/cozened/immich-local-backup:beta`. Versioned tags and changes are listed in the [beta releases](https://github.com/cozened/immich-local-backup/releases). Community Apps review is still pending; install the template directly for now.

## New installation

Run in the Unraid terminal as root:

```bash
mkdir -p /boot/config/plugins/dockerMan/templates-user
curl --fail --location --proto '=https' --tlsv1.2 \
  https://raw.githubusercontent.com/cozened/immich-local-backup/main/packaging/unraid-native.xml \
  -o /boot/config/plugins/dockerMan/templates-user/my-immich-local-backup-public.xml
```

In **Docker → Add Container**, select the `immich-local-backup` user template. Choose dedicated configuration and archive folders and an available web port (default 8097), then Apply. The image can prepare new empty folders and runs the application as UID 99/GID 100. Choose the archive folder's intended share permissions before backing up; new media follows that destination's permissions. Configuration and keys remain private.

Open WebUI. The fresh-install login is `admin` / `immich-backup`, or the credentials entered in the Unraid settings. Complete the first-account form with your own Immich URL and API key, test the connection, and start a supervised backup. Enable daily or weekly scheduling under Settings after that first run verifies.

For a separate test alongside an existing installation, use a different container name, different empty config/archive folders and another web port. Never run two containers against the same folders. The optional host notification helper targets the normal `immich-local-backup` container name.

## Move an existing pilot to the registry image

Wait for the current backup to finish and disable its schedule temporarily. In **Docker → immich-local-backup → Edit**:

1. Change **Repository** to `ghcr.io/cozened/immich-local-backup:beta`.
2. Keep the existing configuration/archive paths, port, user, extra parameters and environment settings. Leave blank login fields blank to retain the saved login.
3. Apply, then open WebUI. Confirm accounts and history remain, start a manual backup and check it reaches Verified. Re-enable the schedule afterward.

There is no need to initialize again, move media, or create another container. Existing originals, keys, history and manifests stay in the same bind-mounted folders. The r17 notification helper follows the actual container image and does not need replacing for this switch. Once using the registry image, use Unraid's normal Docker update action; older local-bundle `upgrade` commands intentionally refuse registry-based installations.

The user confirmed that switching the existing Unraid pilot to the registry image preserved history and completed a Verified backup with its success notification. The user also confirmed a separate fresh installation through the Unraid Docker UI completed a Verified backup. Retain your old image and settings until your own supervised upgrade check passes.

## Notifications and updates

From beta.6, configure Resend or SMTP in **Settings → Email delivery**, send its setup test, confirm receipt and activate. Delivery and retries run inside the container; new users need no host helper or cron entries. For older installations, use the [email migration and guarded cleanup instructions](EMAIL.md#remove-an-existing-unraid-host-helper) to retire the old Unraid bridge after direct email works.

The `:beta` tag receives subsequent tested beta releases. Apply updates when no backup is active. The app has no Docker socket and does not update itself. For fixed-version deployment, use a versioned tag such as `:0.1.0-beta.3` instead. Preserve both configuration and archives before upgrades. Use the WebUI on a trusted LAN or through an HTTPS reverse proxy.

See [native runtime and release details](RELEASING.md), [dashboard instructions](GUI.md), and [validation results](VALIDATION.md).

## Notification helper upgrade for beta4

Historical compatibility instructions for beta.4/5. From beta.6, prefer [direct email and host cleanup](EMAIL.md). New installations do not need this helper.

Update the container through Unraid first, while no backup is active. The beta.4 helper supports weekly/monthly summaries and no-new-media warnings. Updating the container alone leaves the old host helper in place. Existing success/failure notifications keep working; the GUI prevents enabling detailed reports until this helper is upgraded.

Run these commands on Unraid as root. They stage the new helper in a temporary folder, preserve the existing private path settings, and reinstall the five-minute cron bridge. No photos, keys or archive paths are changed. The saved helper targets the normal `immich-local-backup` container name.

```bash
ilb_notify_stage=$(mktemp -d /tmp/ilb-notify.XXXXXX) &&
curl --fail --location --proto '=https' --tlsv1.2 \
  https://raw.githubusercontent.com/cozened/immich-local-backup/v0.1.0-beta.4/packaging/unraid-test.sh \
  -o "$ilb_notify_stage/unraid-test.sh" &&
install -m 600 /boot/config/plugins/immich-local-backup/.unraid-test.paths "$ilb_notify_stage/.unraid-test.paths" &&
bash "$ilb_notify_stage/unraid-test.sh" enable-notifications
```

Then open Settings, select your notification frequency, summary time/day and optional inactivity threshold, and save. From beta.5, new installations default to **Monthly summary** at **09:00** plus a **30-day** no-new-media warning. Existing installations keep their preferences; select these settings manually if desired. Use **Issues only** for no success reports. Keep Unraid's normal/warning/alert delivery categories enabled for the messages you want. You can send a test from Settings and allow five minutes for forwarding; it does not force a calendar summary or prove email receipt. Report counts begin with beta.4; older history is not retroactively counted.

For a new installation without saved bridge paths, follow [the helper setup](UNRAID-TEST.md) to select the existing config/archive folders, then use this updated helper. Do not reinitialize an existing archive. The bridge receives only validated, bounded text as quoted data; it never evaluates report contents or receives API keys.
