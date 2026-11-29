# UI06 technical validation and focused verification

This checkout started at corrected UI05 `c794c7bd`. Policy validation precedes
audit reservation/reviewer scratch and implementation launch. Sandbox session
validation uses the same argv mapper as final execution, checks the approved
coverage declarations, and does not import tests, execute target commands or
require future task-created test files to exist. Existing approval identity
serialization is unchanged for valid policies.

The combined command deadline is `timeout_seconds * command_count`, at most
86400 seconds. Host orchestration has a separate existing 1500-second allowance.
Six commands at 7200 seconds consume 43200 command seconds and 44700 host
seconds. Six at 14400 meet the boundary; ten at 14400 fail before audit/agents.
Policy failures retain the ValueError/PilotError contracts and carry structured
check/message/correction diagnostics. They are preflight blockers, not evidence
of a code/test failure or authorization to repair code.

Run each approved group separately in the final Sandbox session:

```text
python -B tests/ui06_focused.py audit
python -B tests/ui06_focused.py sandbox
python -B tests/ui06_focused.py recovery
python -B tests/ui06_focused.py github-security
python -B tests/ui06_focused.py desktop
python -B tests/ui06_focused.py integration
```

Group membership is explicit in the test entry point. The runner rejects unknown
groups, loading errors, missing cases, empty required suites and duplicate IDs.
Every named selection must contribute cases. The controller's approved per-suite
and aggregate minimums remain the quantitative coverage gate. A real unittest
runner reports counts, failures, errors and skips; any skip makes the entry point
nonzero as well as remaining subject to the controller's no-skips gate.

The entry point puts this target's real src/tests on sys.path, uses its current
interpreter (including guest embedded Python), and only isolates the inherited
final-backend variable for nested test fixtures. Tests exercising Windows Sandbox
explicitly select that backend. Node/Git fixtures use the actual guest tools;
there is no host execution fallback. Trusted startup scripts and production
backend defaults are unchanged. Missing platform capabilities block formal
verification.

At this foundation checkpoint, later-task modules such as
`test_ui06_plan_repair` are intentionally absent. The audit group therefore stops
with a loading error until those tasks supply them. Host fixture checks do not
certify a real Windows Sandbox session, and no full CI or six-group completion
is claimed here.

## Foundation checkpoint checks

Commands below used the real target `src` and `tests` on `PYTHONPATH`.

| Actual argv command | Result |
| --- | --- |
| `python -B -m unittest discover -s tests -p test_ui06_preflight.py -v` | Final: 20 tests, exit 0, no skips. During development: 17 passed; then 19 with one fixture setup failure (exit 1); corrected 19 passed; both subsequent 20-test runs passed. |
| `python -B -m unittest discover -s tests -p test_final_verification.py -v` | Final: 37 tests, exit 0, no skips. Initial run: 37 tests, 2 failures and 34 errors, exit 1, no skips; inherited Sandbox backend hit unavailable registered Sandbox package. Explicit fixture isolation corrected that environment dependency. |
| `python -B -m unittest discover -s tests -p test_windows_sandbox.py -v` | Both runs: 35 tests, exit 0, no skips; injected adapter/controller fixtures, not a live VM certification. |
| `python -B -m unittest discover -s tests -p test_plan_audit.py -v` | 42 tests, exit 0, no skips. |
| `python -B -m unittest test_final_verification.FinalVerificationTests.test_new_json_uses_a_focused_checks_b_commit_then_one_final_suite -v` | 1 test, exit 0, no skips after fixture isolation. |
| `python -B -m unittest test_windows_sandbox.AdapterTests.test_adapter_invokes_phase3_session_and_returns_real_suite_output test_windows_sandbox.AdapterTests.test_host_timeout_and_process_failure_rejected test_final_verification.FinalVerificationTests.test_successful_completed_resume_reuses_valid_final_evidence -v` | 3 tests, exit 0, no skips after final budget/resume adjustments. |
| `python -B tests/ui06_focused.py audit` | Both attempts: exit 2, no tests executed; required later-task module `test_ui06_plan_repair` is absent. |

The intermediate preflight failure was a new audit fixture missing its required
task-focused command. Supplying that explicit command let the test reach the
intended unmapped-path preflight assertion. No assertions were weakened.

## UI06-07 continuation validation

Task base: `045e38af9a4164498a1ad9f827e7ad78aeeda1bd` (UI06-06).
Run-entry `019da4361ae114357f0ea1bcae410579ff72cf90`, UI06-03
`906e3278c31aac8853a2355fb7a6bc84ceeb32af`, and UI05 `c794c7bd`
were each verified as ancestors with `git merge-base --is-ancestor` (exit 0).
The entry tree was clean. No target history, controller evidence or production
defaults were changed. Earlier checkpoint notes above remain historical.

Changed paths in this task:

- `tests/test_ui06_integration.py`: new bridge/CLI journeys and group discovery.
- `tests/desktop_ui_harness.cjs`: stronger draft notice and stale-warning checks.
- `docs/ui06-validation.md`: this continuation's results and smoke procedure.

