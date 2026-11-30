"""Mocked trusted adapter identities, never live Sandbox or model proof."""
import copy
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from auto_coding import simple_run as runner, sandbox_repair as repair, source_integrity
from auto_coding.final_verification import verification_policy
from auto_coding.desktop_control import DesktopController
import test_final_verification as fixtures
import test_windows_sandbox as sandbox_fixtures


FAILED = ("======================================================================\n"
          "FAIL: test_value (tests.test_app.ValueTests.test_value)\n"
          "----------------------------------------------------------------------\n"
          "Traceback (most recent call last):\n  File 'tests/test_app.py', line 9, in test_value\n"
          "    self.assertEqual(actual, 2)\nAssertionError: 1 != 2\n\n"
          "Ran 2 tests in 0.002s\n\nFAILED (failures=1)\n")
PROFILE = dict(model_a='authorized-a', model_b='authorized-b', reasoning_a='medium', reasoning_b='high')


class SandboxCorrectionTests(unittest.TestCase):
    git = fixtures.FinalVerificationTests.git
    write_plan = fixtures.FinalVerificationTests.write_plan
    state = fixtures.FinalVerificationTests.state
    events = fixtures.FinalVerificationTests.events
    advance = fixtures.FinalVerificationTests.advance

    def setUp(self):
        fixtures.FinalVerificationTests.setUp(self)
        self.document['final_verification'] = sandbox_fixtures.scoped_policy(fixtures.POLICY)
        self.document['final_verification']['sandbox_correction'] = {
            'max_rounds': 5, 'path_scope': 'original_changed_paths'}
        self.write_plan()
        self.outputs = [FAILED, fixtures.PASSED]
        self.receipts, self.observed = {}, []
        self.before_verification = None
        self.bad_receipt = False
        for context in (patch.dict(os.environ, {runner.windows_sandbox.BACKEND_ENV: 'windows-sandbox'}),
                patch.object(runner.windows_sandbox.trusted_sandbox_management, 'check_compatibility', return_value={}),
                patch.object(runner.windows_sandbox, 'run_session', side_effect=self.verify),
                patch.object(runner.windows_sandbox, 'saved_session_evidence', side_effect=self.saved)):
            context.start()
            self.addCleanup(context.stop)

    def verify(self, commands, repo, logs, timeout, **options):
        self.assertEqual(commands, self.document['final_verification']['test_commands'])
        self.assertEqual(options['expected_head'], self.git('rev-parse', 'HEAD'))
        self.assertEqual(options['selection']['finalCommit'], options['expected_head'])
        self.assertEqual(self.state()['completed'], [task['id'] for task in self.document['tasks']])
        if self.before_verification:
            self.before_verification(options)
        output = self.outputs.pop(0)
        if isinstance(output, BaseException):
            raise output
        if isinstance(output, runner._CallResult):
            return output
        result = sandbox_fixtures.verified_result(1 if 'FAILED (' in output else 0, output)
        result.windows_sandbox = 'windows-sandbox-' + f"{options['invocation']:032x}"
        identity = {key: copy.deepcopy(options[key]) for key in
                    ('expected_head', 'expected_branch', 'policy', 'selection', 'session_run_id', 'invocation')}
        self.receipts[result.windows_sandbox] = (identity, result)
        self.observed.append(identity)
        return result

    def saved(self, logs, receipt, **options):
        if self.bad_receipt:
            raise ValueError('Forged receipt')
        identity, result = self.receipts[receipt]
        self.assertEqual(options['head'], identity['expected_head'])
        self.assertEqual(options['branch'], identity['expected_branch'])
        self.assertEqual(options['policy'], identity['policy'])
        self.assertEqual(options['selection'], identity['selection'])
        self.assertEqual(options['run_id'], identity['session_run_id'])
        self.assertEqual(options['invocation'], identity['invocation'])
        self.assertEqual(options['integrity_verdict'], result.source_integrity)
        if result[0] and not options.get('allow_failure'):
            raise ValueError('Not a passing receipt')
        return [result[1]]

    def run_fake(self, fake=None, **options):
        options = PROFILE | {'timeout': 30} | options
        return fixtures.FinalVerificationTests.run_fake(self, fake or fixtures.Executor(), **options)

    def test_fail_fix_independent_approval_fresh_complete_pass(self):
        fake = fixtures.Executor()
        self.assertEqual(self.run_fake(fake), 0)
        self.assertEqual(fake.calls, ['A', 'B', 'A', 'B'])
        state = self.state()
        self.assertEqual(state['completed'], ['one'])
        self.assertEqual(len(state['history']), 1)
        self.assertEqual(len(state['sandbox_correction_checkpoints']), 1)
        self.assertNotEqual(self.observed[0]['expected_head'], self.observed[1]['expected_head'])
        self.assertEqual(len(self.observed[1]['selection']['checkpoints']), 2)
        self.assertTrue(runner.final_evidence_valid(self.repo, self.logs, state))
        self.assertIn('AssertionError: 1 != 2', fake.a_prompts[1])
        self.assertIn('original_final_verification', fake.a_prompts[1])
        self.assertIn('authorized_models', fake.b_prompts[1])
        self.assertIn('original_plan_sha256', fake.b_prompts[1])

    def test_repeated_failures_each_have_distinct_checkpoint_and_receipt(self):
        self.outputs = [FAILED, FAILED, fixtures.PASSED]
        fake = fixtures.Executor()
        self.assertEqual(self.run_fake(fake), 0)
        self.assertEqual(fake.calls, ['A', 'B'] * 3)
        self.assertEqual(len(repair.rounds(self.logs)), 2)
        self.assertEqual(len(self.state()['history']), 1)

    def test_controller_task_id_collision_preserves_original_task_and_artifacts(self):
        self.document['tasks'][0]['id'] = 'SandboxCorrection01'
        self.write_plan()
        fake = fixtures.Executor()
        self.assertEqual(self.run_fake(fake), 0)
        state = self.state()
        self.assertEqual(state['completed'], ['SandboxCorrection01'])
        self.assertEqual(state['history'][0]['task'], 'SandboxCorrection01')
        self.assertEqual(state['sandbox_correction_checkpoints'][0]['record']['task'], 'SandboxCorrection01_1')
        self.assertEqual(fake.calls, ['A', 'B', 'A', 'B'])

    def test_b_rejection_returns_to_a_before_retest(self):
        fake = fixtures.Executor(reviews=[fixtures.CODE_REVIEW_APPROVED,
            {'decision': 'REJECTED', 'issues': ['Handle zero as well'], 'summary': 'Defect'},
            fixtures.CODE_REVIEW_APPROVED])
        self.assertEqual(self.run_fake(fake), 0)
        self.assertEqual(fake.calls, ['A', 'B', 'A', 'B', 'A', 'B'])
        self.assertIn('Handle zero as well', fake.a_prompts[-1])
        self.assertEqual(len(self.observed), 2)

    def test_no_b_approval_no_checkpoint_or_retest(self):
        fake = fixtures.Executor(reviews=[fixtures.CODE_REVIEW_APPROVED,
            {'decision': 'REJECTED', 'issues': ['Still broken'], 'summary': 'Defect'}])
        with self.assertRaisesRegex(ValueError, 'attempt budget'):
            self.run_fake(fake, attempts=1)
        self.assertEqual(len(self.observed), 1)
        self.assertFalse(repair.round_paths(self.logs, 1)[2].exists())

    def test_round_cap_is_durable_across_resume(self):
        self.document['final_verification']['sandbox_correction']['max_rounds'] = 1
        self.write_plan()
        self.outputs = [FAILED, FAILED]
        with self.assertRaisesRegex(ValueError, 'round budget'):
            self.run_fake()
        fake = fixtures.Executor()
        with self.assertRaisesRegex(ValueError, 'round budget'):
            self.run_fake(fake, resume=True)
        self.assertEqual(fake.calls, [])
        self.assertEqual(len(repair.rounds(self.logs)), 1)

    def test_wrong_model_on_resume_cannot_launch(self):
        self.outputs = [runner._CallResult(127, 'startup failed', False, True, False)]
        self.assertEqual(self.run_fake(), 1)
        fake = fixtures.Executor()
        with self.assertRaisesRegex(runner.PilotError, 'profile differs'):
            self.run_fake(fake, resume=True, model_a='substitute')
        self.assertEqual(fake.calls, [])

    def test_timeout_retries_only_verification_at_most_twice(self):
        self.outputs = [runner._CallResult(124, 'timeout', True, True, True)] * 2
        fake = fixtures.Executor()
        self.assertEqual(self.run_fake(fake), 1)
        self.assertEqual(fake.calls, ['A', 'B'])
        self.assertEqual(len(list(self.logs.glob('sandbox-verification-*-attempt-*.json'))), 2)
        self.assertEqual(repair.rounds(self.logs), [])
        with self.assertRaisesRegex(runner.PilotError, 'stage attempt budget'):
            self.run_fake(fake, resume=True)
        self.assertEqual(fake.calls, ['A', 'B'])

    def test_invalid_receipt_never_requests_code_repair(self):
        self.bad_receipt = True
        fake = fixtures.Executor()
        with self.assertRaisesRegex(ValueError, 'Forged'):
            self.run_fake(fake)
        self.assertEqual(fake.calls, ['A', 'B'])
        self.assertEqual(repair.rounds(self.logs), [])

    def test_failure_name_without_traceback_is_insufficient_for_code_repair(self):
        self.outputs = ['FAIL: test_value (tests.test_app.ValueTests.test_value)\n' + fixtures.FAILED]
        fake = fixtures.Executor()
        with self.assertRaisesRegex(ValueError, 'reliable product failure'):
            self.run_fake(fake)
        self.assertEqual(fake.calls, ['A', 'B'])
        self.assertEqual(repair.rounds(self.logs), [])

    def test_credential_bearing_failure_is_not_sent_to_correction_model(self):
        self.outputs = [FAILED.replace('1 != 2', 'ghp_UNITTEST_CANARY_VALUE != expected')]
        fake = fixtures.Executor()
        with self.assertRaisesRegex(ValueError, 'bounded/redacted'):
            self.run_fake(fake)
        self.assertEqual(fake.calls, ['A', 'B'])
        self.assertEqual(repair.rounds(self.logs), [])

    def test_out_of_scope_path_stops_before_b(self):
        def hook(role):
            if role == 'A' and fake.calls.count('A') == 2:
                (self.repo / 'unapproved.py').write_text('unexpected')
        fake = fixtures.Executor(hook=hook)
        with self.assertRaisesRegex(runner.PilotError, 'out-of-scope'):
            self.run_fake(fake)
        self.assertEqual(fake.calls, ['A', 'B', 'A'])
        self.assertEqual(len(self.observed), 1)

    def test_plan_bytes_and_original_checkpoints_are_immutable(self):
        before = self.plan.read_bytes()
        self.assertEqual(self.run_fake(), 0)
        self.assertEqual(self.plan.read_bytes(), before)
        state = self.state()
        reservation = source_integrity.load(repair.round_paths(self.logs, 1)[0])
        self.assertEqual(reservation['binding']['plan_sha256'], state['plan_sha256'])
        self.assertEqual(reservation['failed_verification']['head'], state['history'][0]['commit'])
        self.assertEqual(reservation['paths'], ['app.py'])
        self.document['tasks'][0]['prompt'] += ' changed'
        self.write_plan()
        with self.assertRaises(runner.PilotError):
            self.run_fake(resume=True)

    def test_resume_after_reservation_does_not_reserve_another_round(self):
        original = repair.exclusive
        def crash(path, value):
            original(path, value)
            if path.name.endswith('-reservation.json'):
                raise RuntimeError('crash after reservation')
        fake = fixtures.Executor()
        with patch.object(repair, 'exclusive', side_effect=crash), self.assertRaisesRegex(RuntimeError, 'crash'):
            self.run_fake(fake)
        self.assertEqual(fake.calls, ['A', 'B'])
        self.assertEqual(self.run_fake(fake, resume=True), 0)
        self.assertEqual(fake.calls, ['A', 'B', 'A', 'B'])
        self.assertEqual(len(repair.rounds(self.logs)), 1)

    def test_resume_after_commit_reconciles_without_reinvoking_a_or_b(self):
        original = repair.exclusive
        def crash(path, value):
            if path.name.endswith('-checkpoint.json'):
                raise RuntimeError('crash before checkpoint receipt')
            original(path, value)
        fake = fixtures.Executor()
        with patch.object(repair, 'exclusive', side_effect=crash), self.assertRaisesRegex(RuntimeError, 'crash'):
            self.run_fake(fake)
        self.assertEqual(fake.calls, ['A', 'B', 'A', 'B'])
        self.assertEqual(self.run_fake(fake, resume=True), 0)
        self.assertEqual(fake.calls, ['A', 'B', 'A', 'B'])

    def test_branch_tamper_blocks_correction_resume(self):
        self.outputs = [runner._CallResult(127, 'startup failed', False, True, False)]
        self.assertEqual(self.run_fake(), 1)
        self.git('checkout', '-b', 'feature/other')
        fake = fixtures.Executor()
        with self.assertRaises(runner.PilotError):
            self.run_fake(fake, resume=True)
        self.assertEqual(fake.calls, [])

    def test_source_reset_after_correction_cannot_reuse_approval(self):
        self.assertEqual(self.run_fake(), 0)
        self.git('reset', '--hard', self.state()['history'][0]['commit'])
        fake = fixtures.Executor()
        with self.assertRaises(runner.PilotError):
            self.run_fake(fake, resume=True)
        self.assertEqual(fake.calls, [])

    def test_stop_after_failed_receipt_prevents_correction_and_retest(self):
        def stop(options):
            runner.stop_control.request(self.logs, runner.stop_control.identity(self.logs))
        self.before_verification = stop
        fake = fixtures.Executor()
        self.assertEqual(self.run_fake(fake), 1)
        self.assertEqual(fake.calls, ['A', 'B'])
        self.assertEqual(repair.rounds(self.logs), [])
        self.assertIn('safe_stop', self.state())

    def test_stop_after_a_resumes_b_only_after_verified_cleanup(self):
        def hook(role):
            if role == 'A' and fake.calls.count('A') == 2:
                runner.stop_control.request(self.logs, runner.stop_control.identity(self.logs))
        fake = fixtures.Executor(hook=hook)
        self.assertEqual(self.run_fake(fake), 1)
        self.assertEqual(fake.calls, ['A', 'B', 'A'])
        self.assertIn('safe_stop', self.state())
        fake.hook = None
        self.assertEqual(self.run_fake(fake, resume=True), 0)
        self.assertEqual(fake.calls, ['A', 'B', 'A', 'B'])

    def test_saved_child_call_budget_tamper_stops_before_new_model_call(self):
        original = runner.write_attempt_evidence
        def crash(path, text):
            if path.name.startswith('SandboxCorrection01') and path.name.endswith('-a-events.jsonl'):
                raise OSError('completed A boundary')
            return original(path, text)
        fake = fixtures.Executor()
        with patch.object(runner, 'write_attempt_evidence', side_effect=crash), self.assertRaises(OSError):
            self.run_fake(fake, max_agent_calls=8)
        child_path = repair.round_paths(self.logs, 1)[1]
        child = source_integrity.load(child_path)
        child['max_agent_calls'] = None
        runner.save_json(child_path, child)
        with self.assertRaisesRegex(runner.PilotError, 'identity changed'):
            self.run_fake(fake, resume=True, max_agent_calls=8)
        self.assertEqual(fake.calls, ['A', 'B', 'A'])

    def test_publication_is_deferred_until_fresh_final_pass(self):
        checks = []
        original = runner.publish_approved
        def publish(repo, state, path, events, *, require_receipt=False):
            if repair.enabled(state):
                checks.append((require_receipt, runner.final_evidence_valid(repo, self.logs, state)))
            return original(repo, state, path, events, require_receipt=require_receipt)
        with patch.object(runner, 'publish_approved', side_effect=publish), \
                patch.object(runner, 'GitHubWorkspaceManager') as manager:
            self.assertEqual(self.run_fake(auto_push={'repository': 'fixture/authorized',
                                                      'branch': 'feature/verification'}), 0)
            self.assertEqual(manager.return_value.publish_checkpoint.call_count, 1)
            self.assertEqual(manager.return_value.publish_checkpoint.call_args.args[3],
                             self.git('rev-parse', 'HEAD'))
        self.assertIn(False, [evidence for _, evidence in checks])
        self.assertTrue(checks[-1][1])
        self.assertEqual(checks[0], (False, False))
        self.assertEqual(checks[-1], (True, True))
        state = self.state()
        controller = object.__new__(DesktopController)
        controller.repo, controller.logs = self.repo, self.logs
        controller._run_directories = lambda: [self.logs]
        expected = {state['history'][0]['commit'], state['sandbox_correction_checkpoints'][-1]['record']['commit']}
        self.assertEqual(set(controller._approved_checkpoints()), expected)
        missing_final = copy.deepcopy(state)
        missing_final['final_verification_result'] = None
        runner.save_json(self.logs / 'state.json', missing_final)
        self.assertEqual(controller._approved_checkpoints(), {})
        runner.save_json(self.logs / 'state.json', state)
        events = runner.EventLog(self.logs / 'events.jsonl', state['run_id'])
        with patch.object(runner, 'GitHubWorkspaceManager') as manager:
            saved = state['final_verification_result']
            state['final_verification_result'] = None
            self.assertTrue(original(self.repo, state, self.logs / 'state.json', events))
            manager.assert_not_called()
            with self.assertRaisesRegex(runner.PilotError,
                                        'Publication receipt or final HEAD changed; publication blocked'):
                original(self.repo, state, self.logs / 'state.json', events, require_receipt=True)
            manager.assert_not_called()
            manager.return_value.publish_checkpoint.assert_not_called()
            state['final_verification_result'] = saved
            self.assertTrue(original(self.repo, state, self.logs / 'state.json', events))
            self.assertEqual(manager.return_value.publish_checkpoint.call_count, 1)
            self.assertEqual(manager.return_value.publish_checkpoint.call_args.args[3],
                             state['sandbox_correction_checkpoints'][-1]['record']['commit'])

    def test_call_budget_blocks_a_without_resetting_original_usage(self):
        fake = fixtures.Executor()
        self.assertEqual(self.run_fake(fake, max_agent_calls=2), 1)
        self.assertEqual(fake.calls, ['A', 'B'])
        self.assertEqual(len(repair.rounds(self.logs)), 1)
        self.assertEqual(self.run_fake(fake, resume=True, max_agent_calls=2), 1)
        self.assertEqual(fake.calls, ['A', 'B'])

    def test_resume_after_completed_a_does_not_invoke_a_again(self):
        original = runner.write_attempt_evidence
        def crash(path, text):
            if path.name.startswith('SandboxCorrection01') and path.name.endswith('-a-events.jsonl'):
                raise OSError('crash after completed A')
            return original(path, text)
        fake = fixtures.Executor()
        with patch.object(runner, 'write_attempt_evidence', side_effect=crash), self.assertRaisesRegex(OSError, 'completed A'):
            self.run_fake(fake)
        self.assertEqual(fake.calls, ['A', 'B', 'A'])
        self.assertEqual(self.run_fake(fake, resume=True), 0)
        self.assertEqual(fake.calls, ['A', 'B', 'A', 'B'])

    def test_resume_after_failed_receipt_repairs_without_repeating_failed_session(self):
        fake = fixtures.Executor()
        with patch.object(repair, 'correct', side_effect=RuntimeError('receipt boundary')), \
                self.assertRaisesRegex(RuntimeError, 'receipt boundary'):
            self.run_fake(fake)
        self.assertEqual(len(self.observed), 1)
        self.assertEqual(fake.calls, ['A', 'B'])
        self.assertEqual(self.run_fake(fake, resume=True), 0)
        self.assertEqual(len(self.observed), 2)
        self.assertNotEqual(self.observed[0]['expected_head'], self.observed[1]['expected_head'])

    def test_resume_after_b_approval_recovers_exact_commit_before_retest(self):
        original = runner.local_commit
        def fail_commit(repo, task):
            if task.startswith('SandboxCorrection'):
                raise runner.PilotError('interrupted checkpoint')
            return original(repo, task)
        fake = fixtures.Executor()
        with patch.object(runner, 'local_commit', side_effect=fail_commit):
            self.assertEqual(self.run_fake(fake), 1)
        self.assertEqual(fake.calls, ['A', 'B', 'A', 'B'])
        self.assertEqual(len(self.observed), 1)
        self.assertEqual(self.run_fake(fake, resume=True), 0)
        self.assertEqual(fake.calls, ['A', 'B', 'A', 'B'])

    def test_uncertain_cleanup_never_retries_or_repairs(self):
        self.outputs = [runner._CallResult(127, 'uncertain cleanup', False, False, True)]
        fake = fixtures.Executor()
        self.assertEqual(self.run_fake(fake), 1)
        self.assertEqual(fake.calls, ['A', 'B'])
        self.assertEqual(repair.rounds(self.logs), [])
        self.assertIn('uncertain_test', self.state())
        with self.assertRaises((runner.PilotError, OSError)):
            self.run_fake(fake, resume=True)
        self.assertEqual(fake.calls, ['A', 'B'])

    def test_source_integrity_failure_is_never_a_code_repair(self):
        result = sandbox_fixtures.verified_result(1, FAILED)
        result.source_integrity['verified'] = False
        self.outputs = [result]
        fake = fixtures.Executor()
        self.assertEqual(self.run_fake(fake), 1)
        self.assertEqual(fake.calls, ['A', 'B'])
        self.assertEqual(repair.rounds(self.logs), [])
        self.assertEqual(self.state()['final_verification_result']['outcome'], 'source_integrity_failure')

    def test_missing_explicit_effort_never_substitutes_default(self):
        fake = fixtures.Executor()
        with self.assertRaisesRegex(runner.PilotError, 'explicit independent'):
            self.run_fake(fake, reasoning_a=None)
        self.assertEqual(fake.calls, [])

    def test_policy_rejects_free_text_scope_or_more_than_five_rounds(self):
        policy = self.document['final_verification']
        for declaration in ({'max_rounds': 6, 'path_scope': 'original_changed_paths'},
                            {'max_rounds': 5, 'path_scope': '*'}, True):
            with self.subTest(declaration=declaration), self.assertRaises(ValueError):
                verification_policy(policy | {'sandbox_correction': declaration})


if __name__ == '__main__':
    unittest.main()
