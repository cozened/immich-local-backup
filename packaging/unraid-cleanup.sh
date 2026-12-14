#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-only
# One-time retirement of Immich Local Backup's legacy host notification bridge.
set -euo pipefail
umask 077
apply=false
case "${1:-}" in
    '') ;;
    --apply) apply=true ;;
    *) echo 'Usage: bash unraid-cleanup.sh [--apply]' >&2; exit 1 ;;
esac
fail() { echo "Error: $*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || fail 'Run in the Unraid terminal as root.'
[[ -x /usr/local/sbin/update_cron ]] || fail 'Unraid update_cron is unavailable.'
command -v docker >/dev/null || fail 'Docker is unavailable.'
bridge=/boot/config/plugins/immich-local-backup
cron=/boot/config/plugins/dynamix/immich-local-backup.cron
entry='*/5 * * * * /bin/bash /boot/config/plugins/immich-local-backup/unraid-test.sh notifications 2>&1 | /usr/bin/logger -t immich-local-backup-notify'
exec 9>/var/run/immich-local-backup-notify.lock
flock -n 9 || fail 'The legacy notification bridge is running; retry after it finishes.'
ready=$(docker exec immich-local-backup python -m ilb.entrypoint notification-migration-status) || fail 'Update the container, configure/test/activate email in Settings, and wait for its pending queue to drain first.'
[[ "$ready" == ready ]] || fail 'Container email migration is not ready.'
[[ ! -L "$bridge" && ! -L "$cron" ]] || fail 'Refusing symbolic links.'
if [[ -d "$bridge" ]]; then
    while IFS= read -r -d '' path; do
        case "${path##*/}" in
            unraid-test.sh|.unraid-test.paths|notifications.cron) [[ -f "$path" && ! -L "$path" ]] || fail 'Unexpected helper file type.' ;;
            *) fail 'Unknown files are present in the helper folder; nothing was removed.' ;;
        esac
    done < <(find "$bridge" -mindepth 1 -maxdepth 1 -print0)
fi
for path in "$cron" "$bridge/notifications.cron"; do
    [[ ! -e "$path" || ( ! -L "$path" && "$(cat -- "$path")" == "$entry" ) ]] || fail 'A cron file contains unexpected content; nothing was removed.'
done
if [[ -f "$bridge/unraid-test.sh" ]]; then
    grep -Fq '# Local/private Unraid pilot installer.' "$bridge/unraid-test.sh" &&
    grep -Fxq 'NAME=immich-local-backup' "$bridge/unraid-test.sh" || fail 'The helper script is not recognized; nothing was removed.'
fi
echo 'Container email was tested and activated; legacy and direct email queues are empty.'
echo "Retire: $cron, $bridge/notifications.cron, $bridge/unraid-test.sh, $bridge/.unraid-test.paths"
if [[ "$apply" != true ]]; then
    echo 'Preview only. Run again with --apply to remove these known host integration files.'
    exit 0
fi
backup=$(mktemp -d /tmp/immich-local-backup-retired.XXXXXX)
for path in "$cron" "$bridge/notifications.cron" "$bridge/unraid-test.sh" "$bridge/.unraid-test.paths"; do
    [[ ! -e "$path" ]] || cp -p -- "$path" "$backup/$( [[ "$path" == "$cron" ]] && echo dynamix.cron || basename -- "$path")"
done
restore_cron() {
    [[ ! -f "$backup/dynamix.cron" ]] || cp -p -- "$backup/dynamix.cron" "$cron"
    [[ ! -f "$backup/notifications.cron" ]] || cp -p -- "$backup/notifications.cron" "$bridge/notifications.cron"
    /usr/local/sbin/update_cron || true
}
rm -f -- "$cron" "$bridge/notifications.cron"
if ! /usr/local/sbin/update_cron; then
    restore_cron
    fail 'Cron refresh failed; saved cron entries were restored. Helper files remain.'
fi
if [[ -f /etc/cron.d/root ]] && grep -Fq '/boot/config/plugins/immich-local-backup/' /etc/cron.d/root; then
    restore_cron
    fail 'Another cron source still references the helper. Helper files remain.'
fi
rm -f -- "$bridge/unraid-test.sh" "$bridge/.unraid-test.paths"
[[ ! -d "$bridge" ]] || rmdir -- "$bridge"
echo "Legacy notification helper and cron entries removed. Temporary recovery copy: $backup (lost on reboot)."
echo 'Container, Unraid Docker template, accounts, configuration, backup schedules and archives were not modified.'
