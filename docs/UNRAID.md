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

For a separate test alongside an existing installation, use a different container name, different empty config/archive folders and another web port. Never run two containers against the same folders.

## Move an existing pilot to the registry image

Wait for the current backup to finish and disable its schedule temporarily. In **Docker → immich-local-backup → Edit**:

1. Change **Repository** to `ghcr.io/cozened/immich-local-backup:beta`.
2. Keep the existing configuration/archive paths, port, user, extra parameters and environment settings. Leave blank login fields blank to retain the saved login.
3. Apply, then open WebUI. Confirm accounts and history remain, start a manual backup and check it reaches Verified. Re-enable the schedule afterward.

There is no need to initialize again, move media, or create another container. Existing originals, keys, history and manifests stay in the same bind-mounted folders. Once using the registry image, use Unraid's normal Docker update action.

The user confirmed that switching the existing Unraid pilot to the registry image preserved history and completed a Verified backup with its success notification. The user also confirmed a separate fresh installation through the Unraid Docker UI completed a Verified backup. Retain your old image and settings until your own supervised upgrade check passes.

## Application icon

The template and Community Apps profile use the project's 256×256 PNG logo. The SVG remains the editable source; Unraid uses the PNG for compatibility.

For an existing container that still shows a question mark, wait until no backup is active, then open **Docker → immich-local-backup → Edit**, switch to **Advanced View**, and set **Icon URL** to:

```text
https://raw.githubusercontent.com/cozened/immich-local-backup/main/packaging/icon.png
```

Click **Apply** and refresh the Docker page. This uses the normal Unraid container settings, without host helpers or custom files. No new application image is required just to change the icon. New installations use this URL automatically through the template.

## Notifications and updates

From beta.6, configure Resend or SMTP in **Settings → Email delivery**, send its setup test, confirm receipt and activate. Delivery and retries run inside the container; new users need no host helper or cron entries. The private pilot used a now-retired host integration. Its [one-time cleanup](EMAIL.md#remove-an-existing-unraid-host-helper) is only for that installation; do not install a notification helper.

The `:beta` tag receives subsequent tested beta releases. Apply updates when no backup is active. The app has no Docker socket and does not update itself. For fixed-version deployment, use a versioned tag such as `:0.1.0-beta.3` instead. Preserve both configuration and archives before upgrades. Use the WebUI on a trusted LAN or through an HTTPS reverse proxy.

See [native runtime and release details](RELEASING.md), [dashboard instructions](GUI.md), and [validation results](VALIDATION.md).
