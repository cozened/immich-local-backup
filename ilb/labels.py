# SPDX-License-Identifier: AGPL-3.0-only
"""Account labels are also single, share-friendly archive folder names."""
import re

from .storage import BackupError


def valid_label(value):
    return (isinstance(value, str)
            and re.fullmatch(r'[A-Za-z][A-Za-z0-9 _-]{0,39}', value) is not None
            and not value.endswith(' '))


def validate_label(value):
    if not valid_label(value):
        raise BackupError('Use an account label of 1–40 letters, numbers, spaces, underscores or hyphens, starting with a letter and without a trailing space')
    return value


def label_exists(accounts, value):
    # SMB clients commonly treat folder names as case-insensitive.
    return any(account['name'].casefold() == value.casefold() for account in accounts)
