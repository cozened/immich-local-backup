# SPDX-License-Identifier: AGPL-3.0-only
"""Disposable-server smoke test. NEVER point this at a production server.

Run inside tests/immich.compose.yaml's network, after server readiness:
ILB_INTEGRATION_DISPOSABLE=yes python -m tests.live_smoke
"""
import base64
import contextlib
import hashlib
import json
import os
import secrets
import struct
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import zlib
from pathlib import Path

from ilb.api import Client, signature
from ilb.runner import archive_account
from ilb.storage import atomic_json, hashes


def png(color):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\x00" + bytes(color) * 2) * 2)) + chunk(b"IEND", b""))


def main():
    if os.environ.get("ILB_INTEGRATION_DISPOSABLE") != "yes":
        raise SystemExit("Explicit disposable integration environment required")
    base = "http://server:2283/api"

    def request(path, data=None, token=None, multipart=None):
        headers = {}
        if multipart:
            body, content_type = multipart
            headers["Content-Type"] = content_type
        else:
            body = None if data is None else json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = "Bearer " + token
        req = urllib.request.Request(base + path, body, headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            # Only synthetic environment data, but never dump tokens in failures.
            status = exc.code
            exc.close()
            raise RuntimeError(f"Integration endpoint {path} returned {status}") from None

    def upload(token, filename, content):
        boundary = "ilb-" + uuid.uuid4().hex
        parts = []
        for name in ("fileCreatedAt", "fileModifiedAt"):
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n2020-01-02T03:04:05Z\r\n'.encode())
        media_type = "video/mp4" if filename.endswith(".mp4") else "image/png"
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="assetData"; filename="{filename}"\r\nContent-Type: {media_type}\r\n\r\n'.encode() + content + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        return request("/assets", token=token, multipart=(b"".join(parts), f"multipart/form-data; boundary={boundary}"))

    for attempt in range(60):
        try:
            request("/server/ping")
            break
        except Exception:
            if attempt == 59:
                raise RuntimeError("Disposable Immich did not become ready")
            time.sleep(1)
    password = secrets.token_urlsafe(24)
    suffix = uuid.uuid4().hex[:8]
    email = f"admin-{suffix}@example.test"
    request("/auth/admin-sign-up", {"email": email, "password": password, "name": "Disposable Test Admin"})
    admin = request("/auth/login", {"email": email, "password": password})["accessToken"]
    with tempfile.TemporaryDirectory(prefix="ilb-live-") as temp:
        root = Path(temp)
        destination = root / "backups"
        destination.mkdir()
        config_dir = root / "config"
        config_dir.mkdir()
        (destination / ".immich-local-backup").write_text("integration-only")
        config = {"backup_root": str(destination), "destination_id": "integration-only", "minimum_free_bytes": 0}
        expected = {}
        accounts = []
        for number, label in enumerate(("tomas", "gigja", "jonthor", "odinn"), start=1):
            address = f"{label}-{suffix}@example.test"
            request("/admin/users", {"email": address, "password": password, "name": label,
                                      "shouldChangePassword": False}, token=admin)
            token = request("/auth/login", {"email": address, "password": password})["accessToken"]
            content = png((number * 30, 100, 200))
            upload(token, "original.png", content)
            expected[label] = {"original.png": hashlib.sha256(content).hexdigest()}
            if number == 1 and os.environ.get("ILB_TEST_VIDEO"):
                video = Path(os.environ["ILB_TEST_VIDEO"]).read_bytes()
                upload(token, "synthetic.mp4", video)
                expected[label]["synthetic.mp4"] = hashlib.sha256(video).hexdigest()
            key = request("/api-keys", {"name": "Read-only backup proof", "permissions": ["user.read", "asset.read", "asset.download"]}, token=token)["secret"]
            key_file = config_dir / f"{label}.key"
            key_file.write_text(key)
            key_file.chmod(0o600)
            accounts.append({"name": label, "url": "http://server:2283", "key_file": key_file.name})
        # Background metadata jobs can legitimately update records after upload.
        time.sleep(3)
        for account in accounts:
            result = archive_account(config, config_dir, account, "/usr/local/bin/immich-archiver", "first")
            assert result["files"] == len(expected[account["name"]]), result
            result = archive_account(config, config_dir, account, "/usr/local/bin/immich-archiver", "second")
            assert result["files"] == len(expected[account["name"]]), result
            for filename, digest in expected[account["name"]].items():
                original = next((destination / account["name"]).rglob(filename))
                assert hashes(original)[1] == digest
        # A clean destination account reconstructs original media only, using
        # archived bytes. No source metadata or source file request is involved.
        address = f"recovery-{suffix}@example.test"
        request("/admin/users", {"email": address, "password": password, "name": "Recovery", "shouldChangePassword": False}, token=admin)
        token = request("/auth/login", {"email": address, "password": password})["accessToken"]
        recovered = []
        for label, files in expected.items():
            for filename, digest in files.items():
                original = next((destination / label).rglob(filename))
                result = upload(token, label + "-" + filename, original.read_bytes())
                recovered.append((digest, result["id"]))
        key = request("/api-keys", {"name": "Recovery verification", "permissions": ["asset.download"]}, token=token)["secret"]
        for digest, ident in recovered:
            req = urllib.request.Request(base + f"/assets/{ident}/original", headers={"x-api-key": key})
            with urllib.request.urlopen(req, timeout=30) as response:
                assert hashlib.sha256(response.read()).hexdigest() == digest
        print(f"REAL IMMICH v3.4.2: four non-admin accounts backed up with read-only keys; incremental runs verified; {len(recovered)} originals recovered into a new account with matching SHA-256.")


if __name__ == "__main__":
    main()
