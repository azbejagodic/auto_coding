# UI05 integration validation

Validation on the Windows UI05 target, 2026-11-28. The checkout started clean at
`416ba27` (UI05-06); `git merge-base --is-ancestor e86d267 HEAD` returned 0.
Only allowed desktop, test and UI05 documentation files were changed. No trusted
Sandbox tooling, security modules, final verification policy, stable controller
checkout, Git history or remote was changed. No full repository suite was run;
the designated final CI command remains controller-owned after approved commits.

## Launch and use

Start with the target's feature branch already checked out and its worktree clean:

```powershell
python -m auto_coding.desktop_app --repo PATH
```

The app opens Configuration. Startup restores saved batch/model choices and
discovers the authenticated local CLI's model catalog; it never launches an
audit or run. Unavailable saved models/efforts require explicit review and Save.
Plan Audit reasoning remains High. Model preferences are independent of the
per-plan authorization and of the selected batch.

Choose a storage parent (normally the current user's redirected Desktop under
`AutoCoding`). Enter a batch name, use New Batch to create it, then Save in Batch
Storage. To use an existing batch, enter its name under the selected parent and
Save. Names must be 1–120 characters, without paths, traversal, control characters,
Windows reserved devices, leading/trailing spaces or a trailing period. Existing
batches are never overwritten. Parent/name edits and New Batch remain drafts
until Save. Both configuration sections use the same Save button presentation;
there is no Active Batch display or old configuration/branch/publication panel.

Save Models & Reasoning, then Browse for a JSON plan on Dashboard. The app imports
the exact bytes into `01_Plans`, binds the saved choices to that plan and target,
and requires audit approval separately. Audit logs use `02_Audit`; runs use
`03_Runs`. Start Audit requires native confirmation. Only a newly completed,
verified APPROVE audit in this session can request automatic Start, with another
native confirmation and fresh identity/configuration/cleanup checks. Declining,
stopping, changed inputs, malformed/nonapproved evidence, uncertain cleanup or
missing dialogs prevents automatic launch. The ticket is consumed once and is
never restored on startup. Historical approval alone cannot auto-launch.

During an armed audit, Stop cancels automatic Start. The read-only audit finishes
normally; the app does not terminate its process. During a run, Stop retains the
existing persisted identity and cooperative checkpoint behavior. A stopped run
requires explicit Resume and native confirmation. Approved checkpoints remain
local. CLI audit/start/resume remain supported.

Download Fix / Log and Download Logs produce exclusive diagnostic ZIPs in the
originating batch's `04_Exports`, even after another batch is selected. Names are
`Audit_Diagnostics_<uuid>.zip` and `Run_Diagnostics_<uuid>.zip`. Read `manifest.json`
for included/missing/excluded/changed files and partial-snapshot status. Evidence
copies are redacted, never approval authority. Restricted prompts, credentials,
source packages and arbitrary repository contents are excluded. Original evidence
is unchanged. Existing exports are not replaced. Unsupported publication or
identity failures produce an error. Legacy logs retain JSON Save As behavior.
See [diagnostic export details](ui05-diagnostic-export.md).

## Actual focused commands

The seven configured commands were executed as subprocess argv lists with
`shell=False`. The initial batch ran independent commands concurrently. The
acceptance command was rerun after the desktop Stop changes; unchanged passing
storage, catalog/configuration, export and Sandbox checks were not rerun.

| Command | Actual result |
| --- | --- |
| `python -B -m unittest discover -s tests -p test_dashboard_acceptance.py -v` | Exit 1. Post-change run: 33 tests, 25 passed, 8 failed in 424.269s. The additional BLOCK-to-ZIP test was added after this process loaded the file and passed separately below. Initial run also failed in the six existing execution journeys. |
| `python -B -m unittest discover -s tests -p test_desktop_ui.py -v` | Exit 0, 4 passed; final affected rerun: 4 passed in 0.242s. |
| `python -B -m unittest discover -s tests -p test_dashboard_configuration.py -v` | Exit 0, 27 passed in 0.564s. |
| `python -B -m unittest discover -s tests -p test_batch_storage.py -v` | Exit 0, 15 passed in 0.737s. |
| `python -B -m unittest discover -s tests -p test_diagnostic_export.py -v` | Exit 0, 16 passed in 4.768s. |
| `python -B -m unittest discover -s tests -p test_trusted_sandbox_management.py -v` | Exit 0, 29 passed in 4.347s. |
| `python -B -m unittest discover -s tests -p test_windows_sandbox.py -v` | Exit 0, 35 passed in 95.038s. |

Additional focused commands during implementation:

