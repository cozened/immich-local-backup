# SPDX-License-Identifier: AGPL-3.0-only
"""Account configuration changes retain archive identity and never reveal keys."""
import json
import os
import re
import tempfile
from pathlib import Path

from .api import Client
from .runner import load_config, lock
from .storage import BackupError, atomic_json, private_text, safe_path


def key_value(value):
    value = value.strip()
    if not value or len(value) > 4096 or any(c.isspace() for c in value):
        raise BackupError("Enter a single API key without spaces")
    return value


def write_key(path, value, replace=False):
    path = Path(path)
    if not replace:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as stream:
            stream.write(value + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        return
    fd, temp = tempfile.mkstemp(prefix='.key-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(value + '\n')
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


def add(directory, name, url, key):
    directory = Path(directory)
    if not re.fullmatch(r'[a-z][a-z0-9_-]{0,39}', name):
        raise BackupError('Use a lowercase account label, up to 40 letters, numbers, underscores or hyphens')
    Client(url, 'validation-only')
    key = key_value(key)
    with lock(directory):
        config = load_config(directory)
        if any(a['name'] == name for a in config['accounts']):
            raise BackupError('That account label is already configured')
        # Do not reassign an existing identity folder by adding a new label.
        path = safe_path(directory, f'keys/{name}.key')
        path.parent.mkdir(exist_ok=True, mode=0o700)
        if path.exists():
            raise BackupError('A saved key already uses that label; choose another label or recover the previous configuration')
        write_key(path, key)
        config['accounts'].append({'name': name, 'url': url, 'key_file': f'keys/{name}.key', 'enabled': True})
        try:
            atomic_json(directory / 'settings.json', config)
        except BaseException:
            try:
                saved = json.loads((directory / 'settings.json').read_text())
                if not any(a.get('key_file') == f'keys/{name}.key' for a in saved['accounts']):
                    path.unlink()
            except (OSError, ValueError, KeyError):
                pass
            raise


def find(config, name):
    for account in config['accounts']:
        if account['name'] == name:
            return account
    raise BackupError('Account no longer exists; refresh the page')


def replace_key(directory, name, key):
    key = key_value(key)
    with lock(directory):
        config = load_config(directory)
        account = find(config, name)
        client = Client(account['url'], key)
        identity = client.identity()
        # Compare against the bound archive identity if there has been a backup;
        # otherwise compare with the current key. A broken old key can only be
        # replaced without a successful old-key call once identity was bound.
        binding = safe_path(config.get('backup_root', '/backups'), f'{name}/.ilb/identity.json')
        if binding.exists():
            expected = json.loads(binding.read_text())
            if expected != {'server': client.base, 'user_id': identity}:
                raise BackupError('This API key belongs to a different account; add it as a separate user')
        else:
            destination = binding.parent.parent
            if destination.exists() and any(p.name != '.ilb' for p in destination.iterdir()):
                raise BackupError('Existing media has no bound identity; recover its configuration before changing the key')
        write_key(safe_path(directory, account['key_file']), key, replace=True)


def enable(directory, name, enabled):
    with lock(directory):
        config = load_config(directory)
        find(config, name)['enabled'] = bool(enabled)
        atomic_json(Path(directory) / 'settings.json', config)


def test(directory, name):
    config = load_config(directory)
    account = find(config, name)
    client = Client(account['url'], private_text(safe_path(directory, account['key_file'])))
    client.identity()
    value = client.request('/search/metadata', {'page': 1, 'size': 1, 'withDeleted': False})
    if not isinstance(value, dict) or not isinstance(value.get('assets', {}).get('items'), list):
        raise BackupError('Unexpected response when listing photos')
    return 'Account identity and photo listing succeeded. Original-download access will be checked during backup.'
