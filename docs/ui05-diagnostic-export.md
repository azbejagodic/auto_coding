# UI05 diagnostic ZIP export

The existing Download Fix / Log and Download Logs buttons publish diagnostic
ZIPs without a dialog for validated saved batches. The destination is the
originating batch's `04_Exports`, including when another batch is selected for
future work. Names are `Audit_Diagnostics_<uuid>.zip` and
`Run_Diagnostics_<uuid>.zip`. Legacy storage retains its supported JSON Save As
workflow. The dashboard markup and labels are unchanged.

The ZIP contains `manifest.json` and redacted copies under `evidence/`.
Discovery uses controller record names, known attempt artifact names, explicit
controller evidence references, imported plans bound by their SHA-256, and
allowlisted Sandbox diagnostic receipts. Nested audit records are supported.
Source repositories, Sandbox input directories, request/input mappings, source
packages, private keys, credentials, scratch and restricted prompts are excluded.
Raw agent traces are excluded because they can embed restricted prompts. Their
answer/verdict and controller timeline evidence remain eligible.

The manifest records included, missing, excluded, truncated and changed files,
source/export hashes and sizes for included files, source modification times,
snapshot UTC, batch identity, and whether the snapshot is partial. Active or
uncertain execution is marked partial. Copies do not authorize approval or
resume, and source evidence and approval hashes are never rewritten.

Bounds are 512 inventory records, 32 MiB per input file, 128 MiB cumulative
input, 160 MiB ZIP output, two directory levels below the log root, and 30
seconds. JSON processing also limits structural punctuation to 100,000 and
object depth to 64 to bound parser/redaction memory; only discovery metadata is
retained between files. Oversized or malformed files are omitted whole with an
explicit manifest reason. File-count, time, publication and identity failures
abort visibly without claiming a successful export. A changing file can be
omitted during capture; a later detected change aborts the snapshot.

ZIP members are written incrementally to an exclusively created temporary file,
flushed and synced, then published with an atomic exclusive hard link. Existing
exports and existing temporary files are never overwritten. Filesystems without
hard-link support report an export error. Links, hard-linked evidence, reparse
points, unsafe names, traversal, conflicting identities, descriptor swaps and
directory replacement are rejected. Temporary files created by the exporter
are removed while their original path/identity remains available; if an external
actor moves the export directory, an unpublished temporary may remain in that
moved directory. Recovery does not search or delete arbitrary directories.

## Actual focused checks on this Windows target

All four configured commands were run:

| Command | Actual result |
| --- | --- |
| `python -B -m unittest discover -s tests -p test_desktop_reader.py -v` | 21 tests: 13 passed, 6 failed, 2 skipped (symlink privileges unavailable). |
| `python -B -m unittest discover -s tests -p test_diagnostic_export.py -v` | Final configured run: 16 passed. Initial failures exposed the Windows lstat/fstat ctime difference and a fixture attempting to move an open Windows directory; both were corrected. |
| `python -B -m unittest discover -s tests -p test_desktop_bridge.py -v` | 41 passed. |
| `python -B -m unittest discover -s tests -p test_dashboard_acceptance.py -v` | 29 tests: 23 passed, 6 failed. |

Reader failures concern the existing UI harness/markup contract, including the
harness accessing a nonexistent `attempts` element. An AST comparison confirmed
the dashboard HTML is exactly equal to `HEAD`; no UI tests were weakened.

Acceptance failures occur in lifecycle journeys before the export assertions.
A targeted diagnostic reproduction of
`test_cli_audit_gui_start_same_evidence`, using the `HEAD` Bridge loaded in memory,
also failed before any fixture model calls. Its captured CLI output reported:
`Windows Sandbox startup compatibility failed before coding: Trusted package validation failed`
and `Expected one registered Windows Sandbox package.` Trusted startup tooling
was left intact. These checks therefore do not establish successful live Sandbox
startup, checkpoints or final verification on this host.

After the final shared redaction changes, affected legacy tests were rerun:

- `python -B -m unittest discover -s tests -p test_desktop_reader.py -k export -v`: 2 passed, 1 skipped.
- `python -B -m unittest discover -s tests -p test_desktop_bridge.py -k download -v`: 3 passed.
- `python -B -m unittest discover -s tests -p test_desktop_bridge.py -k exports -v`: 1 passed.
- `python -B -m unittest discover -s tests -p test_diagnostic_export.py -k strict_json -v`: 1 passed after adding nonfinite-number rejection.
- `python -B -m unittest discover -s tests -p test_diagnostic_export.py -k legacy_named_storage -v`: 1 passed after final legacy audit-root compatibility review.
- `python -B -m unittest discover -s tests -p test_diagnostic_export.py -k bridge_one_click -v`: 1 passed after that audit-root change.

The diagnostic tests validate ZIP CRCs and manifest/member/hash consistency,
completed/stopped/failed/active/historical snapshots, failed audits, plan binding,
automatic discovery, redaction without source mutation, malformed/binary/oversize
input, resource limits, collision preservation, permission failures, links,
descriptor swaps, changed files and changed batch/directory identities. Sandbox
receipts in these tests are synthetic fixtures. No full suite, pushes, merges,
history changes or changes to trusted Sandbox tooling were performed.
