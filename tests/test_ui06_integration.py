"""UI06 journeys through real bridge/CLI decisions, with disposable local Git.

Model answers and trusted Sandbox adapter receipts are controlled doubles. These
tests do not certify a live VM. No model or network transport is permitted.
"""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from auto_coding import plan_audit, simple_run as runner, windows_sandbox
from auto_coding.desktop_app import Bridge
from auto_coding.desktop_control import DesktopController
from auto_coding.github_workspace import GitHubWorkspaceManager
import test_dashboard_acceptance as dashboard
import test_ui06_desktop as desktop
import test_ui06_sandbox_repair as sandbox
from test_windows_sandbox import scoped_policy, verified_result
import ui06_focused


class IntegratedJourneyTests(unittest.TestCase):
    # Reuse setup/actions, not TestCase inheritance: every scenario below is new.
    git = dashboard.DashboardAcceptanceTests.git
    spawn_child = dashboard.DashboardAcceptanceTests.spawn_child
    cli = dashboard.DashboardAcceptanceTests.cli
    finish_child = dashboard.DashboardAcceptanceTests.finish_child
    saved = sandbox.SandboxCorrectionTests.saved

    def setUp(self):
        dashboard.DashboardAcceptanceTests.setUp(self)
        self.git('branch', 'local-only-base')
        self.git('checkout', 'local-only-base')
        (self.repo / 'base.md').write_text('Local-only non-default base\n')
        (self.repo / 'test_regression.py').write_text(
            'import unittest\nimport app\nclass Regression(unittest.TestCase):\n'
            '    def test_label(self): self.assertEqual(app.label(), "ready")\n')
        self.git('add', '-A')
        self.git('commit', '-m', 'Local base code tests and documentation')
        self.base = self.git('rev-parse', 'HEAD')
        self.git('checkout', '-b', 'work/integration')
        self.initial = self.base
        self.final = [sys.executable, '-B', '-m', 'unittest', 'test_app', 'test_regression']
        self.document = json.loads(self.plan.read_text())
        self.document['final_verification'] = scoped_policy({
            'test_commands': [self.final], 'minimum_tests': 4, 'timeout_seconds': 30})
        self.document['final_verification']['sandbox_correction'] = {
            'max_rounds': 2, 'path_scope': 'original_changed_paths'}
        self.plan.write_text(json.dumps(self.document))
        self.original = self.plan.read_bytes()
        self.enterContext(patch.dict(os.environ, {
            'AUTOCODING_CONFIG_DIR': str(self.root / 'preferences'),
            windows_sandbox.BACKEND_ENV: 'windows-sandbox'}))
        self.enterContext(patch.object(windows_sandbox.trusted_sandbox_management,
                                      'check_compatibility', return_value={}))
        self.receipts, self.observed, self.receipt_bytes = {}, [], {}
        self.bad_receipt = False
        self.verification_override = None
        self.repair_outside_scope = False
        self.audit_decisions = ['REVISE', 'APPROVE']
        self.audit_calls, self.profiles = [], []
        self.repair_reject = False
        self.enterContext(patch.object(windows_sandbox, 'run_session', side_effect=self.verify))
        self.enterContext(patch.object(windows_sandbox, 'saved_session_evidence', side_effect=self.saved))
        original_correct = runner.audit_correct
        self.enterContext(patch.object(runner, 'audit_correct', side_effect=lambda *a, **kw:
            original_correct(*a, execute=self.auditor, **kw)))
        self.controller = DesktopController()
        self.bridge = Bridge(controller=self.controller, dialogs=self.dialogs)
        self.assertTrue(self.bridge.select_repo(str(self.repo))['ok'])
        parent = self.root / 'batches'
        created = self.bridge.create_batch(str(parent), 'Integration')
        self.assertTrue(created['ok'], created)
        self.batch = Path(created['path'])
        self.assertTrue(self.bridge.batch_draft_status(str(parent), 'Integration')['ready'])
        self.assertFalse(self.controller.batch_status()['ready'])
        self.assertTrue(self.bridge.save_batch(str(parent), str(self.batch))['ok'])
        self.assertTrue(self.controller.batch_status()['ready'])
        preferences = dict(model_audit='fixture-auditor', effort_audit='medium',
                           model_a='fixture-a', effort_a='medium', model_b='fixture-b', effort_b='high')
        self.assertTrue(self.bridge.save_model_preferences(preferences)['ok'])
        self.controller = DesktopController()
        self.bridge = Bridge(controller=self.controller, dialogs=self.dialogs)
        self.assertTrue(self.bridge.select_repo(str(self.repo))['ok'])
        self.assertEqual(self.controller.model_preferences, preferences)
        self.assertEqual(self.controller.batch.selected, self.batch)
        self.assertTrue(self.bridge.select_plan(str(self.plan))['ok'])
        self.imported = self.controller.plan
        profile = preferences | dict(attempts=3, goal='')
        self.assertTrue(self.bridge.apply_configuration(profile)['ok'])

    def state(self):
        return plan_audit.read_json(self.run_logs / 'state.json')

    def auditor(self, argv, cwd, timeout, *, prompt):
        self.assertEqual(cwd, self.repo)
        self.assertEqual(argv[argv.index('--model') + 1], 'fixture-auditor')
        self.assertIn('model_reasoning_effort="medium"', argv)
        self.assertTrue(any('extends=":read-only"' in item for item in argv))
        answer = Path(argv[argv.index('--output-last-message') + 1])
        self.audit_calls.append((answer.name, list(argv)))
        if answer.name == 'candidate-answer.json':
            value = copy.deepcopy(self.document)
            value['tasks'][0]['prompt'] += '\nAcceptance clarification ' + str(len(self.audit_calls))
            value = dict(candidate=value, rationale='Clarify acceptance without reducing requirements')
        else:
            decision = self.audit_decisions.pop(0) if self.audit_decisions else 'REVISE'
            self.assertIn('ORIGINAL user plan', prompt)
            value = dict(decision=decision, summary='Independent fixture audit', overall_risk='low',
                tasks=[dict(task_id=key, findings=['Dependencies and focused checks retained'],
                            recommended_changes=[], blocking_issues=[]) for key in self.ids],
                recommended_changes=['Clarify acceptance'] if decision == 'REVISE' else [],
                blocking_issues=['Unsafe requirement'] if decision == 'BLOCK' else [])
        answer.write_text(json.dumps(value))
        return runner._CallResult(0, 'Controlled model answer', False, True, True)

    def execute(self, argv, cwd, timeout, *, prompt=None):
        role = 'b' if '--output-schema' in argv else 'a'
        self.assertEqual(argv[argv.index('--model') + 1], 'fixture-' + role)
        effort = 'medium' if role == 'a' else 'high'
        self.assertIn('model_reasoning_effort=' + json.dumps(effort), argv)
        self.profiles.append((role, 'fixture-' + role, effort))
        if len(self.state()['completed']) < 3:
            return dashboard.DashboardAcceptanceTests.execute(self, argv, cwd, timeout, prompt=prompt)
        answer = Path(argv[argv.index('--output-last-message') + 1])
        self.calls.append(role.upper())
        if role == 'a':
            self.assertIn('test_label', prompt)
            self.source.write_text(self.source.read_text() + '\ndef label(): return "ready"\n')
            if self.repair_outside_scope:
                (self.repo / 'outside.py').write_text('unauthorized = True\n')
            result = self.real_call(self.final, cwd, timeout)
            self.assertEqual(result[0], 0, result[1])
            answer.write_text(result[1])
        else:
            self.assertTrue(any('extends=":read-only"' in item for item in argv))
            answer.write_text(json.dumps(dict(
                decision='REJECTED' if self.repair_reject else 'APPROVED',
                issues=['Repair rejected'] if self.repair_reject else [], summary='Independent repair review',
                verification=dict(status='not_run', details='Read-only review'))))
        return runner._CallResult(0, 'Controlled A/B answer', False, True, True)

    def verify(self, commands, repo, logs, timeout, **options):
        self.assertEqual(commands, [self.final])
        self.assertEqual(self.state()['completed'], self.ids)
        self.assertEqual(options['expected_head'], self.git('rev-parse', 'HEAD'))
        self.assertEqual(options['selection']['finalCommit'], options['expected_head'])
        self.assertEqual(self.git('status', '--porcelain'), '')
        if self.verification_override is not None:
            return self.verification_override
        # Real disposable suite output, wrapped only at the trusted adapter boundary.
        code, output, timed = self.real_call(self.final, repo, timeout)
        self.assertFalse(timed)
        result = verified_result(code, output)
        result.windows_sandbox = 'windows-sandbox-' + f"{options['invocation']:032x}"
        identity = {key: copy.deepcopy(options[key]) for key in
                    ('expected_head', 'expected_branch', 'policy', 'selection', 'session_run_id', 'invocation')}
        self.receipts[result.windows_sandbox] = (identity, result)
        self.receipt_bytes[result.windows_sandbox] = output
        self.observed.append(identity)
        return result

    def audit_and_launch(self, *, publish=False):
        result = self.bridge.start_correcting_audit('fixture-auditor', '', publish, True)
        self.assertTrue(result['ok'], result)
        self.audit_logs = self.controller.logs
        self.assertEqual(self.finish_child(), 0, self.last_cli_output)
        session = plan_audit.read_json(self.audit_logs / 'correction' / 'session.json')
        self.revised = Path(session['approved_plan'])
        self.assertNotEqual(self.revised.read_bytes(), self.original)
        self.assertEqual(self.imported.read_bytes(), self.original)
        self.audit_history = {p: p.read_bytes() for p in self.audit_logs.rglob('*') if p.is_file()}
        for _ in range(3):
            self.bridge.snapshot()
        self.assertEqual(len(self.children), 2)
        self.assertEqual(self.controller.plan, self.revised)
        self.assertEqual(len(self.audit_calls), 3)
        self.run_logs = self.controller.logs

    def assert_complete(self):
        state = self.state()
        self.assertEqual(state['status'], 'completed')
        self.assertEqual(state['completed'], self.ids)
        self.assertEqual(len(state['history']), 3)
        self.assertEqual([record['task'] for record in state['history']], self.ids)
        self.assertEqual(self.git('rev-list', '--count', self.base + '..HEAD'), '4')
        self.assertEqual(len(state['sandbox_correction_checkpoints']), 1)
        self.assertEqual(state['final_verification_result']['test_count'], 4)
        self.assertTrue(runner.final_evidence_valid(self.repo, self.run_logs, state))
        self.assertEqual(self.calls, ['A', 'B'] * 4)
        self.assertEqual(self.profiles, [('a', 'fixture-a', 'medium'), ('b', 'fixture-b', 'high')] * 4)
        self.assertEqual(len(self.observed), 2)
        self.assertEqual(self.git('rev-parse', 'local-only-base'), self.base)
        self.assertEqual(self.plan.read_bytes(), self.original)
        self.assertEqual(self.imported.read_bytes(), self.original)
        self.assertEqual({p: p.read_bytes() for p in self.audit_history}, self.audit_history)
        self.assertEqual({key: value[1][1] for key, value in self.receipts.items()}, self.receipt_bytes)
        failed_output = next(iter(self.receipt_bytes.values()))
        self.assertIn('test_label', failed_output)
        self.assertEqual((self.run_logs / 'final-verification-0001-test-1.txt').read_bytes(),
                         failed_output.encode('utf-8'))
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.assertEqual(self.run_logs.parent, self.batch / '03_Runs')
        self.assertEqual(self.audit_logs.parent, self.batch / '02_Audit')
        self.assertTrue(list((self.batch / '04_Exports').glob('*.zip')))

    def test_revise_auto_start_failed_receipt_repair_full_pass_and_completed_resume(self):
        self.audit_and_launch()
        self.assertEqual(self.finish_child(), 0, self.last_cli_output)
        self.assert_complete()
        before = (list(self.calls), list(self.audit_calls), self.git('rev-parse', 'HEAD'))
        self.assertTrue(self.bridge.open_run(str(self.run_logs))['ok'])
        self.assertFalse(self.bridge.job_status()['resume_ready'])
        child = self.children[-1]
        args = child.argv[4:-1] + ['--resume', child.argv[-1]]
        self.assertEqual(self.cli(args, child.options['env']), 0, self.last_cli_output)
        self.assertEqual((self.calls, self.audit_calls, self.git('rev-parse', 'HEAD')), before)
        self.assertEqual(self.git('remote'), '')  # explicit opt-out stays local

    def test_block_correction_never_rewrites_or_auto_starts(self):
        self.audit_decisions = ['BLOCK']
        self.assertTrue(self.bridge.start_correcting_audit('fixture-auditor', '', False, True)['ok'])
        self.assertEqual(self.finish_child(), 1)
        for _ in range(3): self.bridge.snapshot()
        self.assertEqual(len(self.children), 1)
        self.assertEqual(len(self.audit_calls), 1)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)

    def test_invalid_plan_blocks_before_audit_or_implementation(self):
        self.plan.write_text('{"tasks": [')
        self.assertFalse(self.bridge.select_plan(str(self.plan))['ok'])
        # The previous imported plan remains immutable; invalid input cannot be selected.
        self.assertEqual(self.imported.read_bytes(), self.original)
        self.assertEqual(self.children, [])
        self.assertEqual(self.audit_calls, [])

    def test_ten_four_hour_commands_rejected_before_audit_and_a(self):
        document = copy.deepcopy(self.document)
        document['final_verification'].update(test_commands=[self.final] * 10, timeout_seconds=14400)
        self.plan.write_text(json.dumps(document))
        self.assertFalse(self.bridge.select_plan(str(self.plan))['ok'])
        self.assertEqual(self.children, [])
        self.assertEqual(self.audit_calls, [])
        self.assertEqual(self.calls, [])

    def test_explicit_unsupported_audit_effort_never_falls_back(self):
        profile = dict(self.controller.configuration, effort_audit='xhigh')
        self.assertFalse(self.bridge.apply_configuration(profile)['ok'])
        self.assertFalse(self.bridge.save_model_preferences({k: profile[k] for k in
            ('model_audit', 'effort_audit', 'model_a', 'effort_a', 'model_b', 'effort_b')})['ok'])
        self.assertEqual(self.controller.model_preferences['effort_audit'], 'medium')
        self.assertEqual(self.children, [])

    def test_correction_exhaustion_has_no_run_or_checkpoint(self):
        self.audit_decisions = ['REVISE'] * 6
        self.assertTrue(self.bridge.start_correcting_audit('fixture-auditor', '', False, True)['ok'])
        self.assertEqual(self.finish_child(), 1, self.last_cli_output)
        session = plan_audit.read_json(self.controller.logs / 'correction' / 'session.json')
        self.assertEqual(session['status'], 'exhausted')
        self.assertEqual(session['rewrites'], 5)
        self.bridge.snapshot()
        self.assertEqual(len(self.audit_calls), 11)
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.calls, [])

    def test_stop_during_correction_and_reopen_cannot_auto_launch(self):
        self.assertTrue(self.bridge.start_correcting_audit('fixture-auditor', '', False, True)['ok'])
        logs = self.controller.logs
        result = self.bridge.stop_after_task(self.bridge.job_status()['stop_identity'])
        self.assertTrue(result['ok'], result)
        self.assertEqual(self.finish_child(), 1)
        self.assertTrue(self.bridge.open_run(str(logs))['ok'])
        for _ in range(3): self.bridge.snapshot()
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.calls, [])

    def test_repair_outside_original_scope_cannot_checkpoint_or_complete(self):
        self.audit_and_launch()
        self.repair_outside_scope = True
        self.assertEqual(self.finish_child(), 1)
        state = self.state()
        self.assertNotEqual(state['status'], 'completed')
        self.assertEqual(len(self.observed), 1)
        self.assertEqual(self.git('rev-list', '--count', self.base + '..HEAD'), '3')
        self.assertEqual(self.calls, ['A', 'B'] * 3 + ['A'])

    def test_timeout_receipt_does_not_request_code_repair(self):
        self.audit_and_launch()
        self.verification_override = runner._CallResult(124, 'timeout', True, True, True)
        self.assertEqual(self.finish_child(), 1)
        self.assertEqual(self.calls, ['A', 'B'] * 3)
        self.assertNotEqual(self.state()['status'], 'completed')
        self.assertEqual(self.observed, [])

    def test_forged_failure_receipt_cannot_authorize_repair(self):
        self.audit_and_launch()
        self.bad_receipt = True
        # This validation API propagates ValueError; an actual CLI child exits
        # nonzero. Keep its exact contract visible in the deferred-child fixture.
        with self.assertRaisesRegex(ValueError, 'Forged receipt'):
            self.finish_child()
        self.children[-1].code = 1
        self.controller.poll()
        self.assertEqual(self.calls, ['A', 'B'] * 3)
        self.assertNotEqual(self.state()['status'], 'completed')
        self.assertEqual(len(self.observed), 1)

    def test_uncertain_cleanup_blocks_repair_and_reopened_launch(self):
        self.audit_and_launch()
        self.verification_override = runner._CallResult(124, 'cleanup uncertain', True, False, True)
        self.assertEqual(self.finish_child(), 1)
        self.assertEqual(self.calls, ['A', 'B'] * 3)
        self.assertNotEqual(self.state()['status'], 'completed')
        self.assertTrue(self.bridge.open_run(str(self.run_logs))['ok'])
        self.assertFalse(self.bridge.start()['ok'])
        self.assertEqual(len(self.children), 2)

    def test_integrity_violation_cannot_become_repair_authorization(self):
        self.audit_and_launch()
        result = verified_result(1, sandbox.FAILED)
        result.source_integrity['verified'] = False
        result.windows_sandbox = 'untrusted-integrity'
        self.verification_override = result
        self.assertEqual(self.finish_child(), 1)
        self.assertEqual(self.calls, ['A', 'B'] * 3)
        self.assertNotEqual(self.state()['status'], 'completed')

    def test_independent_repair_rejection_never_commits_or_retests(self):
        self.audit_and_launch()
        self.repair_reject = True
        self.assertEqual(self.finish_child(), 1)
        self.assertEqual(len(self.observed), 1)
        self.assertEqual(self.git('rev-list', '--count', self.base + '..HEAD'), '3')
        self.assertNotEqual(self.state()['status'], 'completed')

    def test_crash_after_repair_a_resumes_b_without_replaying_audit_a_or_checkpoints(self):
        self.audit_and_launch()
        original = runner.write_attempt_evidence
        def crash(path, text):
            if path.name.startswith('SandboxCorrection01') and path.name.endswith('-a-events.jsonl'):
                raise OSError('simulated crash after durable repair A')
            return original(path, text)
        with patch.object(runner, 'write_attempt_evidence', side_effect=crash):
            self.assertEqual(self.finish_child(), 1)
        self.assertEqual(self.calls, ['A', 'B'] * 3 + ['A'])
        self.assertEqual(len(self.observed), 1)
        receipt = dict(self.receipt_bytes)
        self.assertTrue(self.bridge.open_run(str(self.run_logs))['ok'])
        self.controller = self.bridge._controller
        self.assertTrue(self.bridge.resume()['ok'])
        self.assertEqual(self.finish_child(), 0, self.last_cli_output)
        self.assert_complete()
        self.assertEqual(len(self.audit_calls), 3)
        for key, output in receipt.items():
            self.assertEqual(self.receipt_bytes[key], output)

    def local_remote(self):
        """Transport double only; production publication/security logic is real."""
        remote = self.root / 'disposable.git'
        subprocess.run(['git', 'clone', '--bare', str(self.repo), str(remote)],
                       check=True, capture_output=True, timeout=30)
        # The feature destination does not exist at authorization time.
        subprocess.run(['git', '--git-dir', str(remote), 'update-ref', '-d', 'refs/heads/work/integration'],
                       check=True, capture_output=True, timeout=15)
        subprocess.run(['git', '--git-dir', str(remote), 'update-ref', '-d', 'refs/heads/local-only-base'],
                       check=True, capture_output=True, timeout=15)
        subprocess.run(['git', '--git-dir', str(remote), 'symbolic-ref', 'HEAD', 'refs/heads/feature/acceptance'],
                       check=True, capture_output=True, timeout=15)
        self.git('remote', 'add', 'origin', str(remote))
        transports = []
        def command(argv, **options):
            self.assertEqual(argv[0], 'git', 'External services are forbidden')
            self.assertFalse(options['shell'])
            self.assertFalse(any(str(arg).startswith(('https://', 'ssh://', 'git@')) for arg in argv))
            if any(operation in argv for operation in ('push', 'fetch', 'ls-remote')):
                self.assertEqual(self.git('remote', 'get-url', 'origin'), str(remote))
            transports.append(list(argv))
            result = subprocess.run(argv, **options)
            if argv[1:3] == ['remote', 'get-url'] and result.stdout.strip() == str(remote):
                result.stdout = 'https://github.com/owner/repo.git\n'
            return result
        manager = GitHubWorkspaceManager(self.root / 'transport', local_path=self.repo,
                                        active_check=self.controller.checkout_busy, run_command=command)
        self.controller._workspace_manager = lambda: manager
        with patch('auto_coding.desktop_control.GitHubWorkspaceManager', return_value=manager):
            self.assertTrue(self.bridge.use_local_github('owner/repo')['ok'])
        result = self.bridge.select_github_ref('owner/repo', 'work/published',
            'refs/heads/local-only-base', self.base, True)
        self.assertTrue(result['ok'], result)
        self.assertTrue(self.bridge.apply_configuration(dict(self.controller.configuration))['ok'])
        self.enterContext(patch.object(runner, 'GitHubWorkspaceManager', return_value=manager))
        return remote, transports

    def test_optional_publication_after_repair_is_verified_once_and_contains_only_source(self):
        remote, transports = self.local_remote()
        self.audit_and_launch(publish=True)
        self.assertEqual(self.finish_child(), 0, self.last_cli_output)
        self.assert_complete()
        sha = self.git('rev-parse', 'HEAD')
        def remote_git(*args):
            return subprocess.run(['git', '--git-dir', str(remote), *args], check=True,
                capture_output=True, text=True, timeout=15).stdout.strip()
        self.assertEqual(remote_git('rev-parse', 'work/published'), sha)
        self.assertEqual(set(remote_git('ls-tree', '-r', '--name-only', sha).splitlines()),
                         {'app.py', 'test_app.py', 'test_regression.py', 'base.md'})
        self.assertEqual(len([cmd for cmd in transports if 'push' in cmd]), 1)
        child = self.children[-1]
        self.assertEqual(self.cli(child.argv[4:-1] + ['--resume', child.argv[-1]], child.options['env']), 0,
                         self.last_cli_output)
        self.assertEqual(len([cmd for cmd in transports if 'push' in cmd]), 1)
        self.assertEqual(self.calls, ['A', 'B'] * 4)

    def test_remote_race_preserves_approved_local_checkpoints_without_push(self):
        remote, transports = self.local_remote()
        self.audit_and_launch(publish=True)
        subprocess.run(['git', '--git-dir', str(remote), 'update-ref', 'refs/heads/work/published', self.base],
                       check=True, capture_output=True, timeout=15)
        self.assertEqual(self.finish_child(), 1, self.last_cli_output)
        self.assertTrue(runner.final_evidence_valid(self.repo, self.run_logs, self.state()))
        self.assertNotEqual(self.state()['status'], 'completed')
        self.assertEqual(self.state()['publication']['outcome'], 'pending')
        self.assertEqual(self.calls, ['A', 'B'] * 4)
        self.assertFalse(any('push' in cmd for cmd in transports))

    def test_real_dom_configuration_draft_warning_effort_and_status_contracts(self):
        for scenario in ('desktop-batch-lifecycle', 'desktop-warning-lifetime',
                         'desktop-reasoning-reopen', 'desktop-model-labels', 'desktop-stages-counters'):
            with self.subTest(scenario=scenario):
                desktop.RepositoryDOMTests.run_scenario(self, scenario)

    def test_missing_saved_batch_blocks_real_launch_after_reopen(self):
        self.batch.rename(self.batch.with_name('moved-batch'))
        controller = DesktopController()
        bridge = Bridge(controller=controller, dialogs=self.dialogs)
        self.assertTrue(bridge.select_repo(str(self.repo))['ok'])
        self.assertFalse(controller.batch_status()['ready'])
        self.assertFalse(bridge.start_correcting_audit('fixture-auditor', '', False, True)['ok'])
        self.assertFalse(bridge.start()['ok'])
        self.assertEqual(self.children, [])


class VerificationMembershipTests(unittest.TestCase):
    def test_all_six_fixed_groups_load_real_unique_cases_without_declared_skips(self):
        self.assertEqual(tuple(ui06_focused.GROUPS),
                         ('audit', 'sandbox', 'recovery', 'github-security', 'desktop', 'integration'))
        counts = {}
        for group in ui06_focused.GROUPS:
            suite = ui06_focused.load_group(group)
            cases = list(ui06_focused.cases(suite))
            counts[group] = len(cases)
            for case in cases:
                self.assertFalse(getattr(type(case), '__unittest_skip__', False), case.id())
                self.assertFalse(getattr(getattr(case, case._testMethodName), '__unittest_skip__', False), case.id())
        self.assertGreaterEqual(counts['integration'], 10)
        print('UI06 loaded group counts (discovery only): ' + json.dumps(counts, sort_keys=True))


if __name__ == '__main__':
    unittest.main()
