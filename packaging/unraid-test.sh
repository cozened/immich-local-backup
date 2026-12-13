#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-only
# Local/private Unraid pilot installer. Never downloads an image or handles API keys itself.
set -euo pipefail
umask 077

BUNDLE_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
IMAGE=immich-local-backup:unraid-test-20261208-r17
NAME=immich-local-backup
SETTINGS="$BUNDLE_DIR/.unraid-test.paths"
CONFIG_DIR=/mnt/user/appdata/immich-local-backup
BACKUP_DIR=/mnt/user/backups/immich-local-backup
WEB_PORT=8097
COOKIE_SECURE=false

die() { echo "Error: $*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || die "Run this from the Unraid terminal as root."
command -v docker >/dev/null || die "Docker is unavailable; enable Docker in Unraid first."

# Parse data, not shell code. Never source files writable by the container.
if [[ -f "$SETTINGS" ]]; then
    while IFS='=' read -r setting value; do
        case "$setting" in
            CONFIG_DIR) CONFIG_DIR=$value ;;
            BACKUP_DIR) BACKUP_DIR=$value ;;
            WEB_PORT) WEB_PORT=$value ;;
        esac
    done < "$SETTINGS"
fi

validate() {
    for path in "$CONFIG_DIR" "$BACKUP_DIR"; do
        [[ "$path" == /* && "$path" != *$'\n'* && "$path" != *$'\r'* && "$path" != *,* ]] || die "Use absolute paths without commas or newlines."
    done
    CONFIG_DIR=$(readlink -m -- "$CONFIG_DIR")
    BACKUP_DIR=$(readlink -m -- "$BACKUP_DIR")
    for path in "$CONFIG_DIR" "$BACKUP_DIR"; do
        case "$path" in /|/boot|/mnt|/mnt/user|/mnt/user/appdata|/mnt/user/backups) die "Select a dedicated application subfolder, not $path." ;; esac
    done
    [[ "$CONFIG_DIR" != "$BACKUP_DIR" && "$CONFIG_DIR/" != "$BACKUP_DIR/"* && "$BACKUP_DIR/" != "$CONFIG_DIR/"* ]] || die "Configuration and archive folders must be separate and not nested."
    [[ "$WEB_PORT" =~ ^[0-9]{1,5}$ ]] && ((10#$WEB_PORT >= 1024 && 10#$WEB_PORT <= 65535)) || die "Port must be between 1024 and 65535."
}

common_flags() {
    FLAGS=(--pull=never --user 99:100 --read-only --cap-drop=ALL
        --security-opt=no-new-privileges:true --init --stop-timeout=90
        --tmpfs /tmp:rw,size=64m,mode=1777
        --mount "type=bind,src=$CONFIG_DIR,dst=/config"
        --mount "type=bind,src=$BACKUP_DIR,dst=/backups")
}

prompt_value() {
    local variable=$1 label=$2 entered
    # Keep the editable line empty: pasting a full path must replace the default,
    # rather than append to a prefilled Readline buffer. Enter accepts the default.
    read -r -e -p "$label [${!variable}]: " entered
    printf -v "$variable" '%s' "${entered:-${!variable}}"
}

require_ready() {
    validate
    [[ -f "$CONFIG_DIR/settings.json" && -f "$BACKUP_DIR/.immich-local-backup" ]] || die "Run setup first."
    local service_image
    service_image=$(docker inspect --format '{{.Config.Image}}' "$NAME" 2>/dev/null || true)
    [[ -z "$service_image" ]] || IMAGE=$service_image
    docker image inspect "$IMAGE" >/dev/null 2>&1 || die "Image missing; load the test bundle or pull the configured image first."
    common_flags
}

create_archive_folder() {
    local path=$1 parent permissions
    [[ ! -L "$path" ]] || die "Archive folders must not be symlinks."
    [[ ! -d "$path" ]] || return 0
    parent=$(dirname -- "$path")
    create_archive_folder "$parent"
    permissions=$(stat -c '%a' -- "$parent")
    # The subshell leaves the helper/config umask private. Default ACLs are
    # inherited by mkdir; plain POSIX folders follow their parent's mode.
    (umask "$(printf '%03o' "$((0777 & ~(8#$permissions)))")"; mkdir -- "$path")
    chown 99:100 -- "$path"
}

setup() {
    [[ -d /mnt/user ]] || die "The Unraid array/share path /mnt/user is unavailable. Start the array first."
    [[ $(uname -m) == x86_64 ]] || die "This test image is for x86_64 Unraid."
    [[ -f "$BUNDLE_DIR/image.tar" && -f "$BUNDLE_DIR/SHA256SUMS" ]] || die "Extract the complete test bundle first."
    echo "Checking bundle checksums..."
    (cd "$BUNDLE_DIR" && sha256sum --check --quiet SHA256SUMS) || die "Bundle checksum failed. Copy/extract it again."
    prompt_value CONFIG_DIR "Configuration folder"
    prompt_value BACKUP_DIR "Backup folder"
    prompt_value WEB_PORT "Status page port"
    validate
    docker container inspect "$NAME" >/dev/null 2>&1 && die "Container $NAME already exists. Use start/status, or remove the old container deliberately before setup. Data folders are never removed by this helper."
    for path in "$CONFIG_DIR" "$BACKUP_DIR"; do
        if [[ -d "$path" ]]; then
            # Existing managed installations may be reused, but unknown data never is.
            if [[ -n $(find "$path" -mindepth 1 -maxdepth 1 -print -quit) ]]; then
                if [[ "$path" == "$CONFIG_DIR" ]]; then
                    [[ -f "$path/settings.json" ]] || die "Configuration folder contains other data; select an empty dedicated folder."
                else
                    [[ -f "$path/.immich-local-backup" ]] || die "Backup folder contains other data; select an empty dedicated folder."
                fi
            else
                chown 99:100 -- "$path"
                [[ "$path" != "$CONFIG_DIR" ]] || chmod 700 -- "$path"
            fi
        else
            if [[ "$path" == "$CONFIG_DIR" ]]; then
                mkdir -p -- "$path"
                chown 99:100 -- "$path"
                chmod 700 -- "$path"
            else
                create_archive_folder "$path"
            fi
        fi
    done
    echo "Loading the locally built image (no registry needed)..."
    docker load --input "$BUNDLE_DIR/image.tar"
    common_flags
    # Keys are prompted for inside the application, not read by this shell script.
    if [[ ! -f "$CONFIG_DIR/settings.json" ]]; then
        docker run --rm -it "${FLAGS[@]}" "$IMAGE" init
    fi
    # Check existing/new configuration and permissions without contacting Immich.
    docker run --rm --network none "${FLAGS[@]}" --entrypoint python "$IMAGE" -c \
        'from ilb.runner import load_config,check_destination; from ilb.storage import private_text,safe_path; from ilb.setup import saved_credentials; c=load_config("/config"); check_destination(c); [private_text(safe_path("/config",a["key_file"])) for a in c["accounts"]]; saved_credentials("/config"); print("Configuration, keys and destination validated locally.")'
    printf 'CONFIG_DIR=%s\nBACKUP_DIR=%s\nWEB_PORT=%s\n' "$CONFIG_DIR" "$BACKUP_DIR" "$WEB_PORT" > "$SETTINGS"
    chmod 600 "$SETTINGS"
    render_template
    install -d /boot/config/plugins/dockerMan/templates-user
    [[ ! -e /boot/config/plugins/dockerMan/templates-user/my-immich-local-backup.xml ]] || die "A user template already exists; refusing to overwrite it."
    install -m 600 "$BUNDLE_DIR/.generated-unraid.xml" /boot/config/plugins/dockerMan/templates-user/my-immich-local-backup.xml
    create_container
    echo "Setup complete. The container is STOPPED; no backup or schedule was started."
    echo "First test: bash '$BUNDLE_DIR/unraid-test.sh' run"
    echo "After a successful test: bash '$BUNDLE_DIR/unraid-test.sh' start"
    echo "Email is disabled until you configure SMTP and run test-email."
}


render_template() {
    TEMPLATE_FILE="$BUNDLE_DIR/unraid.xml"
    # Generate exact folder/port settings using XML escaping, not text substitution.
    docker run --rm --network none --env CFG="$CONFIG_DIR" --env DEST="$BACKUP_DIR" --env PORT="$WEB_PORT" --env IMAGE="$IMAGE" --env COOKIE_SECURE="$COOKIE_SECURE" \
        --mount "type=bind,src=$TEMPLATE_FILE,dst=/template.xml,readonly" --entrypoint python "$IMAGE" -c \
        'import os,xml.etree.ElementTree as E; t=E.parse("/template.xml"); r=t.getroot(); r.find("Repository").text=os.environ["IMAGE"]; values={"/config":os.environ["CFG"],"/backups":os.environ["DEST"],"8080":os.environ["PORT"],"ILB_COOKIE_SECURE":os.environ["COOKIE_SECURE"]}; [(setattr(x,"text",values[x.get("Target")]),x.set("Default",values[x.get("Target")])) for x in r.findall("Config") if x.get("Target") in values]; print(E.tostring(r,encoding="unicode"))' > "$BUNDLE_DIR/.generated-unraid.xml"
}

create_container() {
    docker create --name "$NAME" --restart unless-stopped --label "net.unraid.docker.managed=dockerman" \
        --label "net.unraid.docker.webui=http://[IP]:[PORT:8080]/" \
        -p "$WEB_PORT:8080" --env "ILB_COOKIE_SECURE=$COOKIE_SECURE" "${FLAGS[@]}" "$IMAGE" >/dev/null
}

upgrade() {
    validate
    [[ -f "$CONFIG_DIR/settings.json" && -f "$BACKUP_DIR/.immich-local-backup" ]] || die "Copy the old bundle's .unraid-test.paths into this bundle first; existing configuration/destination required."
    (cd "$BUNDLE_DIR" && sha256sum --check --quiet SHA256SUMS) || die "Bundle checksum failed."
    [[ $(docker inspect --format '{{index .Config.Labels "net.unraid.docker.managed"}}' "$NAME") == dockerman ]] || die "Expected managed container not found; refusing to replace."
    old_image=$(docker inspect --format '{{.Config.Image}}' "$NAME")
    [[ "$old_image" == immich-local-backup:* ]] || die "Container uses an unexpected image; refusing to replace."
    # The same flock is shared with container jobs. Hold it throughout replacement.
    [[ -f "$CONFIG_DIR/run.lock" && ! -L "$CONFIG_DIR/run.lock" ]] || die "No existing regular run lock; run/status the old installation first."
    exec 8<>"$CONFIG_DIR/run.lock"
    flock -n 8 || die "A backup is active. Wait for it to finish before upgrading."
    # Preserve the HTTPS-cookie preference without printing other environment values.
    COOKIE_SECURE=$(docker inspect --format '{{range .Config.Env}}{{if eq . "ILB_COOKIE_SECURE=true"}}true{{end}}{{end}}' "$NAME")
    COOKIE_SECURE=${COOKIE_SECURE:-false}
    docker load --input "$BUNDLE_DIR/image.tar"
    common_flags
    docker run --rm --network none "${FLAGS[@]}" --entrypoint python "$IMAGE" -c \
        'from ilb.runner import load_config,check_destination; check_destination(load_config("/config")); print("Existing configuration and destination validated.")'
    render_template
    docker stop --time 90 "$NAME" >/dev/null
    docker rm "$NAME" >/dev/null
    install -m 600 "$BUNDLE_DIR/.generated-unraid.xml" /boot/config/plugins/dockerMan/templates-user/my-immich-local-backup.xml
    create_container
    if [[ -f /boot/config/plugins/immich-local-backup/notifications.cron || -f /boot/config/plugins/dynamix/immich-local-backup.cron ]]; then
        install -m 600 "$BUNDLE_DIR/unraid-test.sh" /boot/config/plugins/immich-local-backup/unraid-test.sh
        install -m 600 "$SETTINGS" /boot/config/plugins/immich-local-backup/.unraid-test.paths
        register_notification_cron
    fi
    echo "Upgrade complete; container STOPPED. Existing originals, keys and history preserved. Run start when ready."
}


install_template() {
    [[ -d /mnt/user ]] || die "Start the Unraid array first."
    (cd "$BUNDLE_DIR" && sha256sum --check --quiet SHA256SUMS) || die "Bundle checksum failed."
    prompt_value CONFIG_DIR "Configuration folder"
    prompt_value BACKUP_DIR "Backup folder"
    prompt_value WEB_PORT "Web page port"
    validate
    docker load --input "$BUNDLE_DIR/image.tar"
    local configured=no
    [[ ! -f "$CONFIG_DIR/settings.json" ]] || configured=yes
    docker run --rm --network none --read-only --env CFG="$CONFIG_DIR" --env DEST="$BACKUP_DIR" --env PORT="$WEB_PORT" --env IMAGE="$IMAGE" --env CONFIGURED="$configured" \
        --mount "type=bind,src=$BUNDLE_DIR/unraid-native.xml,dst=/template.xml,readonly" --entrypoint python "$IMAGE" -c \
        'import os,xml.etree.ElementTree as E; t=E.parse("/template.xml"); r=t.getroot(); r.find("Repository").text=os.environ["IMAGE"]; values={"/config":os.environ["CFG"],"/backups":os.environ["DEST"],"8080":os.environ["PORT"]}; [(setattr(c,"text",values[c.get("Target")]),c.set("Default",values[c.get("Target")])) for c in r.findall("Config") if c.get("Target") in values]; [c.set("Required","false") for c in r.findall("Config") if c.get("Target")=="ILB_SETUP_PASSWORD" and os.environ["CONFIGURED"]=="yes"]; print(E.tostring(r,encoding="unicode"))' > "$BUNDLE_DIR/.generated-native.xml"
    local target=/boot/config/plugins/dockerMan/templates-user/my-immich-local-backup.xml
    install -d "$(dirname "$target")"
    if [[ -f "$target" ]]; then
        cp -- "$target" "$BUNDLE_DIR/previous-user-template.xml"
    fi
    install -m 600 "$BUNDLE_DIR/.generated-native.xml" "$target"
    printf 'CONFIG_DIR=%s\nBACKUP_DIR=%s\nWEB_PORT=%s\n' "$CONFIG_DIR" "$BACKUP_DIR" "$WEB_PORT" > "$SETTINGS"
    chmod 600 "$SETTINGS"
    echo "Template and image installed. No container was stopped, created or started."
    echo "For a new test: Docker > Add Container > Template: immich-local-backup. Set Admin username/password, Apply, then WebUI."
    echo "For an existing installation: preserve both selected paths and use the existing container's Edit page; do not create a second container with the same name."
}

notification_cli() {
    # Follow the actual service image so native Docker updates never leave the bridge pinned to an obsolete build.
    local running image uid gid
    running=$(docker inspect --format '{{.State.Running}}' "$NAME" 2>/dev/null || true)
    if [[ "$running" == true ]]; then
        docker exec "$NAME" python -m ilb.entrypoint "$@"
    else
        image=$(docker inspect --format '{{.Config.Image}}' "$NAME" 2>/dev/null || true)
        [[ -n "$image" ]] || image=$IMAGE
        uid=$(stat -c '%u' "$CONFIG_DIR")
        gid=$(stat -c '%g' "$CONFIG_DIR")
        [[ "$uid" != 0 ]] || die "Notification bridge requires a non-root application configuration owner."
        docker run --rm --network none "${FLAGS[@]}" --user "$uid:$gid" "$image" "$@"
    fi
}

notifications() {
    require_ready
    local notify=/usr/local/emhttp/webGui/scripts/notify
    [[ -x "$notify" ]] || notify=/usr/local/emhttp/plugins/dynamix/scripts/notify
    [[ -x "$notify" ]] || die "Unraid notification script not found."
    exec 9>/var/run/immich-local-backup-notify.lock
    flock -n 9 || exit 0
    local events event_id kind extra severity description encoded invalid subject
    events=$(notification_cli unraid-events) || die "Could not read notification queue."
    while read -r event_id kind extra; do
        [[ -n "$event_id" ]] || continue
        [[ "$event_id" =~ ^[0-9a-f]{32}$ && -z "$extra" ]] || die "Invalid notification queue output."
        subject=$kind
        # Detailed reports use bounded printable data, passed as one quoted argument; never evaluated.
        case "$kind" in
            verified) severity=normal; description="Backup completed and original-file integrity checks passed." ;;
            failed) severity=alert; description="Backup failed. Check Immich Local Backup status for details." ;;
            interrupted) severity=alert; description="An unfinished backup was detected. Check status and rerun after investigation." ;;
            stopped) severity=warning; description="Backup stopped by request. Downloaded originals retained; this run is incomplete." ;;
            test) severity=warning; description="Test notification. No backup was performed. Please confirm your configured delivery channels received it." ;;
            summary|summary_warning|activity)
                case "$kind" in
                    summary) severity=normal; subject="backup summary" ;;
                    summary_warning) severity=warning; subject="backup summary needs attention" ;;
                    activity) severity=warning; subject="no new media warning" ;;
                esac
                encoded=$(notification_cli unraid-message "$event_id") || die "Could not read notification details."
                [[ ${#encoded} -le 8192 && "$encoded" =~ ^[A-Za-z0-9+/]+={0,2}$ ]] || die "Invalid notification encoding."
                description=$(printf '%s' "$encoded" | /usr/bin/base64 --decode) || die "Invalid notification encoding."
                [[ -n "$description" && ${#description} -le 6000 ]] || die "Invalid notification size."
                [[ "$(printf '%s' "$description" | /usr/bin/base64 -w0)" == "$encoded" ]] || die "Invalid notification characters."
                invalid=$(printf '%s' "$description" | LC_ALL=C tr -d '\12\40-\176')
                [[ -z "$invalid" ]] || die "Invalid notification characters."
                ;;
            *) die "Invalid notification kind." ;;
        esac
        "$notify" -e "Immich Local Backup $event_id" -s "Immich Local Backup: $subject" -d "$description" -i "$severity" || die "Unraid notifier failed; event remains queued."
        notification_cli unraid-ack "$event_id"
        echo "Handed $kind notification to Unraid (email receipt not confirmed)."
    done <<< "$events"
}

register_notification_cron() {
    [[ -x /usr/local/sbin/update_cron ]] || die "Unraid update_cron command not found."
    local cron=/boot/config/plugins/dynamix/immich-local-backup.cron staged entry
    # Unraid scans dynamix plus registered .plg folders. This Docker helper is
    # not an installed Unraid plugin, so its own directory is not scanned.
    entry='*/5 * * * * /bin/bash /boot/config/plugins/immich-local-backup/unraid-test.sh notifications 2>&1 | /usr/bin/logger -t immich-local-backup-notify'
    install -d /boot/config/plugins/dynamix
    staged=$(mktemp "$cron.tmp.XXXXXX")
    if ! printf '%s\n' "$entry" > "$staged" || ! mv -- "$staged" "$cron"; then
        rm -f -- "$staged"
        die "Could not save the notification cron entry."
    fi
    rm -f -- /boot/config/plugins/immich-local-backup/notifications.cron
    /usr/local/sbin/update_cron
    grep -Fqx -- "$entry" /etc/cron.d/root || die "Unraid did not register the notification job in /etc/cron.d/root; automatic forwarding is not confirmed."
}

enable_notifications() {
    require_ready
    [[ -x /usr/local/sbin/update_cron ]] || die "Unraid update_cron command not found."
    [[ -x /usr/local/emhttp/webGui/scripts/notify || -x /usr/local/emhttp/plugins/dynamix/scripts/notify ]] || die "Unraid notification script not found."
    local bridge=/boot/config/plugins/immich-local-backup
    install -d "$bridge"
    # Install a small host helper; the Docker image and all secrets stay off the boot drive.
    install -m 600 "$BUNDLE_DIR/unraid-test.sh" "$bridge/unraid-test.sh"
    install -m 600 "$SETTINGS" "$bridge/.unraid-test.paths"
    notification_cli enable-unraid-v2
    register_notification_cron
    echo "Host notification bridge registered in /etc/cron.d/root for every five minutes. Configure Unraid notification categories and run test-notification."
}

case "${1:-help}" in
    setup) setup ;;
    upgrade) upgrade ;;
    enable-notifications) enable_notifications ;;
    notifications) notifications ;;
    install-template) install_template ;;
    test-notification) require_ready; docker run --rm --network none "${FLAGS[@]}" "$IMAGE" test-email; notifications ;;
    add-account) require_ready; docker run --rm -it --network none "${FLAGS[@]}" "$IMAGE" add-account ;;
    run) require_ready; docker run --rm "${FLAGS[@]}" "$IMAGE" run ;;
    status) require_ready; docker run --rm --network none "${FLAGS[@]}" "$IMAGE" status ;;
    test-email) require_ready; docker run --rm "${FLAGS[@]}" "$IMAGE" test-email ;;
    password) require_ready; docker run --rm --network none "${FLAGS[@]}" --entrypoint python "$IMAGE" -c 'from ilb.setup import saved_credentials; u,p=saved_credentials("/config"); print("Dashboard username:",u); print("Dashboard password (keep private):"); print(p)' ;;
    start) require_ready; docker start "$NAME"; echo "Status page: http://YOUR-UNRAID-IP:$WEB_PORT (trusted LAN only; do not forward this port)." ;;
    stop) docker stop --time 90 "$NAME" ;;
    *) echo "Usage: bash unraid-test.sh {setup|upgrade|install-template|run|status|password|start|stop|add-account|enable-notifications|test-notification|notifications|test-email}" ;;
esac
