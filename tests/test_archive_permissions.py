# SPDX-License-Identifier: AGPL-3.0-only
import errno
import os
import stat
import struct
import tempfile
import unittest
from pathlib import Path

from ilb.runner import archive_account
from ilb.storage import archive_directory, atomic_json
from tests.test_mvp import FakeImmich


def default_acl(path):
    # Linux POSIX ACL: a named reader plus a group mask wider than the parent mode.
    entries = [(1, 7, 0xffffffff), (2, 4, os.getuid()), (4, 4, 0xffffffff), (16, 7, 0xffffffff), (32, 0, 0xffffffff)]
    value = struct.pack('<I', 2) + b''.join(struct.pack('<HHI', *entry) for entry in entries)
    try:
        os.setxattr(path, 'system.posix_acl_default', value)
    except OSError as exc:
        if exc.errno in (errno.ENOTSUP, errno.EOPNOTSUPP):
            raise unittest.SkipTest('Filesystem does not support POSIX default ACLs') from exc
        raise
    return os.getxattr(path, 'system.posix_acl_default')


class ArchivePermissionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.previous_umask = os.umask(0o077)

    def tearDown(self):
        os.umask(self.previous_umask)
        self.temp.cleanup()

    def test_archive_children_follow_parent_but_existing_modes_and_secrets_stay_private(self):
        for mode in (0o700, 0o750, 0o770, 0o775, 0o777):
            with self.subTest(mode=oct(mode)):
                parent = self.root / str(mode)
                parent.mkdir()
                parent.chmod(mode)
                child = parent / 'year' / 'month'
                archive_directory(child)
                self.assertEqual(stat.S_IMODE(child.stat().st_mode), mode)
                atomic_json(child / 'photo.json', {'photo': 'metadata'}, archive=True)
                atomic_json(child / 'private-settings.json', {'key': 'synthetic-private'})
                self.assertEqual(stat.S_IMODE((child / 'photo.json').stat().st_mode), mode & 0o666)
                self.assertEqual(stat.S_IMODE((child / 'private-settings.json').stat().st_mode), 0o600)
                child.chmod(0o700)
                archive_directory(child)
                self.assertEqual(stat.S_IMODE(child.stat().st_mode), 0o700)
        self.assertEqual(os.umask(0o077), 0o077)

    def test_default_acl_is_inherited_instead_of_replaced_by_parent_mode(self):
        self.root.chmod(0o750)
        acl = default_acl(self.root)
        child = self.root / 'account'
        archive_directory(child)
        self.assertEqual(stat.S_IMODE(child.stat().st_mode), 0o770)
        self.assertEqual(os.getxattr(child, 'system.posix_acl_default'), acl)
        atomic_json(child / 'photo.json', {}, archive=True)
        self.assertEqual(stat.S_IMODE((child / 'photo.json').stat().st_mode), 0o660)
        self.assertIn(struct.pack('<HHI', 2, 4, os.getuid()), os.getxattr(child / 'photo.json', 'system.posix_acl_access'))
        atomic_json(child / 'secret.json', {'key': 'private'})
        self.assertEqual(stat.S_IMODE((child / 'secret.json').stat().st_mode), 0o600)

    @unittest.skipUnless(os.environ.get('ILB_TEST_ENGINE'), 'Run against the actual bundled engine')
    def test_actual_downloads_sidecars_and_new_directories_inherit_destination_access(self):
        with FakeImmich() as source:
            for mode in (0o700, 0o750, 0o770, 0o775, 0o777):
                with self.subTest(mode=oct(mode)):
                    self.backup(source, mode)

    @unittest.skipUnless(os.environ.get('ILB_TEST_ENGINE'), 'Run against the actual bundled engine')
    def test_actual_engine_preserves_default_acl_for_downloads_and_sidecars(self):
        with FakeImmich() as source:
            self.backup(source, 0o750, acl=True)

    def backup(self, source, mode, acl=False):
        base = self.root / (str(mode) + ('-acl' if acl else ''))
        base.mkdir()
        config, archive = base / 'config', base / 'archive'
        config.mkdir(mode=0o700)
        archive.mkdir()
        archive.chmod(mode)
        if acl:
            default_acl(archive)
        (archive / '.immich-local-backup').write_text('marker')
        (config / 'key').write_text('synthetic-private-key')
        (config / 'key').chmod(0o600)
        account = {'name': 'John Doe', 'url': source.url, 'key_file': 'key'}
        settings = {'backup_root': str(archive), 'destination_id': 'marker', 'minimum_free_bytes': 0}
        result = archive_account(settings, config, account, os.environ['ILB_TEST_ENGINE'], 'permissions')
        self.assertEqual(result['status'], 'verified')
        expected = 0o770 if acl else mode
        for path in (archive / 'John Doe', archive / 'John Doe/2020', archive / 'John Doe/2020/2020-01'):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), expected, str(path))
        files = list((archive / 'John Doe/2020/2020-01').iterdir())
        self.assertEqual(len(files), 6)
        for path in files:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), expected & 0o666, str(path))
            if acl:
                self.assertIn(struct.pack('<HHI', 2, 4, os.getuid()), os.getxattr(path, 'system.posix_acl_access'))
        self.assertEqual(stat.S_IMODE((archive / 'John Doe/.ilb').stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((archive / 'John Doe/.ilb/latest.json').stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((config / 'key').stat().st_mode), 0o600)
        self.assertEqual(os.umask(0o077), 0o077)
