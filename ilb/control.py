# SPDX-License-Identifier: AGPL-3.0-only
"""Cooperative, run-scoped controls shared by CLI and service containers."""
import contextvars
import datetime as dt
import json
import time
from pathlib import Path

CURRENT = contextvars.ContextVar("backup_control", default=None)


class BackupStopped(Exception):
    pass


def timestamp():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def job_state(directory):
    from .storage import safe_path
    path = safe_path(directory, "job.json")
    return json.loads(path.read_text()) if path.exists() else None


def request(directory, run_id, action):
    from .storage import BackupError, atomic_json, safe_path
    if action not in ("pause", "resume", "stop"):
        raise BackupError("Unknown backup control")
    state = job_state(directory)
    if not state or state["run"] != run_id or state["state"] not in ("running", "paused"):
        raise BackupError("This run is no longer active; refresh the page")
    atomic_json(safe_path(directory, "control.json"), {"run": run_id, "action": action})


def checkpoint():
    current = CURRENT.get()
    if current:
        current.checkpoint()


class Controller:
    def __init__(self, directory, run_id):
        self.directory, self.run_id = Path(directory), run_id
        self.progress = None
        self.last = 0
        self.state = "running"
        self.write("running")

    def write(self, state):
        from .storage import atomic_json, safe_path
        self.state = state
        atomic_json(safe_path(self.directory, "job.json"), {
            "run": self.run_id, "state": state, "updated_at": timestamp()})

    def action(self):
        from .storage import safe_path
        path = safe_path(self.directory, "control.json")
        if not path.exists():
            return "resume"
        value = json.loads(path.read_text())
        return value.get("action") if value.get("run") == self.run_id else "resume"

    def checkpoint(self, on_pause=None, on_resume=None, force=False):
        now = time.monotonic()
        if not force and now - self.last < 0.25:
            return
        self.last = now
        action = self.action()
        if action == "stop":
            raise BackupStopped()
        if action != "pause":
            return
        saved = dict(self.progress.value) if self.progress else None
        if on_pause:
            on_pause()
        try:
            self.write("paused")
            if self.progress:
                self.progress.update("paused", previous_stage=saved.get("stage", "working"))
            while True:
                time.sleep(0.25)
                action = self.action()
                if action == "stop":
                    raise BackupStopped()
                if action != "pause":
                    break
        finally:
            # A suspended downloader must be continued before termination.
            if on_resume:
                on_resume()
        self.write("running")
        if self.progress and saved:
            self.progress.update(saved.pop("stage", "working"), **{
                k: v for k, v in saved.items() if k not in ("run", "account", "updated_at")})
