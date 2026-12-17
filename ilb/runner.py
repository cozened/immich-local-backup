# SPDX-License-Identifier: AGPL-3.0-only
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import time
import uuid
from pathlib import Path

from .api import Client, signature
from .labels import valid_label
from .schedule import due, validate_schedule
from .progress import Progress, local_counts
from .control import CURRENT, Controller, BackupStopped, checkpoint
from .notify import send
from . import recovery, reporting
from .storage import BackupError, SourceChanged, archive_directory, atomic_json, private_text, safe_path, verify_archive, reconcile_incomplete


SOURCE_RETRY_DELAYS = (60, 300)


def utcnow():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def load_config(directory):
    config = json.loads((Path(directory) / "settings.json").read_text())
    accounts = config["accounts"]
    if not isinstance(accounts, list):
        raise BackupError("Accounts must be a list")
    ids = [a["name"] for a in accounts]
    if not all(valid_label(n) for n in ids) or len(ids) != len({n.casefold() for n in ids}):
        raise BackupError("Account labels must be valid folder names and unique regardless of letter case")
    for account in accounts:
        safe_path(directory, account["key_file"])
        Client(account["url"], "validation-only")
    validate_schedule(config)
    return config


def database(directory):
    db = sqlite3.connect(Path(directory) / "history.sqlite", timeout=10)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, started TEXT, finished TEXT, status TEXT, summary TEXT, notification TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS recoveries (run_id TEXT PRIMARY KEY, details TEXT NOT NULL, attempted_at TEXT, queued_at TEXT)")
    db.commit()
    return db


def lock(directory):
    handle = open(Path(directory) / "run.lock", "a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise BackupError("Another backup is running") from None
    return handle


def check_destination(config):
    root = Path(config.get("backup_root", "/backups")).absolute()
    safe_path(root, ".immich-local-backup")
    marker = root / ".immich-local-backup"
    if not marker.is_file() or marker.read_text().strip() != config["destination_id"]:
        raise BackupError("Backup destination missing or wrong; mount the initialized storage")
    if shutil.disk_usage(root).free < config.get("minimum_free_bytes", 2 * 1024**3):
        raise BackupError("Backup destination has insufficient free space")
    return root


def run_engine(engine, account, key, destination, timeout, progress=None, interval=30):
    env = {k: v for k, v in os.environ.items() if not k.startswith("IMMICH_")}
    env.update(IMMICH_API_KEY=key, IMMICH_URL=account["url"], IMMICH_DIR=str(destination))
    # stdout may contain filenames or arbitrary server messages. Do not persist it
    # until there is a structured redacted event protocol from the engine.
    process = subprocess.Popen([engine, "--concurrency", "2", "--retries", "3", "--refresh-sidecars"],
                               env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                               umask=0o777 ^ (Path(destination).stat().st_mode & 0o777))
    try:
        deadline = time.monotonic() + timeout
        next_report = time.monotonic() + interval
        while True:
            current = CURRENT.get()
            if current:
                paused_at = time.monotonic()
                current.checkpoint(
                    on_pause=lambda: os.killpg(process.pid, signal.SIGSTOP) if process.poll() is None else None,
                    on_resume=lambda: os.killpg(process.pid, signal.SIGCONT) if process.poll() is None else None, force=True)
                deadline += time.monotonic() - paused_at
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(engine, timeout)
            try:
                code = process.wait(timeout=min(0.5, remaining, max(0.01, next_report - time.monotonic()) if progress else 0.5))
                break
            except subprocess.TimeoutExpired:
                if progress and time.monotonic() >= next_report:
                    progress.update("downloading", **local_counts(destination))
                    next_report = time.monotonic() + interval
    except BaseException:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGCONT)
            os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        raise
    if code:
        raise BackupError(f"Archiver failed (exit {code}); no verified run committed")


