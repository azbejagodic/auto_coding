"""Bounded, non-secret desktop preferences independent of batch locations."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import uuid

from auto_coding.github_workspace import storage_root

LIMIT = 64 * 1024


def settings_root():
    override = os.environ.get('AUTOCODING_CONFIG_DIR')
    return storage_root(override) if override else storage_root()


def safe_path(path):
    """Reject aliases before resolving, including Windows junction ancestors."""
    path = Path(path).expanduser()
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Use an absolute path without traversal.')
    for part in [*reversed(path.parents), path]:
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('Links and reparse points are not permitted.')
    return path.resolve()


def read_settings(path):
    path = safe_path(path)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT or info.st_nlink != 1:
        raise ValueError('Settings must be a bounded regular file.')
    with path.open('rb') as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError('Settings exceed the size limit.')
    value = json.loads(raw.decode('utf-8'))
    if not isinstance(value, dict):
        raise ValueError('Invalid desktop settings.')
    return value


def write_settings(path, value, *, forbidden=()):
    path = safe_path(path)
    for root in forbidden:
        root = Path(root).resolve()
        if path.is_relative_to(root):
            raise ValueError('Settings must be outside source and target checkouts.')
    content = json.dumps(value, ensure_ascii=False).encode('utf-8')
    if len(content) > LIMIT:
        raise ValueError('Settings exceed the size limit.')
    if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError('Settings must be a regular private file.')
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.stem + '-' + uuid.uuid4().hex + '.tmp')
    created = False
    try:
        with temporary.open('xb') as stream:
            created = True
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        safe_path(path)
        temporary.replace(path)
    finally:
        if created:
            temporary.unlink(missing_ok=True)
