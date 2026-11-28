"""Technical preflight and deterministic focused runner regressions (no agents)."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from auto_coding import final_verification as verification, plan_audit, simple_run, windows_sandbox
import ui06_focused as focused


def policy(count=6, seconds=7200):
    return {'test_commands': [['python', '-B', 'tests/ui06_focused.py', group]
                              for group in list(focused.GROUPS)[:count]],
            'timeout_seconds': seconds, 'minimum_tests': count,
            'session_coverage': {'rules': [{'id': 'source', 'paths': ['src/*', 'tests/*'],
                                           'suite_indices': list(range(1, count + 1)),
                                           'reason': 'All approved groups remain mandatory'}],
                                 'minimum_tests_per_suite': [1] * count,
                                 'mandatory_security_suites': [2, 4] if count >= 4 else [1]}}


class SessionPreflightTests(unittest.TestCase):
    def test_valid_six_groups_budget_and_separate_host_overhead(self):
        result = verification.validate_session_policy(policy(), Path.cwd())
        self.assertTrue(result['valid'])
        self.assertEqual(result['command_seconds'], 43200)
        self.assertEqual(result['host_timeout_seconds'], 44700)

    def test_exact_boundary_is_valid(self):
        result = verification.validate_session_policy(policy(seconds=14400), Path.cwd())
        self.assertTrue(result['valid'])
        self.assertEqual(result['command_seconds'], 86400)
        self.assertEqual(result['host_timeout_seconds'], 87900)

    def test_ten_times_14400_rejected_with_structured_correction(self):
        value = policy()
        value['test_commands'] += copy.deepcopy(value['test_commands'][:4])
        value['timeout_seconds'] = 14400
        result = verification.validate_session_policy(value, Path.cwd())
        self.assertFalse(result['valid'])
        self.assertEqual(result['diagnostics'][0]['check'], 'session_deadline')
        self.assertIn('Reduce', result['diagnostics'][0]['correction'])

    def test_coverage_minimum_and_mandatory_indices_fail_closed(self):
        for change in ({'minimum_tests_per_suite': [1]}, {'mandatory_security_suites': [7]},
                       {'mandatory_security_suites': [2, 2]}, {'minimum_tests_per_suite': [0] * 6}):
            value = policy()
            value['session_coverage'].update(change)
            with self.subTest(change=change):
                self.assertFalse(verification.validate_session_policy(value, Path.cwd())['valid'])

    def test_unsupported_host_and_parent_paths(self):
        for argument in ('Z:\\outside\\test.py', '..\\outside.py', '../outside.py', 'bad\x00path'):
            value = policy()
            value['test_commands'][0][2] = argument
            with self.subTest(argument=argument):
                self.assertFalse(verification.validate_session_policy(value, Path.cwd())['valid'])

    def test_malformed_argv_returns_diagnostic(self):
        for commands in ('python test.py', [[]], [['python', None]], [['python', True]]):
            value = policy()
            value['test_commands'] = commands
            with self.subTest(commands=commands):
                result = verification.validate_session_policy(value, Path.cwd())
                self.assertFalse(result['valid'])
                self.assertTrue(result['diagnostics'][0]['correction'])

    def test_future_test_file_needs_no_probe_or_execution_and_policy_unchanged(self):
        value = policy()
        value['test_commands'][0][2] = 'tests/not_created_until_later.py'
        before = copy.deepcopy(value)
        with patch.object(Path, 'is_file', side_effect=AssertionError('file probe')), patch.object(
                simple_run, 'call', side_effect=AssertionError('execution')):
            self.assertTrue(verification.validate_session_policy(value, Path.cwd())['valid'])
        self.assertEqual(value, before)
        self.assertEqual(verification.verification_policy(value), verification.verification_policy(before))

    def test_invalid_budget_stops_audit_and_launch_before_scratch_or_agents(self):
        value = policy(seconds=14400)
        value['test_commands'] += copy.deepcopy(value['test_commands'][:4])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan = root / 'plan.json'
            plan.write_text(json.dumps({'tasks': [{'id': 'one', 'prompt': 'Create tests/later.py',
                                                  'test_commands': [['python', '-B', 'tests/later.py']]}],
                                        'final_verification': value}))
            with patch.object(simple_run, 'safe_repo') as safe, patch.object(simple_run, 'prepare_review') as scratch:
                with self.assertRaisesRegex(simple_run.PilotError, '86400'):
                    plan_audit.audit_inputs(simple_run, plan, root, model='fixture')
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(simple_run.PilotError, '86400'):
                    simple_run.run(plan, root, root / 'logs', execute=lambda *a: self.fail('agent'))
                safe.assert_not_called()
                scratch.assert_not_called()

    def test_guest_path_error_precedes_authorization_and_audit_snapshot(self):
        value = policy()
        value['test_commands'][0][2] = 'Z:\\unmapped.py'
        with patch.object(plan_audit, 'load_evidence') as evidence:
            with self.assertRaisesRegex(simple_run.PilotError, 'preflight'):
                plan_audit.authorize(simple_run, 'approval', Path.cwd(), 'sha', [], value)
            evidence.assert_not_called()
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / 'plan.json'
            plan.write_text(json.dumps({'tasks': [{'id': 'one', 'prompt': 'Create tests/later.py',
                                                  'test_commands': [['python', '-B', 'tests/later.py']]}],
                                        'final_verification': value}))
            with patch.object(plan_audit, 'snapshot') as snapshot, self.assertRaisesRegex(
                    simple_run.PilotError, 'preflight'):
                plan_audit.audit_inputs(simple_run, plan, Path.cwd(), model='fixture')
            snapshot.assert_not_called()

    def test_valid_preflight_retains_approval_identity(self):
        value = verification.verification_policy(policy())
        digest = verification.policy_sha256(value)
        simple_run.validate_final_preflight(value, Path.cwd())
        self.assertEqual(verification.policy_sha256(value), digest)

    def test_missing_session_coverage_is_rejected_before_sandbox_workflow(self):
        value = policy()
        del value['session_coverage']
        with patch.dict(os.environ, {'AUTOCODING_FINAL_TEST_BACKEND': 'windows-sandbox'}):
            with self.assertRaisesRegex(simple_run.PilotError, 'session_coverage'):
                simple_run.validate_final_preflight(value, Path.cwd())
        with patch.dict(os.environ, {'AUTOCODING_FINAL_TEST_BACKEND': 'mxc'}):
            with self.assertRaisesRegex(simple_run.PilotError, 'session_coverage'):
                simple_run.validate_final_preflight(value, Path.cwd(), sandbox_required=True)

    def test_mapped_absolute_repository_path_and_python_interpreter(self):
        value = policy()
        value['test_commands'][0][2] = str(Path.cwd() / 'tests' / 'future_test.py')
        self.assertTrue(verification.validate_session_policy(value, Path.cwd())['valid'])

    def test_final_adapter_reuses_path_preflight_before_package_or_allocation(self):
        value = policy()
        value['test_commands'][0][2] = 'Z:\\unmapped.py'
        with patch.object(Path, 'mkdir') as allocate, patch.object(windows_sandbox, 'package_source') as package:
            with self.assertRaises(windows_sandbox.ControllerTestEnvironmentError) as caught:
                windows_sandbox.run_session(value['test_commands'], Path.cwd(), Path.cwd().parent / 'logs',
                                            value['timeout_seconds'], selection={}, git=None,
                                            expected_head='a' * 40, expected_branch='feature/fixture', policy=value,
                                            session_run_id='fixture', invocation='fixture')
            allocate.assert_not_called()
            package.assert_not_called()
        self.assertFalse(caught.exception.process_started)
        self.assertTrue(caught.exception.cleanup_confirmed)
        self.assertTrue(caught.exception.details['diagnostics'][0]['correction'])


class RunnerValidationTests(unittest.TestCase):
    @staticmethod
    def example_suite():
        return unittest.TestSuite([unittest.FunctionTestCase(lambda: None, description='fixture')])

    def test_exact_group_names_and_recovery_membership(self):
        self.assertEqual(list(focused.GROUPS), ['audit', 'sandbox', 'recovery', 'github-security', 'desktop', 'integration'])
        self.assertEqual(len(focused.GROUPS['recovery']), 14)
        self.assertIn('test_process_runner', focused.GROUPS['github-security'])

    def test_unknown_group_rejected_without_loading(self):
        with patch.object(unittest.TestLoader, 'loadTestsFromName') as load:
            with self.assertRaisesRegex(ValueError, 'Unknown'):
                focused.load_group('unknown')
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(focused.main(['unknown']), 2)
            load.assert_not_called()

    def test_import_failure_and_missing_named_case_rejected(self):
        for name in ('test_ui06_nonexistent_module', __name__ + '.RunnerValidationTests.test_missing_case'):
            with self.subTest(name=name), patch.dict(focused.GROUPS, {'fixture': (name,)}):
                with self.assertRaisesRegex(ValueError, 'Cannot load'):
                    focused.load_group('fixture')

    def test_empty_suite_rejected(self):
        with patch.dict(focused.GROUPS, {'fixture': ('empty',)}), patch.object(
                unittest.TestLoader, 'loadTestsFromName', return_value=unittest.TestSuite()):
            with self.assertRaisesRegex(ValueError, 'Empty'):
                focused.load_group('fixture')

    def test_duplicate_ids_rejected(self):
        with patch.dict(focused.GROUPS, {'fixture': ('one', 'two')}), patch.object(
                unittest.TestLoader, 'loadTestsFromName', side_effect=lambda _: self.example_suite()):
            with self.assertRaisesRegex(ValueError, 'Duplicate'):
                focused.load_group('fixture')

    def test_real_runner_propagates_failure_error_and_skip(self):
        def failure():
            self.fail('expected fixture failure')
        def error():
            raise RuntimeError('expected fixture error')
        def skip():
            raise unittest.SkipTest('host-only capability unavailable')
        for function, label in ((failure, 'FAILED'), (error, 'FAILED'), (skip, 'skipped=1')):
            output = io.StringIO()
            suite = unittest.TestSuite([unittest.FunctionTestCase(function)])
            with patch.object(focused, 'load_group', return_value=suite), contextlib.redirect_stderr(output):
                self.assertEqual(focused.main(['audit']), 1)
            self.assertIn('Ran 1 test', output.getvalue())
            self.assertIn(label, output.getvalue())

    def test_fixture_backend_isolation_and_restoration_with_real_runner(self):
        def fixture():
            self.assertNotIn('AUTOCODING_FINAL_TEST_BACKEND', os.environ)
            with patch.dict(os.environ, {'AUTOCODING_FINAL_TEST_BACKEND': 'windows-sandbox'}):
                self.assertEqual(os.environ['AUTOCODING_FINAL_TEST_BACKEND'], 'windows-sandbox')
        suite = unittest.TestSuite([unittest.FunctionTestCase(fixture)])
        with patch.dict(os.environ, {'AUTOCODING_FINAL_TEST_BACKEND': 'windows-sandbox'}), patch.object(
                focused, 'load_group', return_value=suite), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(focused.main(['audit']), 0)
            self.assertEqual(os.environ['AUTOCODING_FINAL_TEST_BACKEND'], 'windows-sandbox')


if __name__ == '__main__':
    unittest.main()
