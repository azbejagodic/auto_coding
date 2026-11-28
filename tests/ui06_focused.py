"""Ordinary unittest entry point for the six approved UI06 verification groups."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tests')]

GROUPS = {
    'audit': ('test_ui06_preflight', 'test_ui06_plan_repair', 'test_plan_audit',
              'test_launch_preflight', 'test_workflow_preflight'),
    'sandbox': ('test_ui06_sandbox_repair', 'test_final_verification', 'test_windows_sandbox',
                'test_source_integrity', 'test_controller_test_sandbox'),
    'recovery': (
        'test_attempt_recovery', 'test_git_resume', 'test_review_corrections',
        'test_review_recovery.AgentCallBudgetTests', 'test_review_recovery.ObservedTokenBudgetTests',
        'test_review_recovery.ReviewRecoveryTests.test_changed_plan_and_head_reject_resume',
        'test_review_recovery.ReviewRecoveryTests.test_changed_staged_diff_rejects_resume',
        'test_review_recovery.ReviewRecoveryTests.test_changed_test_evidence_rejects_resume',
        'test_review_recovery.ReviewRecoveryTests.test_codex_a_changed_head_never_becomes_review_ready',
        'test_review_recovery.ReviewRecoveryTests.test_completed_run_cannot_receive_stop_and_resume_makes_no_agent_calls',
        'test_review_recovery.ReviewRecoveryTests.test_confirmed_reviewer_timeout_retries_only_b',
        'test_review_recovery.ReviewRecoveryTests.test_exhaustion_survives_restarts_and_explicit_grant_is_only_one_call',
        'test_review_recovery.ReviewRecoveryTests.test_failed_tests_do_not_erase_prior_reviewer_feedback',
        'test_review_recovery.ReviewRecoveryTests.test_cooperative_stop_during_task_retains_approval_then_resumes'),
    'github-security': ('test_ui06_github', 'test_github_workspace', 'test_sensitive_paths',
                        'test_reviewer_permissions', 'test_process_runner', 'test_run_ownership',
                        'test_test_process_safety', 'test_python_environment'),
    'desktop': ('test_ui06_desktop', 'test_batch_storage', 'test_dashboard_configuration',
                'test_desktop_control', 'test_desktop_bridge', 'test_desktop_ui',
                'test_desktop_reader', 'test_diagnostic_export'),
    'integration': ('test_ui06_integration', 'test_dashboard_acceptance', 'test_run_launcher',
                    'test_run_lifecycle', 'test_metrics'),
}


def cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from cases(item)
        else:
            yield item


def load_group(group, *, loader=None):
    if group not in GROUPS:
        raise ValueError('Unknown UI06 group: ' + group)
    loader = loader or unittest.TestLoader()
    suite, seen = unittest.TestSuite(), set()
    for name in GROUPS[group]:
        loaded = loader.loadTestsFromName(name)
        if loader.errors:
            raise ValueError('Cannot load required UI06 tests: ' + '\n'.join(loader.errors))
        tests = list(cases(loaded))
        if not tests:
            raise ValueError('Empty required UI06 suite: ' + name)
        for test in tests:
            ident = test.id()
            if isinstance(test, unittest.loader._FailedTest):
                raise ValueError('Missing required UI06 test: ' + ident)
            if ident in seen:
                raise ValueError('Duplicate UI06 case ID: ' + ident)
            seen.add(ident)
        suite.addTests(tests)
    if suite.countTestCases() < len(GROUPS[group]):
        raise ValueError('Insufficient UI06 group coverage')
    return suite


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in GROUPS:
        print('Usage: ui06_focused.py {' + ','.join(GROUPS) + '}', file=sys.stderr)
        return 2
    # Nested workflow fixtures choose their own backend. The outer controller's
    # actual Sandbox policy remains untouched in its separate process.
    with patch.dict(os.environ):
        os.environ.pop('AUTOCODING_FINAL_TEST_BACKEND', None)
        try:
            suite = load_group(argv[0])
        except (ValueError, ImportError, AttributeError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
        result = unittest.TextTestRunner(verbosity=2).run(suite)
    # Report real skips through unittest; they cannot certify a Sandbox pass.
    return 0 if result.wasSuccessful() and not result.skipped else 1


if __name__ == '__main__':
    raise SystemExit(main())
