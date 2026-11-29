"""Exclusive local batches; selection is committed only by an explicit Save."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import uuid

from auto_coding.desktop_settings import read_settings, safe_path, settings_root, write_settings

FOLDERS = ('01_Plans', '02_Audit', '03_Runs', '04_Exports')
SOURCE = Path(__file__).resolve().parents[2]


def desktop_parent():
    if os.name == 'nt':
        # The shell folder can be redirected (for example into OneDrive).
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                    r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders') as key:
                desktop = Path(os.path.expandvars(winreg.QueryValueEx(key, 'Desktop')[0]))
        except OSError:
            desktop = Path.home() / 'Desktop'
    else:
        desktop = Path.home() / 'Desktop'
    return desktop / 'AutoCoding'


def validate_name(name):
    if (not isinstance(name, str) or not name or len(name) > 120
            or name != name.strip() or name.endswith('.')
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or name in {'.', '..'}
            or re.fullmatch(r'(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])',
                            name.split('.')[0].rstrip(' '), re.I)):
        raise ValueError('Choose a safe Windows batch name (no paths or reserved device names).')
    return name


def destination(path, forbidden=()):
    path = safe_path(path)
    if path == Path(path.anchor) or path.drive.startswith('\\\\'):
        raise ValueError('Choose a local user folder, not a drive or network root.')
    for component in path.parts[1:]:
        validate_name(component)
    for variable in ('SystemRoot', 'ProgramFiles', 'ProgramFiles(x86)', 'ProgramData'):
        system = os.environ.get(variable)
        if system and path.is_relative_to(Path(system).resolve()):
            raise ValueError('Choose a user folder outside system storage.')
    for root in (SOURCE, *forbidden):
        root = Path(root).resolve()
        if path.is_relative_to(root) or root.is_relative_to(path):
            raise ValueError('Batch storage must not overlap source or target checkouts.')
    # Also protect other checkouts even before a target has been selected.
    if any((part / '.git').exists() for part in (path, *path.parents)):
        raise ValueError('Batch storage cannot be inside a checkout.')
    return path


def identity(path):
    info = path.stat()
    return [info.st_dev, info.st_ino]


def validate_batch(path, forbidden=(), expected=None):
    path = destination(path, forbidden)
    validate_name(path.name)
    metadata = read_settings(path / 'batch.json')
    if (set(metadata) != {'version', 'id', 'path', 'directories'} or metadata['version'] != 1
            or not isinstance(metadata['id'], str)
            or not re.fullmatch('[0-9a-f]{32}', metadata['id'])
            or metadata['path'] != str(path)
            or expected is not None and metadata['id'] != expected):
        raise ValueError('Batch identity changed or metadata is invalid. Select a valid batch and Save.')
    directories = metadata['directories']
    if not isinstance(directories, dict) or set(directories) != {'root', *FOLDERS}:
        raise ValueError('Batch directory metadata is invalid.')
    for name in ('root', *FOLDERS):
        directory = path if name == 'root' else safe_path(path / name)
        if not directory.is_dir() or identity(directory) != directories[name]:
            raise ValueError('Batch folders are missing or replaced. Select a valid batch and Save.')
    return metadata


def create_batch(parent, name, forbidden=()):
    validate_name(name)
    parent = destination(parent, forbidden)
    path = destination(parent / name, forbidden)
    parent.mkdir(parents=True, exist_ok=True)
    safe_path(parent)
    path.mkdir(exist_ok=False)
    # Partial failures deliberately leave evidence in place; never remove user files.
    for folder in FOLDERS:
        (path / folder).mkdir(exist_ok=False)
    metadata = dict(version=1, id=uuid.uuid4().hex, path=str(path),
                    directories={name: identity(path if name == 'root' else path / name)
                                 for name in ('root', *FOLDERS)})
    with (path / 'batch.json').open('x', encoding='utf-8') as stream:
        json.dump(metadata, stream)
        stream.flush()
        os.fsync(stream.fileno())
    validate_batch(path, forbidden)
    return path


class BatchStorage:
    def __init__(self, settings=None, forbidden=()):
        self.settings = Path(settings) if settings is not None else settings_root() / 'batch-settings.json'
        self.forbidden = tuple(forbidden)
        self.parent = desktop_parent()
        self.selected = None
        self.batch_id = None
        self.error = 'Choose a parent folder, create or select an existing batch, then Save.'
        try:
            saved = read_settings(self.settings)
            if set(saved) != {'parent', 'selected', 'id'}:
                raise ValueError('Invalid saved batch preferences.')
            self.parent = destination(saved['parent'], self.forbidden)
            if saved['selected'] is not None:
                if not isinstance(saved['id'], str):
                    raise ValueError('Saved batch identity is missing.')
                self.selected = Path(saved['selected'])
                self.batch_id = saved['id']
                if self.selected.parent != self.parent:
                    raise ValueError('Saved batch and parent disagree. Select a valid batch and Save.')
                self.require()
                self.error = None
        except FileNotFoundError:
            if self.selected is not None:
                self.error = 'Saved batch is missing. Restore it or select a valid batch and Save.'
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.error = 'Saved batch unavailable: ' + str(exc)

    def require(self, forbidden=()):
        if self.selected is None:
            raise ValueError(self.error or 'Select a valid batch and Save.')
        roots = (*self.forbidden, *forbidden)
        parent = destination(self.parent, roots)
        if self.selected.parent != parent:
            raise ValueError('Saved batch and parent disagree. Select a valid batch and Save.')
        return validate_batch(self.selected, roots, self.batch_id)

    def save(self, parent, selected, forbidden=()):
        roots = (*self.forbidden, *forbidden)
        parent = destination(parent, roots)
        if not parent.is_dir():
            raise ValueError('Parent folder is missing. Choose an existing folder or create a batch first.')
        selected = destination(selected, roots)
        if selected.parent != parent:
            raise ValueError('Selected batch must be directly inside the chosen parent.')
        metadata = validate_batch(selected, roots)
        write_settings(self.settings, dict(parent=str(parent), selected=str(selected), id=metadata['id']),
                       forbidden=(SOURCE, *roots))
        self.parent, self.selected, self.batch_id = parent, selected, metadata['id']
        self.error = None

    def status(self, forbidden=()):
        if self.selected is None:
            return dict(parent=str(self.parent), selected=None, ready=False,
                        error=self.error or 'Choose or create a batch, then Save.',
                        status='unavailable' if self.error and self.error.startswith('Saved batch unavailable:') else 'unselected')
        try:
            self.require(forbidden)
            error = None
        except (OSError, ValueError, TypeError, KeyError) as exc:
            error = 'Batch unavailable: ' + str(exc) + ' Restore it or select a valid batch and Save.'
        return dict(parent=str(self.parent), selected=str(self.selected) if self.selected else None,
                    ready=error is None, error=error, status='unavailable' if error else 'saved')


def import_plan(batch, source, forbidden=()):
    """Copy a bounded plan once; the filename commits to its original bytes."""
    batch.require(forbidden)
    source = safe_path(source)
    from auto_coding.simple_run import MAX_PLAN, load_tasks
    load_tasks(source)
    with source.open('rb') as stream:
        raw = stream.read(MAX_PLAN + 1)
    if len(raw) > MAX_PLAN:
        raise ValueError('Plan exceeds the size limit.')
    digest = hashlib.sha256(raw).hexdigest()
    target = batch.selected / '01_Plans' / ('Plan_' + uuid.uuid4().hex + '_' + digest + source.suffix.lower())
    with target.open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    load_tasks(target)
    return target


def verify_imported_plan(plan):
    """Fail closed on edits to imported plans, including after reopening a run."""
    plan = Path(plan)
    if plan.parent.name != '01_Plans' or not plan.name.startswith('Plan_'):
        return  # Original CLI and desktop resume paths remain supported.
    safe_path(plan)
    match = re.fullmatch(r'Plan_(?:(?:Original|Revision_[0-9]{3})_)?[0-9a-f]{32}_([0-9a-f]{64})\.(json|txt|md)', plan.name)
    from auto_coding.simple_run import load_tasks
    if not match or load_tasks(plan)[1] != match[1]:
        raise ValueError('Imported plan bytes changed. Select the source plan again and audit the new import.')


class RunLocations:
    """Persist all saved storage locations; changing batches never hides activity."""
    def __init__(self, settings):
        self.settings = Path(settings)

    def roots(self):
        try:
            saved = read_settings(self.settings)
        except FileNotFoundError:
            return []
        if set(saved) != {'locations'} or not isinstance(saved['locations'], list):
            raise ValueError('Run location registry is invalid; restore it before launching.')
        roots = []
        for item in saved['locations']:
            if not isinstance(item, dict) or set(item) != {'path', 'id'}:
                raise ValueError('Invalid run storage identity.')
            path = safe_path(item['path'])
            validate_batch(path, expected=item['id'])
            roots.extend([path / '03_Runs', path / '02_Audit'])
        return roots

    def remember(self, path, batch_id, forbidden=()):
        self.roots()  # Never overwrite damaged prior ownership evidence.
        try:
            saved = read_settings(self.settings)
        except FileNotFoundError:
            saved = {'locations': []}
        item = {'path': str(path), 'id': batch_id}
        if item not in saved['locations']:
            saved['locations'].append(item)
            write_settings(self.settings, saved, forbidden=(SOURCE, *forbidden))


def run_directories(roots):
    """Explicit enumeration propagates access errors instead of hiding jobs."""
    result = []
    for root in dict.fromkeys(roots):
        root = safe_path(root)
        try:
            entries = list(root.iterdir())
        except FileNotFoundError:
            if root.exists():
                raise
            continue
        for entry in entries:
            if entry.name.startswith(('run-', 'Run_', 'Audit_')):
                safe_path(entry)
                if entry.is_dir():
                    # Establish readability even when no launch record exists yet.
                    list(entry.iterdir())
                    result.append(entry)
    return list(dict.fromkeys(result))
