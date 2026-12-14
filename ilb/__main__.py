# SPDX-License-Identifier: AGPL-3.0-only
import argparse
import contextlib
import getpass
import json
import os
import signal
import sys
import threading
import uuid
from pathlib import Path

from .notify import send
from . import reporting
from .labels import label_exists, validate_label
from .runner import database, load_config, lock, run, serve_schedule
from .storage import BackupError, atomic_json, private_text, safe_path
from .web import make_server
from .setup import dashboard_credentials, saved_credentials


def secret_file(path, value):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(value + "\n")


def initialize(directory, backup_root):
    directory, backup_root = Path(directory), Path(backup_root).absolute()
    if not backup_root.is_dir():
        raise BackupError("Create/mount the backup destination before initialization")
    safe_path(backup_root, ".immich-local-backup")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if (directory / "settings.json").exists():
        raise BackupError("Configuration already exists; refusing to overwrite it")
    if (backup_root / ".immich-local-backup").exists():
        raise BackupError("Storage already initialized; recover the existing configuration")
    url = input("Immich URL (for example, https://x.pixelunion.eu): ").strip()
    from .api import Client
    Client(url, "validation-only")
    names = input("Account labels (comma-separated, for example John Doe): ").strip()
    accounts = []
    keys = directory / "keys"
    keys.mkdir(exist_ok=True, mode=0o700)
    for name in names.split(","):
        name = name.strip()
        validate_label(name)
        if label_exists(accounts, name):
            raise BackupError("Use unique account labels, regardless of letter case")
        value = getpass.getpass(f"API key for {name} (hidden): ").strip()
        if not value or "\n" in value or "\r" in value:
            raise BackupError("Invalid API key")
        secret_file(keys / f"{name}.key", value)
        accounts.append({"name": name, "url": url, "key_file": f"keys/{name}.key"})
    username, _ = dashboard_credentials(directory)
    destination_id = str(uuid.uuid4())
    secret_file(backup_root / ".immich-local-backup", destination_id)
    atomic_json(directory / "settings.json", {
        **reporting.INITIAL_SETTINGS, "format": 1, "accounts": accounts, "backup_root": str(backup_root),
        "destination_id": destination_id, "daily_at": "03:00", "timezone": "Atlantic/Reykjavik",
        "minimum_free_bytes": 2 * 1024**3, "job_timeout_hours": 48, "email": {"enabled": False}})
    print(f"Initialized. Dashboard username: {username}. Use the password command to display the saved login locally.")
    print("Email alerts are disabled until configured. Run a manual backup before scheduling.")