def archive_account(config, config_dir, account, engine, run_id):
    progress = Progress(config_dir, run_id, account["name"])
    if CURRENT.get():
        CURRENT.get().progress = progress
    checkpoint()
    progress.update("checking destination and account")
    root = check_destination(config)
    name = account["name"]
    destination = safe_path(root, name)
    archive_directory(destination)
    key = private_text(safe_path(config_dir, account["key_file"]))
    client = Client(account["url"], key)
    identity = client.identity()
    internal = safe_path(destination, ".ilb")
    internal.mkdir(exist_ok=True, mode=0o700)
    identity_file = safe_path(internal, "identity.json")
    source = {"server": client.base, "user_id": identity}
    if identity_file.exists():
        if json.loads(identity_file.read_text()) != source:
            raise BackupError("API key/server identity changed; use a separate account folder")
    else:
        # Refuse taking over an existing archive without identity/provenance.
        if any(p.name != ".ilb" for p in destination.iterdir()):
            raise BackupError("Unmanaged archive exists; choose a new destination")
        atomic_json(identity_file, source)
    latest = safe_path(internal, "latest.json")
    previous = json.loads(latest.read_text()) if latest.exists() else None
    progress.update("checking incomplete files")
    recovery = reconcile_incomplete(destination, previous)
    if previous:
        # Detect damage before the downloader skips files or overwrites sidecars.
        progress.update("verifying existing originals")
        verify_archive(destination, {}, previous, lambda n, b: progress.update(
            "verifying existing originals", force=False, checked_files=n, checked_bytes=b))
    progress.update("listing remote library")
    before = client.inventory(lambda page, count: progress.update(
        "listing remote library", page=page, listed_assets=count), owner_id=identity)
    prior_ids = {r["id"] for r in (previous or {"files": {}})["files"].values()}
    required = sum(max(0, (item.get("exifInfo") or {}).get("fileSizeInByte", 0) or 0)
                   for ident, item in before.items() if ident not in prior_ids)
    if shutil.disk_usage(root).free < required + config.get("minimum_free_bytes", 2 * 1024**3):
        raise BackupError("Not enough free space for the listed new originals plus reserve")
    # Ensure directory tree contains no symlinks even on a first/incomplete run.
    for directory, dirs, files in os.walk(destination):
        for entry in dirs + files:
            if (Path(directory) / entry).is_symlink():
                raise BackupError("Symlink found in archive")
    progress.update("downloading", listed_assets=len(before), **local_counts(destination))
    run_engine(engine, account, key, destination, config.get("job_timeout_hours", 48) * 3600, progress)
    progress.update("checking remote library after download")
    after = client.inventory(lambda page, count: progress.update(
        "checking remote library after download", page=page, listed_assets=count), owner_id=identity)
    if signature(before) != signature(after):
        raise SourceChanged("Source changed during backup; files retained, retry needed for a verified run")
    progress.update("verifying archive checksums")
    manifest = verify_archive(destination, after, previous, lambda n, b: progress.update(
        "verifying archive checksums", force=False, checked_files=n, checked_bytes=b))
    manifest.update(account=name, source=source, run=run_id, verified_at=utcnow())
    path = safe_path(internal, f"manifests/{run_id}.json")
    atomic_json(path, manifest)
    atomic_json(latest, manifest)
    progress.update("verified", verified_files=manifest["verified_files"], verified_bytes=manifest["verified_bytes"])
    added = {r["id"]: r for r in manifest["files"].values() if r["id"] not in prior_ids}
    return {"account": name, "status": "verified", "files": manifest["verified_files"],
            "added_files": len(added), "added_bytes": sum(r["bytes"] for r in added.values()),
            "bytes": manifest["verified_bytes"], "current_assets": manifest["current_assets"], **recovery}


def wait_source_retry(seconds):
    """Wait cooperatively; paused time does not consume the retry delay."""
    remaining = seconds
    while remaining > 0:
        checkpoint()
        started = time.monotonic()
        time.sleep(min(0.25, remaining))
        remaining -= max(0, time.monotonic() - started)
    checkpoint()


def archive_with_retries(config, config_dir, account, engine, run_id):
    maximum = len(SOURCE_RETRY_DELAYS) + 1
    for attempt in range(1, maximum + 1):
        checkpoint()
        try:
            result = archive_account(config, config_dir, account, engine, run_id)
            if attempt > 1:
                result['source_retries'] = attempt - 1
            return result
        except SourceChanged:
            if attempt == maximum:
                raise SourceChanged(f'Source kept changing after {maximum} attempts; files retained. '
                                    'Automatic retries exhausted; retry later or let the next scheduled backup try again.') from None
            delay = SOURCE_RETRY_DELAYS[attempt - 1]
            progress = Progress(config_dir, run_id, account['name'])
            current = CURRENT.get()
            if current:
                current.progress = progress
            progress.update('source changed; retrying automatically', retry_attempt=attempt + 1,
                            max_attempts=maximum, retry_delay_seconds=delay)
            wait_source_retry(delay)


