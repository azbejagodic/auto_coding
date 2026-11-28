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
