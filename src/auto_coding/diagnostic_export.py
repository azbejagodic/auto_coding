"""Read-only diagnostic snapshots of saved batches, never repository archives.

Discovery is deliberately shallow: controller records, known attempt artifacts,
explicit event evidence references, and a small Sandbox receipt allowlist. Input
mappings, agent traces (which can contain restricted prompts), and source packages
are never traversed. Limits omit whole files and explain omissions in manifest.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import time
import uuid
import zipfile

from auto_coding.batch_storage import validate_batch, validate_name
from auto_coding.desktop_reader import redact_export
from auto_coding.desktop_settings import safe_path
from auto_coding.sensitive_paths import is_sensitive_path

MAX_FILES = 512
MAX_FILE = 32 * 1024 * 1024
MAX_INPUT = 128 * 1024 * 1024
MAX_OUTPUT = 160 * 1024 * 1024
MAX_SECONDS = 30
MAX_JSON_NODES = 100000
STANDARD = frozenset(('state.json', 'run-manifest.json', 'events.jsonl', 'metrics.json',
    'desktop-run.json', 'desktop-audit.json', 'desktop-models.json', 'runner-output.txt',
    'audit-evidence.json', 'audit-report.json', 'audit-answer.json', 'audit-output.txt'))
ATTEMPT = re.compile(r'(?:[A-Za-z0-9_-]+-\d{2,}-(?:a-answer\.txt|b(?:-[A-Za-z0-9_-]+)?-verdict\.json|'
    r'test-\d+(?:-[A-Za-z0-9_-]+)?\.txt|diff\.txt)|test-environment-[A-Za-z0-9_-]+\.json|'
    r'final-verification-\d+-(?:selection\.json|test-\d+\.txt))')
REPAIR = re.compile(r'(?:sandbox-correction-0[1-5]-(?:reservation|state|checkpoint)\.json|'
                    r'sandbox-verification-[0-9a-f]{40,64}-attempt-[12]\.json)')
SANDBOX = re.compile(r'windows-sandbox-[0-9a-f]{32}')
RECEIPTS = frozenset(('summary.json', 'integrity-verification.json', 'start.output.txt',
    'exec-baseline.output.txt', 'stop.output.txt', 'after.output.txt',
    'start.process.json', 'exec-baseline.process.json', 'stop.process.json', 'after.process.json'))
RESULT = re.compile(r'(?:baseline\.json|session-suite-\d+\.(?:process\.json|suite\.json|stdout\.log|stderr\.log))')
RESTRICTED = re.compile(r'prompt|scratch|environment|credential|auth|secret|private|source-baseline|mapping', re.I)
SECRET_KEY = re.compile(r'token|password|secret|api.?key|authorization|credential|private.?key|'
    r'prompt|environment|input.?mapping|mapped.?folder', re.I)
TOKEN_METRIC = re.compile(r'(?:(?:input|output|total|cached|reasoning)(?:_tokens|Tokens)|token_budget)')


def originating_batch(root, forbidden=()):
    """Return the original validated batch, or None for the legacy workflow."""
    root = Path(root).absolute()
    if root.parent.name == 'correction' and re.fullmatch(r'call-\d{3}', root.name):
        root = root.parent.parent
    context = root.parent if root.name == 'audit' else root
    if context.parent.name not in ('02_Audit', '03_Runs'):
        return None
    safe_path(root)
    batch = context.parent.parent
    # CLI storage may coincidentally use these folder names. A batch marker or
    # its companion folders distinguish saved storage; damaged saved batches
    # must fail validation rather than silently fall back to another location.
    markers = ('batch.json', '01_Plans', '04_Exports')
    if not any((batch / marker).exists() or (batch / marker).is_symlink() for marker in markers):
        return None
    validate_batch(batch, forbidden)
    return batch


def _fingerprint(info):
    # Windows lstat exposes creation time through ctime on some Python versions,
    # while fstat exposes change time. Birth time is consistent for both APIs.
    created = getattr(info, 'st_birthtime_ns', 0) if os.name == 'nt' else info.st_ctime_ns
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, created)


def _regular(path):
    safe_path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('Linked or nonregular evidence rejected.')
    return _fingerprint(info)


def _clean(value, depth=0):
    if depth > 64:
        raise ValueError('Structured evidence exceeds depth limit.')
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError('Nonfinite JSON number.')
    if isinstance(value, dict):
        return {redact_export(k): '[redacted]' if SECRET_KEY.search(k) and not (
                    TOKEN_METRIC.fullmatch(k) and type(v) is int and v >= 0) else _clean(v, depth + 1)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v, depth + 1) for v in value]
    return redact_export(value) if isinstance(value, str) else value


def _json_budget(text):
    """Bound parser object overhead before allocating a JSON object graph."""
    # Counting punctuation inside strings is conservative and requires no extra
    # copy. With 32 MB input and 100k structural tokens, parser/redaction memory
    # stays bounded. Files exceeding this limit are explicitly omitted.
    if sum(text.count(c) for c in '{}[],:\n') > MAX_JSON_NODES:
        raise ValueError('Structured evidence exceeds memory complexity limit.')


def _parse(text):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('Duplicate JSON key.')
            result[key] = value
        return result

    def constant(value):
        raise ValueError('Nonfinite JSON number.')

    return json.loads(text, object_pairs_hook=pairs, parse_constant=constant)


def _permitted(name):
    if name.startswith('authorized-audit/'):
        name = name.removeprefix('authorized-audit/')
    parts = name.split('/')
    if len(parts) > 3 or any(not p or is_sensitive_path(p) or
            (RESTRICTED.search(p) and not re.fullmatch(r'test-environment-[A-Za-z0-9_-]+\.json', p)) for p in parts):
        return False
    try:
        for part in parts:
            validate_name(part)
            if part.startswith('.'):
                return False
    except ValueError:
        return False
    if parts[0] == 'correction':
        if len(parts) == 2:
            return (parts[1] in {'session.json', 'reservation.json', 'technical-rejection.json', 'events.jsonl', 'original-input.json'}
                    or bool(re.fullmatch(r'(?:revision-\d{3}(?:-plan)?|call-\d{3}(?:-reservation)?)\.json', parts[1])))
        if len(parts) == 3 and re.fullmatch(r'call-\d{3}', parts[1]):
            return parts[2] in STANDARD or parts[2] == 'candidate-answer.json'
    if len(parts) == 2 and parts[0] == 'audit':
        return parts[1] in STANDARD
    if len(parts) == 1:
        # Raw A/B event streams can contain private developer/system prompts.
        return name in STANDARD or bool(ATTEMPT.fullmatch(name)) or bool(REPAIR.fullmatch(name))
    if SANDBOX.fullmatch(parts[0]):
        return (len(parts) == 2 and parts[1] in RECEIPTS or
                len(parts) == 3 and parts[1] == 'results' and bool(RESULT.fullmatch(parts[2])))
    return False


def export_diagnostics(root, kind, *, forbidden=(), active=False):
    """Publish one exclusive, complete ZIP; failures leave no apparent success ZIP.

    Each file is bounded and read through a checked descriptor. Recheck all path
    identities before publication. A changing file is omitted during capture;
    later changes abort the export. No source evidence is ever written.
    """
    root = Path(root)
    if root.parent.name == 'correction' and re.fullmatch(r'call-\d{3}', root.name):
        root = root.parent.parent
    if kind not in ('audit', 'run'):
        raise ValueError('Unknown diagnostic kind.')
    root = Path(root).absolute()
    batch = originating_batch(root, forbidden)
    if batch is None:
        raise ValueError('Diagnostic ZIP requires an originating saved batch.')
    metadata = validate_batch(batch, forbidden)
    root_info = root.stat()
    root_identity = (root_info.st_dev, root_info.st_ino)
    if not stat.S_ISDIR(root_info.st_mode):
        raise ValueError('Evidence root must be a directory.')
    destination = batch / '04_Exports'
    started = time.monotonic()
    captured = []
    records = {}
    total = 0
    output_bytes = 0
    values = {}
    audit_bindings = {}
    partial = bool(active)
    references = set()
    directories = []

    def check(light=False):
        if time.monotonic() - started > MAX_SECONDS:
            raise ValueError('Diagnostic export time limit exceeded; no ZIP published.')
        if light:
            return
        if validate_batch(batch, forbidden, metadata['id']) != metadata:
            raise ValueError('Batch metadata identity changed.')
        safe_path(root)
        info = root.stat()
        if (info.st_dev, info.st_ino) != root_identity:
            raise ValueError('Evidence root identity changed.')

    def record(name, status, reason=None, **fields):
        if name not in records and len(records) >= MAX_FILES:
            raise ValueError('Diagnostic file count limit exceeded; no ZIP published.')
        records[name] = dict(path=name, status=status, **fields)
        if reason:
            records[name]['reason'] = reason

    def reference(name):
        if len(name) > 240 or len(references) >= MAX_FILES:
            raise ValueError('Evidence reference limit exceeded.')
        references.add(name)

    def state_references(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in ('output', 'output_artifacts', 'answer', 'verdict', 'test_output', 'selection_output'):
                    for name in item if isinstance(item, list) else [item]:
                        if isinstance(name, str) and name.endswith(('.txt', '.json', '.jsonl', '.log')):
                            reference(name)
                state_references(item)
        elif isinstance(value, list):
            for item in value:
                state_references(item)

    def read(path, name):
        nonlocal total
        check()
        try:
            before = _regular(path)
            size = before[4]
            if size > MAX_FILE or total + size > MAX_INPUT:
                record(name, 'truncated', 'Whole file omitted: input byte limit.', source_bytes=size)
                return None
            total += size
            # O_NOFOLLOW on POSIX; Windows reparse points checked on both sides
            # of opening, and the handle identity must match the selected path.
            flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
            with os.fdopen(os.open(path, flags), 'rb') as stream:
                if _fingerprint(os.fstat(stream.fileno())) != before:
                    raise ValueError('Evidence identity changed while opening.')
                raw = stream.read(size + 1)
                after = _fingerprint(os.fstat(stream.fileno()))
            if len(raw) != size or after != before or _regular(path) != before:
                record(name, 'changed', 'Changed during capture; whole file omitted.')
                return None
            text = raw.decode('utf-8-sig')
            if any(ord(c) < 32 and c not in '\t\r\n' for c in text):
                raise UnicodeError('Unsupported binary content')
            captured.append((path, before))
            return raw, text
        except FileNotFoundError:
            record(name, 'missing', 'Evidence is not present.')
        except UnicodeError:
            record(name, 'excluded', 'Unsupported binary or non-UTF-8 evidence.')
        return None

    temporary = destination / ('.diagnostics-' + uuid.uuid4().hex + '.tmp')
    published = None
    temporary_owner = None
    try:
        with temporary.open('xb') as stream:
            info = os.fstat(stream.fileno())
            temporary_owner = (info.st_dev, info.st_ino)
            with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_STORED, allowZip64=False) as archive:
                def include(path, name, result=None):
                    nonlocal output_bytes, partial
                    if name in records:
                        return
                    result = result if result is not None else read(path, name)
                    if result is None:
                        return
                    raw, text = result
                    value = None
                    try:
                        if path.suffix == '.json':
                            _json_budget(text)
                            value = _parse(text)
                            content = json.dumps(_clean(value), ensure_ascii=False, indent=2)
                        elif path.suffix == '.jsonl':
                            _json_budget(text)
                            lines = []
                            for line in text.splitlines():
                                check(light=True)
                                if not line.strip():
                                    continue
                                event = _parse(line)
                                if name == 'events.jsonl' and isinstance(event, dict):
                                    evidence = event.get('evidence')
                                    if isinstance(evidence, dict):
                                        for ref in evidence.values():
                                            for item in ref if isinstance(ref, list) else [ref]:
                                                if isinstance(item, str):
                                                    reference(item)
                                lines.append(json.dumps(_clean(event), ensure_ascii=False))
                            content = '\n'.join(lines) + '\n'
                        else:
                            content = redact_export(text)
                    except (ValueError, RecursionError):
                        record(name, 'excluded', 'Malformed structured evidence or depth/memory complexity limit exceeded.')
                        return
                    if isinstance(value, dict) and path.name in STANDARD:
                        if name in ('state.json', 'run-manifest.json'):
                            audit_bindings[name] = value.get('plan_audit')
                        if path.name in ('state.json', 'run-manifest.json'):
                            state_references(value)
                        identity = value.get('identity', value)
                        # Retain only discovery metadata, never whole parsed records.
                        values[name] = dict(run_id=value.get('run_id'),
                            plan_sha256=identity.get('plan_sha256') if isinstance(identity, dict) and not name.startswith(('correction/', 'authorized-audit/')) else None)
                        if name == 'state.json':
                            partial |= value.get('status') not in ('stopped', 'completed', 'failed')
                            verification = value.get('final_verification_result')
                            partial |= isinstance(verification, dict) and verification.get('status') in ('running', 'prepared')
                        if name == 'desktop-run.json':
                            partial |= value.get('status') in ('running', 'launching')
                    data = content.encode('utf-8')
                    output_bytes += len(data)
                    if output_bytes > MAX_OUTPUT - 1024 * 1024:
                        raise ValueError('Diagnostic output byte limit exceeded.')
                    with archive.open('evidence/' + name, 'w') as member:
                        for offset in range(0, len(data), 65536):
                            check(light=True)
                            member.write(data[offset:offset + 65536])
                    record(name, 'included', source_bytes=len(raw), exported_bytes=len(data),
                           source_sha256=hashlib.sha256(raw).hexdigest(),
                           exported_sha256=hashlib.sha256(data).hexdigest(),
                           source_mtime_ns=path.stat().st_mtime_ns)

                def discover(directory, prefix='', level=0):
                    check()
                    safe_path(directory)
                    info = directory.stat()
                    directories.append((directory, (info.st_dev, info.st_ino)))
                    if level > 2:
                        raise ValueError('Diagnostic traversal depth exceeded.')
                    with os.scandir(directory) as entries:
                        for entry in entries:
                            check()
                            name = prefix + entry.name
                            # Validate every encountered name before putting it into a ZIP manifest.
                            validate_name(entry.name)
                            if len(name) > 240:
                                raise ValueError('Unsafe evidence name length.')
                            info = entry.stat(follow_symlinks=False)
                            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                                raise ValueError('Linked/reparse evidence rejected.')
                            if (level == 0 and (SANDBOX.fullmatch(entry.name) or entry.name in {'audit', 'correction'}) or
                                    level == 1 and prefix in ('correction/', 'authorized-audit/correction/') and re.fullmatch(r'call-\d{3}', entry.name) or
                                    level == 1 and entry.name == 'results' and SANDBOX.fullmatch(prefix.rstrip('/'))):
                                record(name, 'excluded', 'Container: only allowlisted diagnostic receipts included.')
                                discover(Path(entry.path), name + '/', level + 1)
                            elif _permitted(name):
                                include(Path(entry.path), name)
                            else:
                                record(name, 'excluded', 'Not permitted diagnostic evidence; contents not read.')

                discover(root)
                # Copy the correction chain referenced by both run records only
                # from this same originating batch. Never follow arbitrary run
                # links or traverse a different batch/checkout.
                binding = audit_bindings.get('state.json')
                if kind == 'run' and binding is not None:
                    if not isinstance(binding, dict) or binding != audit_bindings.get('run-manifest.json'):
                        record('authorized-audit', 'excluded', 'Run audit bindings disagree or are malformed.')
                    else:
                        try:
                            audit = safe_path(binding['directory'])
                            top = (audit.parent.parent if audit.parent.name == 'correction' and re.fullmatch(r'call-\d{3}', audit.name)
                                   else audit.parent if audit.name == 'audit' else audit)
                            if top.parent != batch / '02_Audit' or originating_batch(audit, forbidden) != batch:
                                raise ValueError('Audit is outside the originating batch.')
                        except (OSError, ValueError, KeyError, TypeError):
                            record('authorized-audit', 'excluded', 'Audit chain is unavailable or outside the originating batch.')
                        else:
                            record('authorized-audit', 'excluded', 'Container: diagnostic copies of the bound audit chain, never approval authority.')
                            discover(top, 'authorized-audit/')
                for name in sorted(references):
                    check()
                    if name in records and records[name]['status'] != 'excluded':
                        continue
                    # Controller evidence links may name older flat artifacts.
                    # Never follow directories, prompts, raw agent traces or binaries.
                    if _permitted(name):
                        records.pop(name, None)
                        include(root / name, name)
                        continue
                    validate_name(name)
                    if (name.startswith('.') or is_sensitive_path(name) or RESTRICTED.search(name)
                            or re.search(r'-[ab](?:-[\w-]+)?-events\.jsonl$', name)
                            or not name.endswith(('.txt', '.json', '.jsonl'))):
                        record(name, 'excluded', 'Evidence reference is not permitted.')
                    else:
                        records.pop(name, None)
                        include(root / name, name)
                expected = (('audit-evidence.json', 'audit-report.json', 'audit-output.txt', 'events.jsonl')
                            if kind == 'audit' else ('state.json', 'run-manifest.json', 'events.jsonl', 'metrics.json'))
                if kind == 'audit' and 'audit' in records:
                    expected = tuple('audit/' + name for name in expected)
                for name in expected:
                    if name not in records:
                        record(name, 'missing', 'Expected controller record is not present.')
                state = values.get('state.json', {})
                run_manifest = values.get('run-manifest.json', {})
                if state.get('run_id') and run_manifest.get('run_id') and state['run_id'] != run_manifest['run_id']:
                    raise ValueError('Run record identities disagree.')
                if kind == 'run' and not state:
                    partial = True
                # Only imported batch plans identified by a controller record's digest.
                digests = set()
                for value in values.values():
                    identity = value.get('identity', value)
                    if isinstance(identity, dict) and re.fullmatch('[0-9a-f]{64}', str(identity.get('plan_sha256', ''))):
                        digests.add(identity['plan_sha256'])
                if len(digests) > 1:
                    raise ValueError('Conflicting plan identities in evidence.')
                found_plan = False
                if digests:
                    digest = next(iter(digests))
                    with os.scandir(batch / '01_Plans') as plans:
                        for index, entry in enumerate(plans):
                            check()
                            if index >= MAX_FILES:
                                raise ValueError('Plan discovery count limit exceeded.')
                            if re.fullmatch(r'Plan_[0-9a-f]{32}_' + digest + r'\.(json|txt|md)', entry.name):
                                name = 'plan/' + entry.name
                                result = read(Path(entry.path), name)
                                if result is not None and hashlib.sha256(result[0]).hexdigest() != digest:
                                    raise ValueError('Imported plan identity changed.')
                                if result is not None:
                                    include(Path(entry.path), name, result)
                                    found_plan = True
                if not found_plan:
                    record('plan', 'missing', 'No permitted imported plan matching saved identity is available.')
                check()
                for path, before in captured:
                    if _regular(path) != before:
                        raise ValueError('Evidence changed before publication; retry snapshot.')
                manifest = dict(version=1, kind=kind, batch_id=metadata['id'],
                    snapshot_utc=datetime.now(timezone.utc).isoformat(), partial_snapshot=partial,
                    notice='Redacted diagnostic copies; never approval authority. No source evidence modified.',
                    limits=dict(files=MAX_FILES, file_bytes=MAX_FILE, input_bytes=MAX_INPUT,
                                output_bytes=MAX_OUTPUT, seconds=MAX_SECONDS, traversal_depth=2,
                                json_structural_tokens=MAX_JSON_NODES),
                    files=list(records.values()))
                archive.writestr('manifest.json', json.dumps(_clean(manifest), ensure_ascii=False, indent=2))
            if stream.tell() > MAX_OUTPUT:
                raise ValueError('Diagnostic ZIP exceeds output byte limit.')
            stream.flush()
            os.fsync(stream.fileno())
            temporary_identity = _fingerprint(os.fstat(stream.fileno()))
        check()
        for directory, before in directories:
            safe_path(directory)
            info = directory.stat()
            if (info.st_dev, info.st_ino) != before:
                raise ValueError('Evidence directory identity changed before publication.')
        for path, before in captured:
            if _regular(path) != before:
                raise ValueError('Evidence changed before publication; retry snapshot.')
        if _regular(temporary) != temporary_identity:
            raise ValueError('Temporary ZIP identity changed before publication.')
        # link() is atomic and fails if the destination exists on POSIX and NTFS.
        # Never replace an existing export, even when UUID generation collides.
        for _ in range(10):
            check()
            published = destination / (kind.title() + '_Diagnostics_' + uuid.uuid4().hex + '.zip')
            try:
                os.link(temporary, published)
                break
            except FileExistsError:
                published = None
        if published is None:
            raise ValueError('Diagnostic filename collision limit reached.')
        try:
            check()
            safe_path(published)
            info = published.stat()
            if ((info.st_dev, info.st_ino) != temporary_owner or
                    info.st_size != temporary_identity[4] or info.st_mtime_ns != temporary_identity[5]):
                raise ValueError('Published ZIP identity changed.')
        except Exception:
            published.unlink(missing_ok=True)
            raise
        return published
    finally:
        if temporary_owner is not None:
            try:
                info = temporary.lstat()
                if (info.st_dev, info.st_ino) == temporary_owner:
                    temporary.unlink()
            except FileNotFoundError:
                pass