def add_account(directory):
    directory = Path(directory)
    with lock(directory):
        config = load_config(directory)
        name = input("New account label: ").strip()
        validate_label(name)
        if label_exists(config["accounts"], name):
            raise BackupError("Use a new unique account label, regardless of letter case")
        default = config["accounts"][0]["url"] if config['accounts'] else ''
        prompt = f"Immich URL [{default}]: " if default else 'Immich URL (for example, https://x.pixelunion.eu): '
        url = input(prompt).strip() or default
        from .api import Client
        Client(url, "validation-only")
        value = getpass.getpass(f"API key for {name} (hidden): ").strip()
        if not value or "\n" in value or "\r" in value:
            raise BackupError("Invalid API key")
        target = safe_path(directory, f"keys/{name}.key")
        secret_file(target, value)
        try:
            config["accounts"].append({"name": name, "url": url, "key_file": f"keys/{name}.key"})
            atomic_json(directory / "settings.json", config)
        except BaseException:
            # A directory fsync can fail after replace succeeded. Never delete a
            # key already referenced by the committed configuration.
            try:
                committed = json.loads((directory / "settings.json").read_text())
                if not any(a.get("key_file") == f"keys/{name}.key" for a in committed["accounts"]):
                    target.unlink()
            except (OSError, ValueError, KeyError):
                pass
            raise
    print(f"Added {name}. Its library will be included in the next backup; no remote requests sent.")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="Verified local archives of remote Immich originals")
    parser.add_argument("--config", default=os.environ.get("ILB_CONFIG", "/config"))
    parser.add_argument("--engine", default=os.environ.get("ILB_ENGINE", "/usr/local/bin/immich-archiver"))
    parser.add_argument("command", choices=["init", "run", "serve", "status", "password", "test-email", "add-account", "enable-unraid", "enable-unraid-v2", "unraid-events", "unraid-ack", "unraid-message", "notification-migration-status"])
    parser.add_argument("--backup-root", default=os.environ.get("ILB_BACKUP_ROOT", "/backups"))
    parser.add_argument("notification_id", nargs="?")
    args = parser.parse_args()
    if (args.command in {"unraid-ack", "unraid-message"}) != (args.notification_id is not None):
        parser.error("Only unraid-ack and unraid-message require a notification ID")
    if args.command not in {"serve", "init"}:
        for name in ("ILB_SETUP_PASSWORD", "ILB_ADMIN_USERNAME", "ILB_ADMIN_PASSWORD"):
            os.environ.pop(name, None)
    stop = threading.Event()

    def shutdown(*_):
        stop.set()
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        if args.command == "init":
            initialize(args.config, args.backup_root)
        elif args.command == "add-account":
            add_account(args.config)
        elif args.command == "password":
            username, password = saved_credentials(args.config)
            print("Dashboard username:", username)
            print("Dashboard password (keep private):")
            print(password)
        elif args.command in {"enable-unraid", "enable-unraid-v2"}:
            with lock(args.config):
                config = load_config(args.config)
                config.setdefault("unraid", {}).update(enabled=True, bridge_version=2 if args.command == "enable-unraid-v2" else 1)
                reporting.validate(config)
                atomic_json(Path(args.config) / "settings.json", config)
            print("Unraid notifications enabled. Install/schedule the host bridge and test delivery.")
        elif args.command == "notification-migration-status":
            from .email_settings import migration_ready
            ready = migration_ready(args.config)
            print('ready' if ready else 'blocked: configure, test and activate container email; wait for pending notifications to drain')
            return 0 if ready else 1
        elif args.command == "unraid-events":
            from .unraid import pending
            for ident, event in pending(args.config) if load_config(args.config).get("unraid", {}).get("enabled") else []:
                print(ident + " " + event["kind"])
        elif args.command == "unraid-message":
            from .unraid import encoded_message
            print(encoded_message(args.config, args.notification_id))
        elif args.command == "unraid-ack":
            from .unraid import acknowledge
            run_id = acknowledge(args.config, args.notification_id)
            if run_id:
                with contextlib.closing(database(args.config)) as db:
                    db.execute("UPDATE runs SET notification=? WHERE id=?", ("handed to Unraid (email receipt not confirmed)", run_id))
                    db.commit()
        elif args.command == "run":
            success = run(args.config, args.engine)
            from .email_queue import drain
            try:
                drain(args.config)
            except Exception:
                print('Email worker failed; the backup result is unchanged. Check email settings and configuration storage.', file=sys.stderr)
            return 0 if success else 1
        elif args.command == "test-email":
            result = send(load_config(args.config), args.config, "test notification", "This is a test; no backup was performed.", kind="test")
            print(result)
            return 0 if result == "sent" or result.startswith(("queued for Unraid", "queued for email")) else 1
        elif args.command == "status":
            progress = Path(args.config) / "progress.json"
            if progress.exists():
                print(json.dumps({"last_progress": json.loads(progress.read_text())}))
            with contextlib.closing(database(args.config)) as db:
                for row in db.execute("SELECT started, finished, status, summary, notification FROM runs ORDER BY started DESC LIMIT 10"):
                    print(json.dumps(row))
        elif args.command == "serve":
            if (Path(args.config) / "settings.json").exists():
                load_config(args.config)
            def initial_login(username, password):
                print("First-start dashboard default login:", flush=True)
                print("Username:", username, flush=True)
                print("Default password:", password, flush=True)
                print("You can change this shared default through Admin username/password in Docker or Unraid settings.", flush=True)
            username, token = dashboard_credentials(args.config, on_default=initial_login)
            cookie_secure = os.environ.get('ILB_COOKIE_SECURE', 'false')
            if cookie_secure not in ('true', 'false'):
                raise BackupError('ILB_COOKIE_SECURE must be true or false')
            server = make_server(args.config, token, ("0.0.0.0", 8080), args.engine, backup_root=args.backup_root, username=username, secure_cookies=cookie_secure == 'true')
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            from .email_queue import serve as serve_email
            email_thread = threading.Thread(target=serve_email, args=(args.config, stop), daemon=True)
            email_thread.start()
            print("Dashboard listening on port 8080; scheduling follows saved settings", flush=True)
            try:
                serve_schedule(args.config, args.engine, stop)
            finally:
                stop.set()
                server.shutdown()
                server.stop_backup()
                server.server_close()
                email_thread.join(timeout=2)
    except KeyboardInterrupt:
        print("Stopped; interrupted backups will be visible in history.", flush=True)
        return 130
    except BackupError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception:
        print("Startup failed; check local configuration, permissions and mounted storage.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
