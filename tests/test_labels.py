# SPDX-License-Identifier: AGPL-3.0-only
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ilb import accounts
from ilb.__main__ import initialize
from ilb.labels import validate_label
from ilb.runner import load_config
from ilb.storage import BackupError, atomic_json


class AccountLabelTests(unittest.TestCase):
    def test_empty_account_list_is_valid_but_other_empty_types_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            atomic_json(config / 'settings.json', {'accounts': [], 'schedule_enabled': False})
            self.assertEqual(load_config(config)['accounts'], [])
            for invalid in ('', {}, None):
                atomic_json(config / 'settings.json', {'accounts': invalid})
                with self.assertRaises(BackupError):
                    load_config(config)

    def test_unsafe_labels_cannot_create_keys_or_change_configuration(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            (config / 'keys').mkdir()
            atomic_json(config / 'settings.json', {'accounts': [
                {'name': 'John Doe', 'url': 'https://example.invalid', 'key_file': 'keys/original.key'}]})
            original = (config / 'settings.json').read_bytes()
            for label in ('', '../escape', '/absolute', 'a/b', 'a\\b', '.hidden', ' John', 'John ',
                          'John\nDoe', 'John\tDoe', 'John\x00Doe', 'a' * 41, 'john doe'):
                with self.subTest(label=repr(label)), self.assertRaises(BackupError):
                    accounts.add(config, label, 'https://example.invalid', 'synthetic-key')
                self.assertEqual((config / 'settings.json').read_bytes(), original)
                self.assertEqual(list((config / 'keys').iterdir()), [])

    def test_saved_labels_keep_spaces_and_case_and_reject_case_collisions(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            saved = {'accounts': [{'name': name, 'url': 'https://example.invalid', 'key_file': f'{name}.key'}
                                  for name in ('legacy_account', 'John Doe', 'Jane-Doe_2')]}
            atomic_json(config / 'settings.json', saved)
            self.assertEqual(load_config(config), saved)
            self.assertEqual(validate_label('John Doe'), 'John Doe')
            saved['accounts'].append({'name': 'john doe', 'url': 'https://example.invalid', 'key_file': 'other.key'})
            atomic_json(config / 'settings.json', saved)
            with self.assertRaisesRegex(BackupError, 'unique'):
                load_config(config)

    def test_cli_fresh_setup_requires_an_explicit_server_before_requesting_keys(self):
        with tempfile.TemporaryDirectory() as temp:
            config, archive = Path(temp) / 'config', Path(temp) / 'archive'
            archive.mkdir()
            with patch('builtins.input', return_value='') as prompt, patch('getpass.getpass') as key:
                with self.assertRaises(BackupError):
                    initialize(config, archive)
                self.assertIn('https://x.pixelunion.eu', prompt.call_args.args[0])
                key.assert_not_called()
            self.assertFalse((config / 'settings.json').exists())
            self.assertEqual(list(archive.iterdir()), [])
