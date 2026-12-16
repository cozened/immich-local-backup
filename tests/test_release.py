# SPDX-License-Identifier: AGPL-3.0-only
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
import xml.etree.ElementTree as ET

spec = importlib.util.spec_from_file_location('ilb_release_tools', Path(__file__).resolve().parents[1] / 'packaging/release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseTests(unittest.TestCase):
    def test_github_primary_uses_one_repository_and_ghcr(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'release'
            manifest = release.prepare(output, None, 'ghcr.io/cozened/immich-local-backup', '0.1.0-beta.1', 'cozened')
            self.assertEqual(manifest['source_url'], 'https://github.com/cozened/immich-local-backup')
            source = output / manifest['source_directory']
            self.assertTrue((source / '.github/workflows/build.yml').is_file())
            for retired in ('packaging/unraid-test.sh', 'packaging/make-unraid-bundle.sh', 'packaging/unraid-pilot.xml.example', 'ilb/unraid.py', 'docs/UNRAID-TEST.md'):
                self.assertFalse((source / retired).exists())
            self.assertNotIn('host helper', ET.parse(source / 'packaging/unraid-native.xml').getroot().findtext('Overview'))
            self.assertTrue(ET.parse(source / 'ca_profile.xml').getroot().findtext('Profile'))
            self.assertFalse((output / 'unraid-templates').exists())
            template = ET.parse(source / 'packaging/unraid-native.xml').getroot()
            self.assertEqual(template.findtext('Repository'), 'ghcr.io/cozened/immich-local-backup:beta')
            self.assertEqual(template.findtext('TemplateURL'), 'https://raw.githubusercontent.com/cozened/immich-local-backup/main/packaging/unraid-native.xml')
            icon = 'https://raw.githubusercontent.com/cozened/immich-local-backup/main/packaging/icon.png'
            self.assertEqual(template.findtext('Icon'), icon)
            self.assertEqual(ET.parse(source / 'ca_profile.xml').getroot().findtext('Icon'), icon)
            self.assertTrue((source / 'packaging/icon.png').read_bytes().startswith(b'\x89PNG\r\n\x1a\n'))
            commands = []
            release.verify(output / 'release.json', execute=lambda command, check: commands.append(command))
            self.assertTrue(any('unittest' in c for c in commands))
            self.assertFalse(any(c[:2] == ['docker', 'push'] for c in commands))

    def test_prepare_creates_codeberg_source_and_small_github_template_mirror(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'release'
            manifest = release.prepare(output, 'test-owner', 'docker.io/test-owner/immich-local-backup', '0.1.0-beta.1', 'test-maintainer')
            self.assertEqual(manifest['source_url'], 'https://codeberg.org/test-owner/immich-local-backup')
            source = output / 'codeberg'
            for excluded in ('research', 'INVESTIGATION.md', '.git', 'dist', 'config', 'backups', '.env'):
                self.assertFalse((source / excluded).exists())
            root = ET.parse(output / 'unraid-templates/immich-local-backup.xml').getroot()
            self.assertEqual(root.findtext('Repository'), 'docker.io/test-owner/immich-local-backup:beta')
            self.assertEqual(root.findtext('Project'), manifest['source_url'])
            self.assertEqual(root.findtext('WebUI'), 'http://[IP]:[PORT:8080]/')
            self.assertTrue(root.findtext('TemplateURL').startswith('https://raw.githubusercontent.com/test-maintainer/'))
            profile = ET.parse(output / 'unraid-templates/ca_profile.xml').getroot()
            self.assertTrue(profile.findtext('Profile').strip())
            self.assertEqual(root.findtext('Icon'), 'https://raw.githubusercontent.com/test-maintainer/immich-local-backup-unraid/main/icon.png')
            self.assertEqual(profile.findtext('Icon'), root.findtext('Icon'))
            self.assertEqual((output / 'unraid-templates/icon.png').read_bytes(), (source / 'packaging/icon.png').read_bytes())
            fields = {n.get('Target'): n for n in root.findall('Config')}
            self.assertEqual(fields['ILB_ADMIN_PASSWORD'].get('Mask'), 'true')
            self.assertEqual(fields['ILB_ADMIN_USERNAME'].get('Mask'), 'false')
            self.assertFalse(fields['/backups'].text)
            self.assertIn('--cap-add=KILL', root.findtext('ExtraParams'))
            self.assertEqual((output / 'unraid-templates/LICENSE').read_bytes(), (source / 'LICENSE').read_bytes())
            with self.assertRaises(ValueError):
                release.prepare(output, 'test-owner', manifest['image'], manifest['version'])

    def test_invalid_names_and_image_arguments_are_rejected_before_writes(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'release'
            for owner, image, version in (('../x', 'docker.io/test/app', '0.1.0-beta.1'), ('test', 'docker.io/test/app;echo', '0.1.0-beta.1'), ('test', 'docker.io/test/app:latest', '0.1.0-beta.1'), ('test', 'docker.io/test/app', 'latest')):
                with self.assertRaises(ValueError): release.prepare(output, owner, image, version)
            self.assertFalse(output.exists())

    def test_publish_runs_tests_before_pushing_and_never_pushes_after_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'release'
            release.prepare(output, 'test-owner', 'docker.io/test-owner/immich-local-backup', '0.1.0-beta.1')
            commands = []
            def fake(command, check): commands.append(command)
            release.publish(output / 'release.json', execute=fake)
            pushes = [i for i,c in enumerate(commands) if c[:2] == ['docker','push']]
            tests = [i for i,c in enumerate(commands) if 'unittest' in c or any('native_smoke.py' in x for x in c)]
            self.assertTrue(pushes and tests)
            self.assertGreater(min(pushes), max(tests))
            self.assertEqual(commands[-1][-1], 'docker.io/test-owner/immich-local-backup:beta')
            self.assertIn('1000:1000', commands[1])
            commands.clear()
            def fail_test(command, check):
                commands.append(command)
                if 'unittest' in command: raise subprocess.CalledProcessError(1, command)
            with self.assertRaises(subprocess.CalledProcessError): release.publish(output / 'release.json', execute=fail_test)
            self.assertFalse(any(c[:2] == ['docker','push'] for c in commands))