| Locked area | Evidence exercised |
| --- | --- |
| UI06-01 technical preflight | Invalid JSON and 10 x 14400 rejected before model calls; existing 20-case preflight module checks scope, mapping, budgets and explicit inherited-backend isolation/restoration. |
| UI06-02 plan correction | Real desktop saved medium audit effort; REVISE, rewrite, fresh independent exact-byte approval; BLOCK, exhaustion, Stop and unsupported effort fail closed. Original/imported JSON and audit artifacts remain unchanged. Legacy High/default and non-High resume regression retained. |
| UI06-03 Sandbox repair | Real three-task A/B checkpoints, then a real disposable four-test failure; controlled trusted-adapter receipt boundary; same frozen A/B profiles repair/review; fresh complete four-test pass. Forged receipt, integrity failure, timeout, uncertain cleanup, out-of-scope repair and B rejection cannot complete. |
| UI06-04 publication | Native consent plus actual eligibility/history scanning and one literal push to a disposable bare local remote only after fresh verification; exact remote SHA/tree checked; remote race blocks push; completed resume sends no duplicate push. |
| UI06-05 repository UI | Publication journey selects a feature branch through the bridge from a local-only non-default exact base; original base ref preserved; opt-out leaves no remote. Existing exact-ref/publication regression retained. |
| UI06-06 Configuration | Real create/save/reopen and saved model settings; DOM draft has one local pending-save notice, clears obsolete warnings on Save/poll/reopen; genuine missing batch blocks. DOM checks readable labels, non-High effort and repair statuses. |
| UI06-07 integration/recovery | Automatic start once, unchanged original task count, separate repair checkpoint, local Batch Storage/ZIPs, completed resume and crash after durable repair A without duplicate audit/A/checkpoints. |

All six fixed groups load real cases without missing suites, duplicate IDs or
declared skips. Discovery counts: audit **130**, sandbox **143**, recovery **97**,
github-security **177**, desktop **189**, integration **93**. These are discovery
counts, not claims that the six groups have run or passed in a fresh guest.
Membership in `tests/ui06_focused.py` is unchanged.

The fixture runs actual disposable unittest commands, Git commits and a local
bare push. Child Popen and model replies are doubles; Sandbox compatibility and
adapter/receipt storage are controlled doubles with exact head/branch/policy/
selection/run/invocation checks. Authorization, preflight, scope, independent
reviews, durable state and publication decisions are production code. No real
GitHub/model call or live Sandbox certification is claimed.

All commands below used the checkout's configured Python and real target
`src`/`tests`. No invocation reported a skip.

| Actual argv command | Result |
| --- | --- |
| `python -B -m unittest discover -s tests -p test_ui06_integration.py -v` | Final: **19 tests passed**, exit 0, 828.784s. Initial: 13 tests, exit 1, three fixture errors from unpacking the runner's three-value result as two. Expanded: 19 tests, exit 1, one error because the deferred CLI fixture expected a return code for a propagated forged-receipt `ValueError`. Corrected to assert the exact validation exception plus no repair/completion. |
| `python -B -m unittest discover -s tests -p test_dashboard_acceptance.py -v` | 34 tests passed, exit 0. |
| `python -B -m unittest discover -s tests -p test_run_launcher.py -v` | 16 tests passed, exit 0. |
| `python -B -m unittest discover -s tests -p test_run_lifecycle.py -v` | 17 tests passed, exit 0. |
| `python -B -m unittest discover -s tests -p test_ui06_preflight.py -v` | 20 tests passed, exit 0. Includes explicit inherited fixture-backend isolation/restoration. |
| `python -B -m unittest discover -s tests -p test_ui06_plan_repair.py -k legacy_high -v` | 1 test passed, exit 0. |
| `python -B -m unittest discover -s tests -p test_ui06_sandbox_repair.py -k fail_fix_independent -v` | 1 test passed, exit 0. |
| `python -B -m unittest discover -s tests -p test_ui06_github.py -k local_only_base -v` | 1 test passed, exit 0. |
| `python -B -m unittest discover -s tests -p test_ui06_desktop.py -k batch_create_save -v` | 1 test passed, exit 0. |
| `python -B -m unittest discover -s tests -p test_desktop_ui.py -v` | 4 tests passed, exit 0. Includes compact two-section Configuration structure. |
| `python -B -m unittest discover -s tests -p test_ui06_integration.py -k all_six -v` | 1 test passed, exit 0; discovery counts above. |
| `python -B -m unittest discover -s tests -p test_ui06_integration.py -k revise_auto -v` | 1 test passed, exit 0 after correcting tuple unpacking. |
| `python -B -m unittest discover -s tests -p test_ui06_integration.py -k optional_publication -v` | First: 1 failure, exit 1; `read_text()` normalized CRLF in a new immutable-receipt assertion. Corrected to exact UTF-8 byte comparison; rerun: 1 test passed, exit 0. |
| `python -B -m unittest discover -s tests -p test_ui06_integration.py -k forged_failure -v` | 1 test passed, exit 0. Explicitly asserts the existing propagated `ValueError` contract and no repair/completion; actual CLI process exits nonzero on that validation error. |

### Manual live smoke (controller/operator only)

Use a disposable target and separate local batch on a supported Windows host
with trusted Sandbox startup and authenticated model catalog. Create an
unpublished non-default base and select a new feature branch from its exact
local ref. Create a batch: verify the one pending-save notice; Save, poll and
reopen. Save a supported medium/low audit effort and distinct A/B profiles.
Import a small plan requiring REVISE; inspect exact audit/rewrite/re-audit
model/effort and revised bytes. Confirm one automatic Start. Let original
tasks checkpoint, obtain an actual verified failed Sandbox receipt, independently
review the scoped repair and run a fresh complete session. Check original base,
JSON, failed receipt and original checkpoints remain unchanged; inspect local
ZIPs. Exercise Stop/reopen and opt-out. Only with explicit publication consent,
verify a disposable destination receives approved source/tests/docs and the
exact final SHA, without batch artifacts or credentials. The final controller
must run all six approved groups in fresh Windows Sandbox and verify actual
receipts before reporting final Sandbox success.
