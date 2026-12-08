# SPDX-License-Identifier: AGPL-3.0-only
"""Prepare only new root-owned mount folders, then run the app without root."""
import os
import sys
from pathlib import Path


def identifier(name, default):
    value = os.environ.get(name, str(default))
    if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 2147483647:
        raise ValueError(f'{name} must be a positive non-root numeric ID')
    return int(value)


def prepare_mount(path, uid, gid, *, private=True):
    path = Path(path).absolute()
    if str(path) == '/' or path.is_symlink() or path.resolve() != path or not path.is_dir():
        raise ValueError('Mount dedicated configuration and archive directories before starting')
    info = path.stat()
    if info.st_uid == uid:
        return  # Existing data is never traversed, chowned or chmodded.
    if info.st_uid != 0:
        raise ValueError('A mount belongs to another user; set PUID to its owner or select a new empty folder')
    if any(path.iterdir()):
        raise ValueError('A root-owned mount contains data; refusing to change existing ownership')
    if private:
        path.chmod(0o700)  # Configuration stays private; archive keeps selected permissions.
    os.chown(path, uid, gid)


def main():
    os.umask(0o077)
    if os.geteuid() == 0:
        try:
            uid, gid = identifier('PUID', 1000), identifier('PGID', 1000)
            config = Path(os.environ.get('ILB_CONFIG', '/config')).absolute()
            archive = Path(os.environ.get('ILB_BACKUP_ROOT', '/backups')).absolute()
            if config == archive or config in archive.parents or archive in config.parents:
                raise ValueError('Configuration and archive mounts must be separate, non-nested folders')
            prepare_mount(config, uid, gid)
            prepare_mount(archive, uid, gid, private=False)
            os.setgroups([])
            os.setgid(gid)
            os.setuid(uid)
        except (OSError, ValueError) as exc:
            # No environment values, credentials, or arbitrary file contents in errors.
            print('Startup permissions failed. Use empty dedicated folders or matching PUID/PGID; existing data was not changed.', file=sys.stderr)
            return 1
    os.execvp(sys.executable, [sys.executable, '-m', 'ilb', *(sys.argv[1:] or ['serve'])])


if __name__ == '__main__':
    sys.exit(main())