- `python -B -m unittest discover -s tests -p test_dashboard_acceptance.py -k saved_ -v`:
  first run 4 tests, 3 failures (audit Stop gap plus two startup-blocked runs).
  After the Stop fix, 4 tests, 2 passed and 2 failures in 55.839s; both remaining
  failures expose the trusted Windows startup blocker below.
- `python -B -m unittest discover -s tests -p test_dashboard_acceptance.py -k stop -v`:
  exit 1, 9 tests, 7 passed and 2 failures in 135.529s. Cancellation/native-dialog/
  final-guard/spawn ordering and reservation cleanup cases passed. The two run
  execution journeys were blocked before coding by trusted startup validation.
- `python -B -m unittest discover -s tests -p test_dashboard_acceptance.py -k without_native -v`:
  exit 0, 1 passed in 14.830s; no automatic run without native dialogs.
- `python -B -m unittest discover -s tests -p test_dashboard_acceptance.py -k rejected_audit_exports -v`:
  initial fixture failed (unsupported REJECT verdict has no validated report).
  Corrected to the protocol's BLOCK decision; a subsequent assertion exposed
  that exported plans are reformatted/redacted copies. The final assertion checks
  the complete expected JSON with redacted prompts. Final exit 0, 1 passed in
  11.955s: CLI with fake executors -> BLOCK -> no run -> ZIP CRC/report/redacted plan.
- `python -B -m unittest discover -s tests -p test_desktop_bridge.py -k stop -v`:
  exit 0, 3 passed in 0.064s; ordinary run Stop still forwards the exact identity.

The eight failures in the post-change acceptance command were:

- `test_approval_arrives_during_active_run_is_revalidated_without_second_audit`
- `test_b_rejection_correction_and_stop_handoff_resume_without_replay`
- `test_cli_audit_gui_start_same_evidence`
- `test_download_permissions_paths_changed_opened_evidence_and_tampered_audit`
- `test_gui_audit_cli_start_reopen_exact_status_tasks_logs_and_exports`
- `test_saved_session_stopped_automatic_run_never_restarts`
- `test_saved_startup_automatic_run_local_checkpoints_final_result_and_zip`
- `test_selected_json_audit_once_native_start_three_checkpoints_completed`

Node `vm.Script` compilation of the changed `dashboard_acceptance_ui.cjs` also
returned 0. The complete tracked diff, empty staged diff and untracked validation
document were reviewed; `git diff --check` returned 0.

The new saved-session journeys use real disposable Git repositories, normal
batch/settings storage, actual CLI argument parsing, real audit validation,
launch reservations and native-dialog doubles. They assert imported plan/audit/
run association, trusted engine cwd/import path, no push argv or Git push, local
approved checkpoints, final result and diagnostic ZIP contents. The actual
embedded JavaScript runs in Node against a strict small DOM; acceptance snapshots
now reject missing nodes instead of inventing them, and the removed Attempts
reference was deleted. Tests also assert startup restores choices without launch,
matching Save buttons, removed controls, safe text, Stop cancellation and resume
gates. These headless checks do not establish native rendering or live Codex use.

## Infrastructure blocker and manual work still needed

The new complete-run and stopped-run tests reached the automatic runner launch,
but the CLI stopped before any fake A/B execution with:

```text
STOPPED: Windows Sandbox startup compatibility failed before coding:
Trusted package validation failed: ... Expected one registered Windows Sandbox package.
```

The new assertions include captured CLI output so this failure is visible.
No bypass, skip, weakened assertion or final-verification policy change was made.
Consequently this session cannot establish the full checkpoint -> final result ->
run ZIP journey on this host. Passing adapter/management tests use deterministic
doubles (plus focused native boundary probes), not proof of a real Sandbox session.

On a supported Windows host with the registered trusted Sandbox package, still:

1. Rerun the failing acceptance journeys without changing trusted startup checks.
2. Open the real pywebview/WebView2 window and check native file/folder selection,
   confirmation accept/decline, keyboard focus, scrolling, DPI and narrow layout.
3. Confirm redirected Desktop selection, persisted settings on restart, missing/
   replaced batches and permission-denied destinations with native dialogs.
4. Exercise authenticated real model discovery, read-only auditor/reviewer
   permissions, trusted Sandbox startup/cleanup/source-integrity receipts, local
   checkpoints and controller-designated final verification. Verify no push.
5. Inspect both ZIPs and their manifests after a real completed run and a stopped
   run; verify the original evidence is unchanged and no restricted content leaks.

No native UI, real Codex execution or successful live Sandbox execution is claimed.
