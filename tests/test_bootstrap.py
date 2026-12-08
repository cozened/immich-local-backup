# SPDX-License-Identifier: AGPL-3.0-only
"""Run only in an explicitly opted-in disposable root container."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

from ilb.entrypoint import identifier, prepare_mount
from unittest.mock import patch


@unittest.skipUnless(os.environ.get('ILB_TEST_BOOTSTRAP') == 'yes', 'Run only inside the dedicated disposable root test container')
class BootstrapTests(unittest.TestCase):
    def test_share_group_can_read_archive_metadata_but_not_dashboard_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            root.chmod(0o755)
            config, archive = root / 'config', root / 'archive'
            config.mkdir()
            archive.mkdir()
            archive.chmod(0o770)
            prepare_mount(config, 99, 100)
            prepare_mount(archive, 99, 100, private=False)
            code = 'from pathlib import Path; from ilb.storage import atomic_json; import sys,os; os.umask(0o077); atomic_json(Path(sys.argv[1])/"photo.json", {"photo":"synthetic-original"}, archive=True); atomic_json(Path(sys.argv[2])/"dashboard-auth.json", {"password":"private"})'
            subprocess.run([sys.executable, '-c', code, str(archive), str(config)], user=99, group=100, extra_groups=[], check=True)
            reader = 'from pathlib import Path; import sys; assert "synthetic-original" in Path(sys.argv[1]).read_text();\ntry: Path(sys.argv[2]).read_text()\nexcept PermissionError: pass\nelse: raise AssertionError("Credentials readable by share user")'
            subprocess.run([sys.executable, '-c', reader, str(archive / 'photo.json'), str(config / 'dashboard-auth.json')], user=1000, group=100, extra_groups=[], check=True)

    def test_only_empty_root_owned_mount_is_changed(self):
        self.assertEqual(os.geteuid(), 0)
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            empty = base / 'empty'
            empty.mkdir()
            prepare_mount(empty, 99, 100)
            self.assertEqual(empty.stat().st_uid, 99)
            self.assertEqual(empty.stat().st_mode & 0o777, 0o700)
            sentinel = empty / 'original.jpg'
            sentinel.write_bytes(b'keep')
            old = sentinel.stat()
            prepare_mount(empty, 99, 100)
            self.assertEqual(sentinel.read_bytes(), b'keep')
            self.assertEqual(sentinel.stat().st_uid, old.st_uid)
            archive = base / 'archive'
            archive.mkdir()
            archive.chmod(0o2770)
            os.chown(archive, 0, 100)
            prepare_mount(archive, 99, 100, private=False)
            self.assertEqual(archive.stat().st_uid, 99)
            self.assertEqual(archive.stat().st_mode & 0o7777, 0o2770)
            unknown = base / 'unknown'
            unknown.mkdir()
            (unknown / 'photo.jpg').write_bytes(b'keep')
            with self.assertRaises(ValueError): prepare_mount(unknown, 99, 100)
            self.assertEqual(unknown.stat().st_uid, 0)
            linked = base / 'linked'
            linked.symlink_to(empty, target_is_directory=True)
            with self.assertRaises(ValueError): prepare_mount(linked, 99, 100)

    def test_invalid_root_uid_and_gid_are_rejected(self):
        for value in ('0', '-1', 'abc', '1000;echo', '2147483648'):
            with patch.dict(os.environ, {'PUID': value}):
                with self.assertRaises(ValueError): identifier('PUID', 1000)

    def test_actual_entrypoint_drops_uid_and_keeps_password_out_of_logs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            root.chmod(0o755)
            config, archive = root / 'config', root / 'archive'
            config.mkdir()
            archive.mkdir()
            env = dict(os.environ, PUID='99', PGID='100', ILB_CONFIG=str(config), ILB_BACKUP_ROOT=str(archive), ILB_SETUP_PASSWORD='private-bootstrap-password')
            process = subprocess.Popen([sys.executable, '-m', 'ilb.entrypoint', '--config', str(config), 'serve', '--backup-root', str(archive)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if (config / 'dashboard-auth.json').exists(): break
                    if process.poll() is not None: break
                    time.sleep(.03)
                self.assertTrue((config / 'dashboard-auth.json').exists())
                status = Path(f'/proc/{process.pid}/status').read_text()
                self.assertIn('Uid:\t99\t99\t99\t99', status)
                self.assertIn('Gid:\t100\t100\t100\t100', status)
                self.assertEqual(config.stat().st_uid, 99)
                self.assertEqual(archive.stat().st_uid, 99)
            finally:
                process.terminate()
                out, err = process.communicate(timeout=7)
            self.assertNotIn('private-bootstrap-password', out + err)
            self.assertEqual((config / 'dashboard-auth.json').stat().st_mode & 0o777, 0o600)
