# SPDX-License-Identifier: AGPL-3.0-only
"""Installer flow tests with a fake Docker CLI, in a disposable root container.

These tests never receive a Docker socket and never run on Unraid's /boot.
"""
import base64
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


FAKE_DOCKER = r'''#!/usr/bin/env python3
import json,os,sys,pathlib,xml.etree.ElementTree as E
args=sys.argv[1:]
with open(os.environ['FAKE_DOCKER_LOG'],'a') as out: out.write(json.dumps(args)+'\n')
if args[:2]==['container','inspect']: sys.exit(1)
if args[0]=='inspect':
 if 'State.Running' in args[2]: print(os.environ.get('FAKE_SERVICE_RUNNING','false'))
 elif 'Labels' in args[2]: print('dockerman')
 elif '.Config.Env' in args[2]: print(os.environ.get('FAKE_COOKIE_SECURE',''))
 else: print('immich-local-backup:old')
 sys.exit(0)
if args[0]=='rm': sys.exit(0)
if args[0]=='load': sys.exit(0)
if args[0]=='create': print('fake-container-id'); sys.exit(0)
if args[0] in ('start','stop'): sys.exit(0)
if args[:2]==['image','inspect']: sys.exit(0)
if args[0]=='exec':
 if args[-1]=='notification-migration-status':
  status=os.environ.get('FAKE_MIGRATION_STATUS','blocked');print(status);sys.exit(0 if status=='ready' else 1)
 if 'unraid-message' in args: print(os.environ.get('FAKE_MESSAGE',''));sys.exit(0)
 if args[-1]=='unraid-events': print(os.environ.get('FAKE_EVENTS',''))
 sys.exit(0)
if args[0]=='run':
 if 'unraid-message' in args: print(os.environ.get('FAKE_MESSAGE',''));sys.exit(0)
 if args[-1]=='unraid-events': print(os.environ.get('FAKE_EVENTS',''));sys.exit(0)
 if 'unraid-ack' in args: sys.exit(0)
 mounts={}
 env={}
 for i,arg in enumerate(args):
  if arg=='--mount':
   values=dict(p.split('=',1) for p in args[i+1].split(',') if '=' in p)
   mounts[values['dst']]=values['src']
  if arg=='--env':
   k,v=args[i+1].split('=',1);env[k]=v
 if args[-1]=='init':
  cfg=pathlib.Path(mounts['/config']); dest=pathlib.Path(mounts['/backups'])
  (cfg/'settings.json').write_text('{}')
  (dest/'.immich-local-backup').write_text('test-marker')
 elif '/template.xml' in mounts:
  t=E.parse(mounts['/template.xml']);r=t.getroot();r.find('Repository').text=env['IMAGE']
  for c in r.findall('Config'):
   key={'/config':'CFG','/backups':'DEST','8080':'PORT','ILB_COOKIE_SECURE':'COOKIE_SECURE'}.get(c.get('Target'))
   if key:
    value=env.get(key,'false');c.text=value;c.set('Default',value)
   if c.get('Target')=='ILB_SETUP_PASSWORD' and env.get('CONFIGURED')=='yes': c.set('Required','false')
  print(E.tostring(r,encoding='unicode'))
 sys.exit(0)
sys.exit(1)
'''

# Same directory selection and crontab invocation as Erebus's update_cron.
# Only crontab itself is substituted; this container has no host cron daemon.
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