def run(config_dir, engine, acquired_lock=None):
    config_dir = Path(config_dir)
    with acquired_lock or lock(config_dir), contextlib.closing(database(config_dir)) as db:
        config = load_config(config_dir)
        accounts = [a for a in config["accounts"] if a.get("enabled", True)]
        if not accounts:
            raise BackupError("No enabled accounts; enable an account before starting a backup")
        # An acquired global lock proves old 'running' entries have no active writer.
        db.execute("UPDATE runs SET status='interrupted', finished=? WHERE status='running'", (utcnow(),))
        run_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]
        db.execute("INSERT INTO runs VALUES (?, ?, NULL, 'running', '[]', 'pending')", (run_id, utcnow()))
        db.commit()
        results = []
        interrupted = stopped = False
        controller = Controller(config_dir, run_id)
        context_token = CURRENT.set(controller)
        try:
            for account in accounts:
                try:
                    result = archive_with_retries(config, config_dir, account, engine, run_id)
                except BackupStopped:
                    raise
                except BackupError as exc:
                    Progress(config_dir, run_id, account["name"]).update("failed")
                    result = {"account": account["name"], "status": "failed", "error": str(exc)}
                except Exception:
                    # Do not log unrestricted engine/URL/filesystem exceptions containing secrets.
                    Progress(config_dir, run_id, account["name"]).update("failed")
                    result = {"account": account["name"], "status": "failed",
                              "error": "Backup failed; check configuration, storage and server connectivity"}
                results.append(result)
                db.execute("UPDATE runs SET summary=? WHERE id=?", (json.dumps(results), run_id))
                db.commit()
        except BackupStopped:
            stopped = True
            if controller.progress:
                controller.progress.update("stopped")
        except BaseException:
            interrupted = True
            raise
        finally:
            CURRENT.reset(context_token)
            status = "stopped" if stopped else ("interrupted" if interrupted else ("verified" if all(r["status"] == "verified" for r in results) else "failed"))
            controller.write(status)
            db.execute("UPDATE runs SET status=?, finished=?, summary=? WHERE id=?",
                       (status, utcnow(), json.dumps(results), run_id))
            recovered = status == 'verified' and reporting.enabled(config) and recovery.record(db, config, run_id)
            if recovered:
                db.execute('UPDATE runs SET notification=? WHERE id=?', ('pending recovery email', run_id))
            db.commit()
            if status != "verified":
                notification = send(config, config_dir, f"backup {status}",
                                    f"Run {run_id}\n" + json.dumps(results, indent=2), kind=status, run_id=run_id)
            elif recovered:
                notification = 'pending recovery email'
            elif reporting.enabled(config) and reporting.mode(config) == "every_success":
                notification = send(config, config_dir, "backup verified", "Archive verification passed.",
                                    kind="verified", run_id=run_id)
            else:
                notification = "not needed"
            if not recovered:
                db.execute("UPDATE runs SET notification=? WHERE id=?", (notification, run_id))
                db.commit()
        print(json.dumps({"run": run_id, "status": status, "accounts": results, "notification": notification}))
    reporting_tick(config_dir)
    return status == "verified"


def recover_interrupted(config_dir):
    try:
        handle = lock(config_dir)
    except BackupError:
        return  # A manual backup is still active in another process.
    with handle, contextlib.closing(database(config_dir)) as db:
        rows = db.execute("SELECT id FROM runs WHERE status='running'").fetchall()
        if not rows:
            return
        db.execute("UPDATE runs SET status='interrupted', finished=? WHERE status='running'", (utcnow(),))
        db.commit()
        notification = send(load_config(config_dir), config_dir, "interrupted backup detected",
                            "The service restarted with unfinished runs. No verified success was recorded. Run a manual backup after checking storage.", kind="interrupted")
        for row in rows:
            db.execute("UPDATE runs SET notification=? WHERE id=?", (notification, row[0]))
        db.commit()


def serve_schedule(config_dir, engine, stop):
    recover_interrupted(config_dir)
    while not stop.is_set():
        if not (Path(config_dir) / "settings.json").exists():
            stop.wait(1)
            continue
        try:
            config = load_config(config_dir)
            with contextlib.closing(database(config_dir)) as db:
                row = db.execute("SELECT started FROM runs ORDER BY started DESC LIMIT 1").fetchone()
            if config.get("schedule_enabled", True) and any(a.get("enabled", True) for a in config["accounts"]) and due(config, dt.datetime.now(dt.timezone.utc), row[0] if row else None):
                run(config_dir, engine)
        except BackupError as exc:
            print(json.dumps({"scheduler_error": str(exc)}), flush=True)
        except Exception:
            print('{"scheduler_error":"Configuration or scheduler failure; inspect local setup"}', flush=True)
        reporting_tick(config_dir)
        stop.wait(30)


def reporting_tick(config_dir):
    try:
        reporting.tick(config_dir)
    except Exception:
        # Reporting must never change the result of media verification.
        print('{"notification_error":"Backup notification reporting failed; inspect email settings and configuration storage"}', flush=True)
