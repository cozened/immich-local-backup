# SPDX-License-Identifier: AGPL-3.0-only
"""One-time retirement tests, isolated root container, no host Docker socket."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

FAKE_DOCKER = r'''#!/usr/bin/env python3
import json,os,sys
args=sys.argv[1:]
with open(os.environ['FAKE_DOCKER_LOG'],'a') as out: out.write(json.dumps(args)+'\n')
assert args==['exec','immich-local-backup','python','-m','ilb.entrypoint','notification-migration-status']
status=os.environ.get('FAKE_MIGRATION_STATUS','blocked')
print(status)
sys.exit(0 if status=='ready' else 1)
'''

UNRAID_UPDATE_CRON = r'''#!/bin/bash
cron_files() {
  cat /boot/config/plugins/dynamix/*.cron 2>/dev/null
  for plugin in /var/log/plugins/*.plg; do
    plugin=${plugin##*/}
    cat /boot/config/plugins/${plugin%.*}/*.cron 2>/dev/null
  done
}
ENTRIES=$(cron_files)
if [[ "$ENTRIES" ]]; then
  echo "$ENTRIES"|crontab -c /etc/cron.d -
else
  crontab -c /etc/cron.d -d
fi
'''


@unittest.skipUnless(os.environ.get('ILB_TEST_INSTALLER') == 'yes', 'Run cleanup checks in the disposable root container')
class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(os.geteuid(), 0)
        self.temp = tempfile.TemporaryDirectory(prefix='ilb-retirement-')
        self.root = Path(self.temp.name)
        self.bundle = self.root/'bundle'
        self.bundle.mkdir()
        shutil.copy(Path(__file__).resolve().parents[1]/'packaging/unraid-cleanup.sh', self.bundle)
        self.env = dict(os.environ)
        fakebin = self.root / "bin"
        fakebin.mkdir()
        docker = fakebin / "docker"
        docker.write_text(FAKE_DOCKER)
        docker.chmod(0o755)
        self.env["PATH"] = str(fakebin) + ":" + self.env["PATH"]
        self.env["FAKE_DOCKER_LOG"] = str(self.root / "docker.log")
        # Real Unraid has registered plugins. With none, the shell's unmatched
        # *.plg glob would accidentally turn into a wildcard over all folders.
        base_plugin = Path('/var/log/plugins/ilb-test-base.plg')
        base_plugin.parent.mkdir(parents=True, exist_ok=True)
        base_plugin.touch()
        self.addCleanup(base_plugin.unlink, missing_ok=True)
        base_config = Path('/boot/config/plugins/ilb-test-base')
        base_config.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, base_config, ignore_errors=True)
        self.bridge = Path('/boot/config/plugins/immich-local-backup')
        shutil.rmtree(self.bridge, ignore_errors=True)
        self.cron = Path('/boot/config/plugins/dynamix/immich-local-backup.cron')
        self.cron.parent.mkdir(parents=True, exist_ok=True)
        self.cron.unlink(missing_ok=True)
        self.generated_cron = Path('/etc/cron.d/root')
        self.generated_cron.parent.mkdir(parents=True, exist_ok=True)
        self.generated_cron.unlink(missing_ok=True)
        crontab = fakebin / 'crontab'
        crontab.write_text('#!/usr/bin/env python3\nimport os,pathlib,sys\np=pathlib.Path("/etc/cron.d/root")\nassert sys.argv[1:3]==["-c","/etc/cron.d"]\nif sys.argv[-1]=="-d": p.unlink(missing_ok=True)\nelse:\n text=sys.stdin.read()\n if os.environ.get("FAKE_CRON_SKIP")!="yes": p.write_text(text)\n')
        crontab.chmod(0o755)
        update = Path('/usr/local/sbin/update_cron')
        update.parent.mkdir(parents=True, exist_ok=True)
        update.write_text(UNRAID_UPDATE_CRON)
        update.chmod(0o755)

    def tearDown(self):
        shutil.rmtree(self.bridge, ignore_errors=True)
        self.cron.unlink(missing_ok=True)
        self.generated_cron.unlink(missing_ok=True)
        self.temp.cleanup()

    def cleanup_command(self, apply=False):
        return subprocess.run(['bash', str(self.bundle / 'unraid-cleanup.sh'), *(['--apply'] if apply else [])], text=True, capture_output=True, env=self.env, timeout=15)

    def prepare_cleanup(self):
        config, archive = self.root/'config', self.root/'archive'
        config.mkdir(); archive.mkdir()
        (config/'settings.json').write_text('{"accounts": []}')
        (archive/'.immich-local-backup').write_text('marker')
        self.bridge.mkdir(parents=True)
        (self.bridge/'unraid-test.sh').write_text('# Local/private Unraid pilot installer.\nNAME=immich-local-backup\n')
        (self.bridge/'.unraid-test.paths').write_text('CONFIG_DIR='+str(config)+'\nBACKUP_DIR='+str(archive)+'\n')
        self.cron.write_text('*/5 * * * * /bin/bash /boot/config/plugins/immich-local-backup/unraid-test.sh notifications 2>&1 | /usr/bin/logger -t immich-local-backup-notify\n')
        return config, archive

    def test_cleanup_blocks_until_email_migration_is_ready_and_preview_keeps_files(self):
        self.prepare_cleanup()
        original = self.cron.read_bytes()
        result = self.cleanup_command(True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.cron.read_bytes(), original)
        self.assertTrue((self.bridge/'unraid-test.sh').exists())
        self.env['FAKE_MIGRATION_STATUS'] = 'ready'
        result = self.cleanup_command()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Preview only', result.stdout)
        self.assertEqual(self.cron.read_bytes(), original)

    def test_cleanup_removes_only_known_bridge_files_and_is_idempotent(self):
        config, archive = self.prepare_cleanup()
        settings = (config/'settings.json').read_bytes()
        marker = (archive/'.immich-local-backup').read_bytes()
        other = self.cron.parent/'ilb-test-other.cron'
        other.write_text('1 2 * * * /bin/true # unrelated\n')
        self.addCleanup(other.unlink, missing_ok=True)
        self.env['FAKE_MIGRATION_STATUS'] = 'ready'
        result = self.cleanup_command(True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.bridge.exists())
        self.assertFalse(self.cron.exists())
        self.assertIn('unrelated', self.generated_cron.read_text())
        self.assertEqual((config/'settings.json').read_bytes(), settings)
        self.assertEqual((archive/'.immich-local-backup').read_bytes(), marker)
        self.assertEqual(self.cleanup_command(True).returncode, 0)
        commands = [json.loads(s) for s in (self.root/'docker.log').read_text().splitlines()]
        self.assertFalse(any(c[0] in ('rm','stop') for c in commands))

    def test_cleanup_refuses_unknown_files_or_modified_cron(self):
        self.prepare_cleanup()
        self.env['FAKE_MIGRATION_STATUS'] = 'ready'
        unknown = self.bridge/'custom-file'
        unknown.write_text('preserve')
        self.assertNotEqual(self.cleanup_command(True).returncode, 0)
        self.assertEqual(unknown.read_text(), 'preserve')
        unknown.unlink()
        with self.cron.open('a') as out: out.write('0 1 * * * /bin/true\n')
        self.assertNotEqual(self.cleanup_command(True).returncode, 0)
        self.assertTrue((self.bridge/'unraid-test.sh').exists())
        self.assertIn('/bin/true', self.cron.read_text())

    def test_cleanup_rolls_back_cron_when_refresh_fails(self):
        self.prepare_cleanup()
        self.env['FAKE_MIGRATION_STATUS'] = 'ready'
        original = self.cron.read_bytes()
        Path('/usr/local/sbin/update_cron').write_text('#!/bin/bash\nexit 1\n')
        result = self.cleanup_command(True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.cron.read_bytes(), original)
        self.assertTrue((self.bridge/'unraid-test.sh').exists())