@unittest.skipUnless(os.environ.get("ILB_TEST_INSTALLER") == "yes", "Run installer checks inside the dedicated disposable root container")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(os.geteuid(), 0)
        self.temp = tempfile.TemporaryDirectory(prefix="ilb-installer-")
        self.root = Path(self.temp.name)
        self.bundle = self.root / "bundle"
        self.bundle.mkdir()
        for name in ("unraid-test.sh", "unraid.xml", "unraid-native.xml", "unraid-cleanup.sh"):
            source_name = "unraid-pilot.xml.example" if name == "unraid.xml" else name
            shutil.copy(Path(__file__).resolve().parents[1] / "packaging" / source_name, self.bundle / name)
        (self.bundle / "image.tar").write_text("dummy image, fake Docker only")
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
        Path("/mnt/user").mkdir(parents=True, exist_ok=True)
        self.template = Path("/boot/config/plugins/dockerMan/templates-user/my-immich-local-backup.xml")
        if self.template.exists():
            self.template.unlink()
        self.checksums()

    def checksums(self):
        (self.bundle / "SHA256SUMS").write_text("".join(
            hashlib.sha256((self.bundle / n).read_bytes()).hexdigest() + "  " + n + "\n"
            for n in ("image.tar", "unraid-test.sh", "unraid.xml", "unraid-native.xml")))

    def tearDown(self):
        if self.template.exists():
            self.template.unlink()
        shutil.rmtree(self.bridge, ignore_errors=True)
        self.cron.unlink(missing_ok=True)
        self.generated_cron.unlink(missing_ok=True)
        self.temp.cleanup()

    def setup_command(self, config, archive):
        return subprocess.run(["bash", str(self.bundle / "unraid-test.sh"), "setup"],
                              input=f"{config}\n{archive}\n8097\n", text=True,
                              capture_output=True, env=self.env, timeout=15)

    def test_setup_custom_paths_stopped_container_and_template(self):
        self.root.chmod(0o777)
        config = self.root / "private config"
        archive = self.root / "shared parent" / "media & originals"
        result = self.setup_command(config, archive)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("STOPPED", result.stdout)
        commands = [json.loads(s) for s in (self.root / "docker.log").read_text().splitlines()]
        self.assertEqual(sum(c[0] == "create" for c in commands), 1)
        self.assertFalse(any(c[0] == "start" or c[-1] == "serve" for c in commands))
        self.assertTrue((config / "settings.json").exists())
        import xml.etree.ElementTree as E
        template = E.parse(self.template)
        mapped = {c.get("Target"): c.text for c in template.getroot().findall("Config")}
        self.assertEqual(mapped['/backups'], str(archive))
        self.assertEqual(mapped['/config'], str(config))
        self.assertEqual(mapped['8080'], '8097')
        self.assertEqual(config.stat().st_uid, 99)
        self.assertEqual(config.stat().st_mode & 0o777, 0o700)
        self.assertEqual(archive.stat().st_mode & 0o777, 0o777)
        self.assertEqual(archive.parent.stat().st_mode & 0o777, 0o777)

    def test_terminal_pasted_paths_replace_defaults_instead_of_appending(self):
        import pty
        master, slave = pty.openpty()
        config, archive = self.root / 'terminal config', self.root / 'terminal archive'
        process = subprocess.Popen(['bash', str(self.bundle / 'unraid-test.sh'), 'setup'], stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env, text=True)
        os.close(slave)
        try:
            os.write(master, f'{config}\n{archive}\n8097\n'.encode())
            out, err = process.communicate(timeout=15)
            self.assertEqual(process.returncode, 0, out + err)
            self.assertTrue((config / 'settings.json').exists())
            self.assertTrue((archive / '.immich-local-backup').exists())
            import xml.etree.ElementTree as E
            fields = {n.get('Target'): n.text for n in E.parse(self.template).getroot().findall('Config')}
            self.assertEqual(fields['/backups'], str(archive))
            self.assertEqual(fields['/config'], str(config))
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
            os.close(master)

    def test_refuse_unknown_existing_data(self):
        archive = self.root / "existing"
        archive.mkdir()
        sentinel = archive / "family-photo.jpg"
        sentinel.write_bytes(b"keep me")
        result = self.setup_command(self.root / "config", archive)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("contains other data", result.stderr)
        self.assertEqual(sentinel.read_bytes(), b"keep me")

    def test_checksum_failure_precedes_setup(self):
        (self.bundle / "image.tar").write_text("damaged")
        result = self.setup_command(self.root / "config", self.root / "backups")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("checksum failed", result.stderr)
        self.assertFalse((self.root / "docker.log").exists())

    def test_nested_paths_rejected(self):
        result = self.setup_command(self.root / "data", self.root / "data" / "backups")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not nested", result.stderr)

    def ready(self):
        config, archive = self.root / "config", self.root / "archive"
        config.mkdir()
        archive.mkdir()
        (config / "settings.json").write_text('{}')
        (config / "run.lock").touch()
        (archive / ".immich-local-backup").write_text('marker')
        os.chown(config, 99, 100)
        os.chown(archive, 99, 100)
        (self.bundle / ".unraid-test.paths").write_text(f'CONFIG_DIR={config}\nBACKUP_DIR={archive}\nWEB_PORT=8097\n')
        notify = Path('/usr/local/emhttp/webGui/scripts/notify')
        notify.parent.mkdir(parents=True, exist_ok=True)
        notify.write_text('#!/usr/bin/env python3\nimport os,sys,json\nwith open(os.environ["FAKE_NOTIFY_LOG"],"a") as f: f.write(json.dumps(sys.argv[1:])+"\\n")\nsys.exit(int(os.environ.get("FAKE_NOTIFY_FAIL","0")))\n')
        notify.chmod(0o755)
        self.env['FAKE_NOTIFY_LOG'] = str(self.root / 'notify.log')
        update = Path('/usr/local/sbin/update_cron')
        update.parent.mkdir(parents=True, exist_ok=True)
        update.write_text(UNRAID_UPDATE_CRON)
        update.chmod(0o755)
        return config, archive

    def command(self, name):
        return subprocess.run(['bash', str(self.bundle / 'unraid-test.sh'), name], text=True, capture_output=True, env=self.env, timeout=15)

    def cleanup_command(self, apply=False):
        return subprocess.run(['bash', str(self.bundle / 'unraid-cleanup.sh'), *(['--apply'] if apply else [])], text=True, capture_output=True, env=self.env, timeout=15)

    def prepare_cleanup(self):
        config, archive = self.ready()
        result = self.command('enable-notifications')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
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

    def test_enable_bridge_persists_only_helper_paths_and_five_minute_cron(self):
        config, archive = self.ready()
        self.bridge.mkdir(parents=True)
        (self.bridge / 'notifications.cron').write_text('*/5 * * * * /bin/true\n')
        subprocess.run(['/usr/local/sbin/update_cron'], check=True, env=self.env)
        # Reproduce Erebus: an unregistered plugin folder is ignored.
        self.assertFalse(self.generated_cron.exists())
        result = self.command('enable-notifications')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        bridge = Path('/boot/config/plugins/immich-local-backup')
        self.assertEqual((bridge / 'unraid-test.sh').read_bytes(), (self.bundle / 'unraid-test.sh').read_bytes())
        self.assertIn(str(config), (bridge / '.unraid-test.paths').read_text())
        self.assertFalse((bridge / 'notifications.cron').exists())
        self.assertIn('*/5 * * * * /bin/bash', self.cron.read_text())
        self.assertEqual(self.generated_cron.read_text(), self.cron.read_text())
        self.assertIn('registered in /etc/cron.d/root', result.stdout)
        self.assertFalse((bridge / 'image.tar').exists())
        commands = [json.loads(s) for s in (self.root / 'docker.log').read_text().splitlines()]
        self.assertTrue(any(c[-1] == 'enable-unraid-v2' for c in commands))
        # A repeat install updates the same entry rather than duplicating it.
        result = self.command('enable-notifications')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.generated_cron.read_text().count('immich-local-backup/unraid-test.sh'), 1)

    def test_detailed_summary_is_forwarded_as_quoted_bounded_data(self):
        self.ready()
        self.env['FAKE_EVENTS'] = 'd' * 32 + ' summary'
        text = 'Monthly summary.\nJohn Doe: 42 new originals; 0 failed.'
        self.env['FAKE_MESSAGE'] = base64.b64encode(text.encode()).decode()
        result = self.command('notifications')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        args = json.loads((self.root / 'notify.log').read_text().strip())
        self.assertEqual(args[args.index('-d')+1], text)
        self.assertEqual(args[args.index('-i')+1], 'normal')
        commands = [json.loads(s) for s in (self.root / 'docker.log').read_text().splitlines()]
        self.assertTrue(any('unraid-ack' in c for c in commands))

    def test_malformed_detailed_report_remains_queued(self):
        self.ready()
        self.env['FAKE_EVENTS'] = 'd' * 32 + ' activity'
        for raw in [b'unsafe\x1b[31m', b'unsafe\x00text', b'x'*6100]:
            self.env['FAKE_MESSAGE'] = base64.b64encode(raw).decode()
            result = self.command('notifications')
            self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / 'notify.log').exists())
        commands = [json.loads(s) for s in (self.root / 'docker.log').read_text().splitlines()]
        self.assertFalse(any('unraid-ack' in c for c in commands))

    def test_bridge_registration_fails_when_unraid_does_not_load_the_job(self):
        self.ready()
        self.env['FAKE_CRON_SKIP'] = 'yes'
        result = self.command('enable-notifications')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('did not register', result.stderr)
        self.assertNotIn('Host notification bridge registered', result.stdout)

    def test_bridge_registration_preserves_other_unraid_plugin_jobs(self):
        self.ready()
        plugins = Path('/var/log/plugins')
        plugins.mkdir(parents=True, exist_ok=True)
        registered = plugins / 'ilb-test-fixture.plg'
        registered.touch()
        self.addCleanup(registered.unlink, missing_ok=True)
        other = Path('/boot/config/plugins/ilb-test-fixture')
        other.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, other, ignore_errors=True)
        entry = '1 2 * * * /bin/true # unrelated registered plugin\n'
        (other / 'other.cron').write_text(entry)
        result = self.command('enable-notifications')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(entry, self.generated_cron.read_text())
        self.assertEqual((other / 'other.cron').read_text(), entry)

    def test_bridge_dispatches_fixed_messages_and_acknowledges_after_notifier(self):
        self.ready()
        self.env['FAKE_EVENTS'] = 'a' * 32 + ' failed\n' + 'b' * 32 + ' verified\n' + 'c' * 32 + ' stopped'
        result = self.command('notifications')
        self.assertEqual(result.returncode, 0, result.stderr)
        notifications = [json.loads(s) for s in (self.root / 'notify.log').read_text().splitlines()]
        self.assertEqual([n[-1] for n in notifications], ['alert', 'normal', 'warning'])
        commands = [json.loads(s) for s in (self.root / 'docker.log').read_text().splitlines()]
        self.assertEqual(sum('unraid-ack' in c for c in commands), 3)
        self.assertTrue(all('--network' in c and 'none' in c for c in commands if c[0] == 'run'))

    def test_bridge_retains_event_if_notifier_fails(self):
        self.ready()
        self.env['FAKE_EVENTS'] = 'a' * 32 + ' failed'
        self.env['FAKE_NOTIFY_FAIL'] = '1'
        result = self.command('notifications')
        self.assertNotEqual(result.returncode, 0)
        commands = [json.loads(s) for s in (self.root / 'docker.log').read_text().splitlines()]
        self.assertFalse(any('unraid-ack' in c for c in commands))

    def test_bridge_rejects_untrusted_output(self):
        self.ready()
        self.env['FAKE_EVENTS'] = 'a' * 32 + ' $(touch /tmp/ilb-should-not-exist)'
        result = self.command('notifications')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / 'notify.log').exists())
        self.assertFalse(Path('/tmp/ilb-should-not-exist').exists())

    def test_bridge_uses_current_container_after_native_updates(self):
        self.ready()
        self.env['FAKE_SERVICE_RUNNING'] = 'true'
        self.env['FAKE_EVENTS'] = 'a' * 32 + ' verified'
        result = self.command('notifications')
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = [json.loads(s) for s in (self.root / 'docker.log').read_text().splitlines()]
        executions = [c for c in commands if c[0] == 'exec']
        self.assertEqual(len(executions), 2)
        self.assertTrue(all('ilb.entrypoint' in c for c in executions))
        self.assertFalse(any(c[0] == 'run' for c in commands))

    def test_install_native_template_without_changing_container_or_data(self):
        config, archive = self.ready()
        result = subprocess.run(['bash', str(self.bundle / 'unraid-test.sh'), 'install-template'], input=f'{config}\n{archive}\n8097\n', text=True, capture_output=True, env=self.env, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        commands = [json.loads(s) for s in (self.root / 'docker.log').read_text().splitlines()]
        self.assertFalse(any(c[0] in ('create', 'start', 'stop', 'rm') for c in commands))
        import xml.etree.ElementTree as E
        root = E.parse(self.template).getroot()
        configs = {c.get('Target'): c for c in root.findall('Config')}
        self.assertEqual(configs['/backups'].text, str(archive))
        self.assertEqual(configs['ILB_ADMIN_PASSWORD'].get('Required'), 'false')
        self.assertEqual(configs['ILB_ADMIN_PASSWORD'].get('Mask'), 'true')
        self.assertIn('ILB_ADMIN_USERNAME', configs)
        self.assertIn('--cap-add=KILL', root.findtext('ExtraParams'))
        self.assertEqual((config / 'settings.json').read_text(), '{}')

    def test_upgrade_refuses_active_backup_and_preserves_files(self):
        import fcntl
        config, _ = self.ready()
        original = (config / 'settings.json').read_bytes()
        with (config / 'run.lock').open('a') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            result = self.command('upgrade')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('backup is active', result.stderr)
        self.assertEqual((config / 'settings.json').read_bytes(), original)
        commands = [json.loads(s) for s in (self.root / 'docker.log').read_text().splitlines()]
        self.assertFalse(any(c[0] in ('stop', 'rm', 'load') for c in commands))

    def test_upgrade_preserves_data_and_creates_stopped_replacement(self):
        config, archive = self.ready()
        self.env['FAKE_COOKIE_SECURE'] = 'true'
        sentinel = archive / 'family.jpg'
        sentinel.write_bytes(b'keep')
        bridge = Path('/boot/config/plugins/immich-local-backup')
        bridge.mkdir(exist_ok=True, parents=True)
        (bridge / 'notifications.cron').write_text('existing schedule')
        (bridge / 'unraid-test.sh').write_text('old helper')
        result = self.command('upgrade')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sentinel.read_bytes(), b'keep')
        self.assertEqual((bridge / 'unraid-test.sh').read_bytes(), (self.bundle / 'unraid-test.sh').read_bytes())
        self.assertFalse((bridge / 'notifications.cron').exists())
        self.assertEqual(self.generated_cron.read_text(), self.cron.read_text())
        self.assertEqual((config / 'settings.json').read_text(), '{}')
        commands = [json.loads(s) for s in (self.root / 'docker.log').read_text().splitlines()]
        self.assertEqual(sum(c[0] == 'create' for c in commands), 1)
        self.assertIn('ILB_COOKIE_SECURE=true', next(c for c in commands if c[0] == 'create'))
        import xml.etree.ElementTree as E
        fields = {c.get('Target'): c.text for c in E.parse(self.template).getroot().findall('Config')}
        self.assertEqual(fields['ILB_COOKIE_SECURE'], 'true')
        self.assertFalse(any(c[0] == 'start' for c in commands))

    def test_upgrade_refreshes_an_already_migrated_bridge_without_duplicate_jobs(self):
        self.ready()
        self.assertEqual(self.command('enable-notifications').returncode, 0)
        (self.bridge / 'unraid-test.sh').write_text('old helper')
        result = self.command('upgrade')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.bridge / 'unraid-test.sh').read_bytes(), (self.bundle / 'unraid-test.sh').read_bytes())
        self.assertEqual(self.generated_cron.read_text().count('immich-local-backup/unraid-test.sh'), 1)
        self.assertFalse((self.bridge / 'notifications.cron').exists())


if __name__ == "__main__":
    unittest.main()
