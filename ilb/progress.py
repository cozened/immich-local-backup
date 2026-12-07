# SPDX-License-Identifier: AGPL-3.0-only
"""Secret-free progress events. File counters describe local bytes, not verification."""
import datetime as dt
import json
import os
import time
from pathlib import Path

from .storage import atomic_json, safe_path


class Progress:
    def __init__(self, config_dir, run_id, account):
        self.path = safe_path(config_dir, "progress.json")
        self.value = {"run": run_id, "account": account}
        self.last = 0

    def update(self, stage, force=True, **counts):
        now = time.monotonic()
        if not force and now - self.last < 10:
            return
        self.last = now
        self.value = {"run": self.value["run"], "account": self.value["account"],
                      "stage": stage, "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(), **counts}
        # Progress is observational: a reporting failure must not mask backup results.
        try:
            atomic_json(self.path, self.value)
        except OSError:
            pass
        print(json.dumps({"progress": self.value}), flush=True)


def local_counts(root):
    files = size = partials = partial_size = 0
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d != ".ilb" and not (Path(directory) / d).is_symlink()]
        for name in names:
            path = Path(directory) / name
            if name.endswith(".json") or path.is_symlink():
                continue
            try:
                length = path.stat().st_size
            except FileNotFoundError:  # downloader may rename a partial concurrently
                continue
            if name.endswith(".part"):
                partials += 1
                partial_size += length
            else:
                files += 1
                size += length
    return {"local_files": files, "local_bytes": size, "partial_files": partials,
            "partial_bytes": partial_size}
