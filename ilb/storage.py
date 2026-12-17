# SPDX-License-Identifier: AGPL-3.0-only
import base64
import errno
import hashlib
import json
import os
import stat
import tempfile
import uuid
from pathlib import Path
from .control import checkpoint


class BackupError(Exception):
    pass


class SourceChanged(BackupError):
    """A changing library prevented a consistent inventory; safe to retry."""


def safe_path(root, relative):
    root = Path(root).absolute()
    relative = Path(relative)
    if relative.is_absolute() or ".." in relative.parts:
        raise BackupError("Unsafe archive path")
    result = root / relative
    # Private local filesystems are required; concurrent hostile filesystem writers
    # are outside this prototype's support boundary.
    current = root
    if root.is_symlink() or root.resolve() != root:
        raise BackupError("Archive root must not contain symlinks")
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise BackupError("Symlinks are not allowed in archive paths")
    if not result.resolve().is_relative_to(root.resolve()):
        raise BackupError("Archive path escapes its destination")
    return result


def has_default_acl(path):
    try:
        return bool(os.getxattr(path, 'system.posix_acl_default'))
    except OSError as exc:
        if exc.errno in (errno.ENODATA, errno.ENOTSUP, errno.EOPNOTSUPP):
            return False
        raise


def archive_directory(path):
    """Create archive folders with their parent's access, retaining default ACLs."""
    path = Path(path)
    if path.is_symlink():
        raise BackupError('Symlinks are not allowed in archive paths')
    if path.is_dir():
        return
    archive_directory(path.parent)
    try:
        path.mkdir(mode=0o777)
    except FileExistsError:
        if not path.is_dir() or path.is_symlink():
            raise BackupError('Archive folder is not a directory') from None
        return
    # A default ACL is inherited by the kernel and takes precedence over umask.
    # Otherwise copy parent access explicitly, without changing the process umask.
    if not has_default_acl(path.parent):
        path.chmod((path.parent.stat().st_mode & 0o777) | (path.stat().st_mode & stat.S_ISGID))


def atomic_json(path, value, *, archive=False):
    path = Path(path)
    if archive:
        archive_directory(path.parent)
        temp = path.parent / ('.write-' + uuid.uuid4().hex)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666)
    else:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temp = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            if archive and not has_default_acl(path.parent):
                os.fchmod(stream.fileno(), path.parent.stat().st_mode & 0o666)
            json.dump(value, stream, ensure_ascii=True, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def private_text(path):
    path = Path(path)
    if path.is_symlink():
        raise BackupError("Secret files must not be symlinks")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise BackupError("Secret files must be regular files with mode 600")
    value = path.read_text().strip()
    if not value or "\n" in value or "\r" in value:
        raise BackupError("Empty or multiline secret")
    return value


def hashes(path):
    sha1, sha256 = hashlib.sha1(), hashlib.sha256()
    size = 0
    with Path(path).open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            checkpoint()
            sha1.update(chunk)
            sha256.update(chunk)
            size += len(chunk)
    return base64.b64encode(sha1.digest()).decode(), sha256.hexdigest(), size


def reconcile_incomplete(root, previous=None):
    """Preserve orphan files from a crash; rebuild missing sidecars from verified history."""
    root = Path(root)
    prior_files = (previous or {"files": {}})["files"]
    repairs = 0
    quarantined = 0
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d != ".ilb"]
        for name in files:
            checkpoint()
            if name.endswith((".json", ".part")):
                continue
            path = safe_path(root, (Path(directory) / name).relative_to(root))
            sidecar = safe_path(root, path.relative_to(root).as_posix() + ".json")
            if sidecar.exists():
                continue
            relative = path.relative_to(root).as_posix()
            old = prior_files.get(relative)
            if old:
                if hashes(path)[1] != old["sha256"]:
                    raise BackupError("Missing sidecar and corrupted original; manual recovery required")
                atomic_json(sidecar, old["metadata"], archive=True)
                repairs += 1
            else:
                quarantine = safe_path(root, ".ilb/quarantine")
                quarantine.mkdir(parents=True, exist_ok=True, mode=0o700)
                target = quarantine / (uuid.uuid4().hex + "-" + name)
                os.replace(path, target)
                quarantined += 1
    return {"sidecars_recovered": repairs, "orphan_files_preserved": quarantined}


def verify_archive(root, inventory, previous=None, progress=None):
    """Verify original bytes, including previously archived remote-deleted media."""
    root = Path(root)
    records = {}
    checked = checked_bytes = 0
    found = set()
    previous = previous or {"files": {}}
    for relative, old in previous["files"].items():
        checkpoint()
        path = safe_path(root, relative)
        if not path.is_file():
            raise BackupError(f"Previously archived original is missing: {relative}")
        sha1, sha256, size = hashes(path)
        checked += 1
        checked_bytes += size
        if progress:
            progress(checked, checked_bytes)
        if sha256 != old["sha256"]:
            raise BackupError(f"Previously archived original is corrupt: {relative}")
        records[relative] = old
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d != ".ilb"]
        for dirname in dirs:
            if (Path(directory) / dirname).is_symlink():
                raise BackupError("Symlink directory found in archive")
        for name in files:
            checkpoint()
            if not name.endswith(".json"):
                continue
            sidecar = Path(directory) / name
            safe_path(root, sidecar.relative_to(root))
            try:
                metadata = json.loads(sidecar.read_text())
                asset_id, checksum = metadata["id"], metadata["checksum"]
                if len(base64.b64decode(checksum, validate=True)) != 20:
                    raise ValueError("Invalid checksum")
            except (ValueError, KeyError, TypeError, OSError):
                raise BackupError("Invalid or unreadable archive sidecar") from None
            original = sidecar.with_name(name[:-5])
            relative = original.relative_to(root).as_posix()
            original = safe_path(root, relative)
            if not original.is_file():
                raise BackupError(f"Missing original for sidecar: {relative}")
            sha1, sha256, size = hashes(original)
            checked += 1
            checked_bytes += size
            if progress:
                progress(checked, checked_bytes)
            if sha1 != checksum:
                raise BackupError(f"Original checksum mismatch: {relative}")
            if asset_id in inventory and inventory[asset_id]["checksum"] != checksum:
                raise BackupError("Source checksum differs from exported metadata")
            if asset_id in inventory:
                found.add(asset_id)
            records[relative] = {"id": asset_id, "sha1": sha1, "sha256": sha256,
                                 "bytes": size, "metadata": metadata}
    missing = set(inventory) - found
    if missing:
        raise BackupError(f"Incomplete archive: {len(missing)} listed originals missing")
    archived_ids = {item["id"] for item in records.values()}
    for item in inventory.values():
        linked = item.get("livePhotoVideoId")
        if linked and linked not in archived_ids:
            raise BackupError("Live Photo motion component missing")
    # An orphan original must never be silently claimed as verified.
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d != ".ilb"]
        for name in files:
            checkpoint()
            path = Path(directory) / name
            if name.endswith((".json", ".part")):
                continue
            if path.relative_to(root).as_posix() not in records:
                raise BackupError("Untracked file found in archive; manual inspection required")
    return {"format": 1, "files": records, "current_assets": len(inventory),
            "verified_files": len(records), "verified_bytes": sum(r["bytes"] for r in records.values())}
