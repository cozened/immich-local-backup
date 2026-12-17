# SPDX-License-Identifier: AGPL-3.0-only
import contextlib
import io
import json
import tempfile
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from ilb.__main__ import add_account
from ilb.notify import send
from ilb.progress import Progress, local_counts
from ilb.runner import run, lock, run_engine
from ilb.storage import BackupError, atomic_json, private_text
from tests.email_fixture import pending, accept, settings


class ProgressNotificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_progress_excludes_metadata_and_quarantine_and_tracks_partials(self):
        archive = self.root / 'archive'
        (archive / '.ilb/quarantine').mkdir(parents=True)
        (archive / '.ilb/quarantine/private.jpg').write_bytes(b'ignore')
        (archive / 'photo.jpg').write_bytes(b'123')
        (archive / 'photo.jpg.json').write_bytes(b'metadata')
        (archive / 'video.mp4.part').write_bytes(b'12345')
        (archive / 'link').symlink_to('/etc/passwd')
        self.assertEqual(local_counts(archive), {'local_files': 1, 'local_bytes': 3, 'partial_files': 1, 'partial_bytes': 5})
        with contextlib.redirect_stdout(io.StringIO()) as output:
            progress = Progress(self.root, 'run', 'john')
            progress.update('downloading', **local_counts(archive))
        event = json.loads((self.root / 'progress.json').read_text())
        self.assertEqual(event['local_files'], 1)
        self.assertNotIn('private.jpg', output.getvalue())
        self.assertNotIn('photo.jpg', output.getvalue())

    def test_engine_emits_counters_while_transfer_is_in_progress(self):
        engine = self.root / 'engine'
        observed = self.root / 'progress-observed'
        engine.write_text("#!/usr/bin/env python3\nimport os,time,pathlib\n"
                          "p=pathlib.Path(os.environ['IMMICH_DIR'])/'video.part'\n"
                          "p.write_bytes(b'12345')\n"
                          f"observed=pathlib.Path({str(observed)!r})\n"
                          "deadline=time.monotonic()+4\n"
                          "while not observed.exists():\n"
                          " if time.monotonic()>deadline: raise SystemExit(2)\n"
                          " time.sleep(0.01)\n"
                          "p.rename(p.with_name('video.mp4'))\n")
        engine.chmod(0o700)
        destination = self.root / 'media'
        destination.mkdir()
        snapshots = []
        class ObservedProgress(Progress):
            def update(self, *args, **kwargs):
                super().update(*args, **kwargs)
                event = json.loads(self.path.read_text())
                snapshots.append(event)
                if event['partial_files'] == 1 and event['partial_bytes'] == 5:
                    observed.touch()  # Let the actual subprocess finalize only after reporting the partial.
        with contextlib.redirect_stdout(io.StringIO()) as output:
            progress = ObservedProgress(self.root, 'r1', 'john')
            run_engine(str(engine), {'url': 'https://example.invalid'}, 'hidden-key', destination, 5, progress, interval=0.05)
        self.assertTrue(observed.exists())
        self.assertTrue(any(event['partial_files'] == 1 and event['partial_bytes'] == 5 for event in snapshots))
        self.assertEqual((destination / 'video.mp4').read_bytes(), b'12345')
        self.assertFalse((destination / 'video.part').exists())
        self.assertNotIn('hidden-key', json.dumps(snapshots))
        self.assertNotIn('hidden-key', output.getvalue())

    def test_email_outbox_is_private_and_does_not_send_inline(self):
        config = {'email': settings()}
        with patch('ilb.notify.transport') as transport:
            self.assertTrue(send(config, self.root, 'backup failed', 'Check backup history', kind='failed', run_id='run1').startswith('queued'))
            transport.assert_not_called()
        ident, event = pending(self.root)[0]
        self.assertEqual(event['kind'], 'failed')
        self.assertEqual((self.root/'email-outbox'/f'{ident}.json').stat().st_mode & 0o777, 0o600)
        self.assertNotIn('password', json.dumps(event))

    def test_email_queue_write_failure_is_reported_without_raw_diagnostics(self):
        with patch('ilb.email_queue.atomic_json', side_effect=OSError('sensitive text')):
            result = send({'email': settings()}, self.root, 'test', 'body', kind='test')
        self.assertIn('unavailable', result)
        self.assertNotIn('sensitive', result)

    def config(self):
        config_dir = self.root / 'config'
        config_dir.mkdir()
        (config_dir / 'keys').mkdir()
        (config_dir / 'keys/john.key').write_text('old-key')
        config = {'accounts': [{'name': 'john', 'url': 'https://example.invalid', 'key_file': 'keys/john.key'}], 'email': settings(), 'notify_success': True}
        atomic_json(config_dir / 'settings.json', config)
        return config_dir, config

    def test_success_and_failure_use_container_queue(self):
        directory, config = self.config()
        with patch('ilb.runner.archive_account', return_value={'account': 'john', 'status': 'verified'}), contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(run(directory, 'unused'))
        ident, event = list(pending(directory))[0]
        self.assertEqual(event['kind'], 'verified')
        accept(directory)
        with patch('ilb.runner.archive_account', side_effect=BackupError('Failure')), contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(run(directory, 'unused'))
        self.assertEqual([e['kind'] for _, e in pending(directory)], ['failed'])

    def test_digest_and_issues_only_modes_suppress_success_but_keep_failures_immediate(self):
        directory, config = self.config()
        for index, mode in enumerate(('issues_only', 'weekly', 'monthly')):
            config['notification_mode'] = mode
            atomic_json(directory / 'settings.json', config)
            with patch('ilb.runner.archive_account', return_value={'account': 'john', 'status': 'verified', 'added_files': 0}), contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(run(directory, 'unused'))
            self.assertEqual([event['kind'] for _, event in pending(directory)], ['recovered'] if index else [])
            accept(directory)
            with patch('ilb.runner.archive_account', side_effect=BackupError('Failure')), contextlib.redirect_stdout(io.StringIO()):
                self.assertFalse(run(directory, 'unused'))
            events = list(pending(directory))
            self.assertEqual([e['kind'] for _, e in events], ['failed'])
            accept(directory)

    def test_add_account_preserves_old_key_and_archive_settings(self):
        directory, config = self.config()
        with patch('builtins.input', side_effect=['John Doe', '']), patch('getpass.getpass', return_value='new-key'), contextlib.redirect_stdout(io.StringIO()):
            add_account(directory)
        updated = json.loads((directory / 'settings.json').read_text())
        self.assertEqual(updated['accounts'][0], config['accounts'][0])
        self.assertEqual(updated['email'], config['email'])
        self.assertEqual((directory / 'keys/john.key').read_text(), 'old-key')
        self.assertEqual(private_text(directory / 'keys/John Doe.key'), 'new-key')
        with lock(directory), patch('builtins.input') as prompt:
            with self.assertRaisesRegex(BackupError, 'Another backup'):
                add_account(directory)
            prompt.assert_not_called()
        with patch('builtins.input', return_value='john'):
            with self.assertRaisesRegex(BackupError, 'unique'):
                add_account(directory)

    def test_add_account_rolls_back_new_key_when_config_commit_fails(self):
        directory, _ = self.config()
        original = (directory / 'settings.json').read_bytes()
        with patch('builtins.input', side_effect=['jane', '']), patch('getpass.getpass', return_value='new-key'), patch('ilb.__main__.atomic_json', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                add_account(directory)
        self.assertFalse((directory / 'keys/jane.key').exists())
        self.assertEqual((directory / 'settings.json').read_bytes(), original)
