"""BE-01 controller correction contracts; fake models, real local Git and receipts."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from auto_coding import plan_audit, plan_repair, simple_run as engine
from auto_coding.batch_storage import create_batch, verify_imported_plan
from auto_coding.reviewer_permissions import command_environment, ReviewerEnvironmentError
import test_plan_audit as fixtures


class PlanRepairTests(unittest.TestCase):
    setUp = fixtures.PlanAuditTests.setUp
    git = fixtures.PlanAuditTests.git
    files = fixtures.PlanAuditTests.files

    def setup_session(self):
        self.batch = create_batch(self.root / 'batches', 'Batch', (self.repo,))
        self.session = self.batch / '02_Audit' / 'Audit_test' / 'correction'
        self.decisions = ['REVISE', 'APPROVE']
        self.candidates = []
        self.hook = None
        self.effort = 'medium'
        self.scopes = []

    def execute_loop(self, argv, cwd, timeout, *, prompt):
        self.calls.append((argv, cwd, timeout, prompt))
        self.assertEqual(cwd, self.repo)
        self.assertEqual(timeout, 300)
        self.assertIn('model_reasoning_effort=' + json.dumps(self.effort), argv)
        self.assertEqual(argv[argv.index('--model') + 1], 'fake-audit-model')
        self.assertNotIn('--sandbox', argv)
        permission = next(v for v in argv if v.startswith('permissions.'))
        self.assertIn('extends=":read-only"', permission)
        self.assertIn('network={enabled=false}', permission)
        self.scopes.append(permission)
        environment = command_environment(cwd)
        self.assertNotEqual(environment['TEMP'], str(self.session))
        state = plan_audit.read_json(self.session / 'session.json')
        self.assertEqual(state['calls'][-1]['status'], 'invoking')
        self.assertEqual(state['configuration']['reasoning'], self.effort)
        output = Path(argv[argv.index('--output-last-message') + 1])
        if output.name == 'candidate-answer.json':
            if self.candidates:
                candidate = self.candidates.pop(0)
            else:
                candidate = copy.deepcopy(self.document)
                candidate['tasks'][0]['prompt'] += '\nAcceptance clarification ' + str(len(self.calls))
            value = {'candidate': candidate, 'rationale': 'Clarify acceptance without changing scope'}
        else:
            decision = self.decisions.pop(0) if self.decisions else 'REVISE'
            value = copy.deepcopy(self.report)
            value['decision'] = decision
            if decision == 'REVISE':
                value['recommended_changes'] = ['Clarify acceptance criteria']
            if decision == 'BLOCK':
                value['blocking_issues'] = ['Unsafe request or unresolved authorization']
            self.assertIn('ORIGINAL user plan', prompt)
        output.write_text(json.dumps(value))
        if self.hook:
            self.hook(output)
        return engine._CallResult(0, 'fixture', False, True, True)

    def correct(self, **kw):
        with contextlib.redirect_stdout(io.StringIO()):
            return plan_repair.correct(engine, self.plan, self.repo, self.session,
                batch=self.batch, model='fake-audit-model', effort=self.effort,
                execute=self.execute_loop, **kw)

    def state(self):
        return plan_audit.read_json(self.session / 'session.json')

    def approve(self):
        self.assertEqual(self.correct(), 0)
        state = self.state()
        selected = Path(state['approved_plan'])
        self.assertNotEqual(selected, self.plan)
        verify_imported_plan(selected)
        evidence, report = plan_audit.load_evidence(engine, state['approved_audit'], self.repo,
            engine.load_tasks(selected)[1], ['one', 'two'])
        self.assertEqual(report['decision'], 'APPROVE')
        self.assertEqual(evidence['configuration']['reasoning'], self.effort)
        return state

    def test_revise_rewrite_approve_exact_revision_and_fresh_readonly_scopes(self):
        self.setup_session()
        before = self.files()
        state = self.approve()
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(len(set(self.scopes)), 3)
        self.assertEqual(self.files(), before)
        self.assertEqual(Path(state['revisions'][0]['path']).read_bytes(), self.plan.read_bytes())
        self.assertEqual(state['revisions'][1]['parent_sha256'], state['revisions'][0]['sha256'])
        self.assertFalse(list(self.session.rglob('review-scratch-*')))
        self.assertFalse(list(self.session.rglob('state.json')))
        archives = list((self.batch / '04_Exports').glob('*.zip'))
        self.assertTrue(archives)
        import zipfile
        with zipfile.ZipFile(archives[0]) as archive:
            names = archive.namelist()
            self.assertTrue(any(n.endswith('correction/revision-001-plan.json') for n in names), names)
            self.assertTrue(any(n.endswith('correction/call-001/candidate-answer.json') for n in names), names)

    def test_multiple_revisions_compare_original_and_all_preceding_findings(self):
        self.setup_session()
        self.decisions = ['REVISE', 'REVISE', 'APPROVE']
        state = self.approve()
        self.assertEqual(state['rewrites'], 2)
        self.assertEqual(len(self.calls), 5)
        self.assertIn(self.document['tasks'][1]['prompt'], self.calls[-1][3])
        evidence = plan_audit.read_json(Path(state['approved_audit']) / 'audit-evidence.json')
        self.assertEqual(len(evidence['configuration']['correction_context']['preceding_valid_findings']), 2)

    def test_empty_truncated_and_ambiguous_json_preserves_raw_without_model(self):
        self.setup_session()
        self.plan.write_bytes(b'{"tasks": [')
        with self.assertRaises(ValueError):
            self.correct()
        self.assertEqual((self.session / 'original-input.json').read_bytes(), self.plan.read_bytes())
        self.assertEqual(self.calls, [])
        self.assertEqual(len(list((self.batch / '01_Plans').glob('Plan_Original_*'))), 1)
        for raw in (b'', b'{"tasks": [], "tasks": []}', b'{"tasks": NaN}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                plan_repair.original_document(raw)

    def test_deterministic_complete_trailing_comma_uses_structured_repair_then_audit(self):
        self.setup_session()
        self.plan.write_text(json.dumps(self.document)[:-1] + ',}')
        self.decisions = ['APPROVE']
        self.approve()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.state()['rewrites'], 1)
        self.assertTrue((self.session / 'technical-rejection.json').exists())

    def test_unchanged_candidate_is_not_progress(self):
        self.setup_session()
        self.candidates = [self.document]
        with self.assertRaisesRegex(ValueError, 'no-progress'):
            self.correct()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.state()['status'], 'stopped')
        whitespace = copy.deepcopy(self.document)
        whitespace['tasks'][0]['prompt'] += ' \n'
        self.assertEqual(plan_repair.fingerprint(whitespace), plan_repair.fingerprint(self.document))

    def test_cyclic_candidate_cannot_buy_reaudit(self):
        self.setup_session()
        first = copy.deepcopy(self.document)
        first['tasks'][0]['prompt'] += '\nAcceptance clarification'
        self.candidates = [first, self.document]
        self.decisions = ['REVISE', 'REVISE']
        with self.assertRaisesRegex(ValueError, 'cyclic'):
            self.correct()
        self.assertEqual(len(self.calls), 4)

    def test_block_never_rewrites(self):
        self.setup_session()
        self.decisions = ['BLOCK']
        self.assertEqual(self.correct(), 1)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.state()['status'], 'blocked')

    def test_exhaustion_is_exactly_five_rewrite_reaudit_pairs(self):
        self.setup_session()
        self.decisions = ['REVISE'] * 6
        self.assertEqual(self.correct(), 1)
        self.assertEqual(self.state()['rewrites'], 5)
        self.assertEqual(len(self.calls), 11)
        self.assertEqual(self.state()['status'], 'exhausted')
        self.assertEqual(len(self.state()['revisions']), 6)

    def test_crash_reservation_consumes_session_across_restart_and_new_directory(self):
        self.setup_session()
        def crash(output):
            raise RuntimeError('simulated controller loss')
        self.hook = crash
        with self.assertRaisesRegex(RuntimeError, 'controller loss'):
            self.correct()
        self.assertEqual(self.state()['calls'][0]['status'], 'invoking')
        self.session = self.batch / '02_Audit' / 'Audit_other' / 'correction'
        self.hook = None
        with self.assertRaises(FileExistsError):
            self.correct()
        self.assertEqual(len(self.calls), 1)

    def test_revision_tamper_revokes_approval(self):
        self.setup_session()
        state = self.approve()
        Path(state['revisions'][0]['path']).write_text('{}')
        with self.assertRaisesRegex(ValueError, 'chain changed'):
            plan_audit.load_evidence(engine, state['approved_audit'], self.repo,
                engine.load_tasks(Path(state['approved_plan']))[1], ['one', 'two'])

    def test_receipt_and_effort_tamper_rejected(self):
        self.setup_session()
        state = self.approve()
        path = self.session / state['revisions'][1]['receipt']
        value = plan_audit.read_json(path)
        value['effort'] = 'high'
        engine.save_json(path, value)
        with self.assertRaisesRegex(ValueError, 'receipt'):
            plan_audit.load_evidence(engine, state['approved_audit'], self.repo,
                engine.load_tasks(Path(state['approved_plan']))[1], ['one', 'two'])

    def test_stop_prevents_next_call(self):
        self.setup_session()
        self.hook = lambda output: (self.session / 'STOP').write_text('stop')
        with self.assertRaisesRegex(ValueError, 'Stop'):
            self.correct()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.state()['status'], 'stopped')

    def test_target_change_prevents_rewrite(self):
        self.setup_session()
        self.hook = lambda output: (self.repo / 'seed.txt').write_text('changed')
        with self.assertRaises(engine.PilotError):
            self.correct()
        self.assertEqual(len(self.calls), 1)

    def test_branch_change_prevents_rewrite(self):
        self.setup_session()
        self.hook = lambda output: self.git('checkout', '-b', 'feature/changed')
        with self.assertRaises(engine.PilotError):
            self.correct()
        self.assertEqual(len(self.calls), 1)

    def test_changed_authorized_configuration_stops_before_rewrite(self):
        self.setup_session()
        enabled = [True]
        self.hook = lambda output: enabled.__setitem__(0, False)
        with self.assertRaisesRegex(ValueError, 'configuration changed'):
            self.correct(guard=lambda: enabled[0])
        self.assertEqual(len(self.calls), 1)

    def test_no_replay_or_automatic_launch_from_historical_approval(self):
        self.setup_session()
        self.approve()
        self.session = self.batch / '02_Audit' / 'Audit_restart' / 'correction'
        with self.assertRaises(FileExistsError):
            self.correct()
        self.assertEqual(len(self.calls), 3)
        self.assertFalse(list((self.batch / '03_Runs').iterdir()))

    def test_protected_tasks_tests_policy_paths_and_requirements_cannot_be_removed(self):
        self.setup_session()
        mutations = [lambda v: v['tasks'].pop(), lambda v: v['tasks'][1].update(id='one'),
            lambda v: v['tasks'][0]['test_commands'].clear(),
            lambda v: v['tasks'][0].update(prompt='Different goal'),
            lambda v: v['tasks'][0].update(prompt=v['tasks'][0]['prompt'] + ' write other/secret.py'),
            lambda v: v.update(final_verification={})]
        for mutate in mutations:
            value = copy.deepcopy(self.document)
            mutate(value)
            with self.subTest(candidate=value), self.assertRaises(ValueError):
                plan_repair.protect(self.document, value)

    def test_invalid_report_never_enters_rewrite(self):
        self.setup_session()
        self.hook = lambda output: output.write_text('{"decision":"APPROVE"}')
        with self.assertRaises(ValueError):
            self.correct()
        self.assertEqual(len(self.calls), 1)

    def test_invalid_effort_before_any_call_and_unsupported_capability_preflight(self):
        self.setup_session()
        self.effort = None
        with self.assertRaises(ValueError):
            self.correct()
        self.assertEqual(self.calls, [])
        from auto_coding import reviewer_permissions as permissions
        with patch.object(permissions.shutil, 'which', return_value='codex'), patch.object(
                permissions, 'bounded_run', return_value=SimpleNamespace(returncode=0,
                stdout=json.dumps({'authenticated': True, 'supported': False}))) as command:
            with self.assertRaises(ReviewerEnvironmentError):
                permissions.check_audit_model('fake-audit-model', self.repo, effort='medium')
            self.assertEqual(json.loads(command.call_args.args[0][-1])[-1], ['fake-audit-model', 'medium'])
        self.assertEqual(self.calls, [])

    def test_legacy_high_and_nonhigh_receipt_resume_bind_frozen_effort(self):
        self.setup_session()
        state = self.approve()
        selected = Path(state['approved_plan'])
        tasks, fingerprint = engine.load_tasks(selected)
        evidence = plan_audit.read_json(Path(state['approved_audit']) / 'audit-evidence.json')
        binding = plan_audit.authorize(engine, state['approved_audit'], self.repo, fingerprint,
            tasks, state['identity']['verification_policy'], controller_tests=False)
        saved_state = {'plan_audit': binding, 'final_verification': state['identity']['verification_policy'], 'controller_tests': False}
        manifest = {'plan_audit': binding, 'initial_git_head': state['identity']['target']['head'],
                    'branch': state['identity']['target']['branch']}
        plan_audit.verify_resume(engine, saved_state, manifest, self.repo, fingerprint, tasks)
        self.assertEqual(evidence['configuration']['reasoning'], 'medium')
        with self.assertRaises(ValueError):
            plan_audit.validate_effort(None)
        _, _, _, legacy = plan_audit.audit_inputs(engine, self.plan, self.repo, model='fake-audit-model')
        self.assertEqual(legacy['reasoning'], 'high')
        self.assertEqual(len(self.calls), 3)

    def test_uncertain_cleanup_never_rewrites_and_preserves_repository_gate(self):
        self.setup_session()
        original = self.execute_loop
        def uncertain(*args, **kwargs):
            original(*args, **kwargs)
            return engine._CallResult(0, 'uncertain', False, False, True)
        self.execute_loop = uncertain
        with self.assertRaises(engine.PilotError):
            self.correct()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.state()['status'], 'stopped')

    def test_duplicate_keys_in_rewrite_output_stop_before_reaudit(self):
        self.setup_session()
        def duplicate(output):
            if output.name == 'candidate-answer.json':
                output.write_text('{"candidate":{},"candidate":{},"rationale":"x"}')
        self.hook = duplicate
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            self.correct()
        self.assertEqual(len(self.calls), 2)

    def test_persisted_desktop_authorization_change_stops_active_session(self):
        self.setup_session()
        from auto_coding.desktop_settings import write_settings
        settings = self.root / 'settings.json'
        profile = dict(model_audit='fake-audit-model', effort_audit='medium', model_a='a', model_b='b', effort_a='low', effort_b='medium')
        saved = {'profile': profile}
        write_settings(settings, saved)
        authorization = self.session.parent / 'desktop-audit.json'
        authorization.parent.mkdir(parents=True)
        _, _, identity, configuration = plan_audit.audit_inputs(engine, self.plan, self.repo,
            model='fake-audit-model', effort='medium', controller_tests=False)
        frozen = dict(correction=True, identity=identity, configuration=configuration,
            model_profile=profile, settings_path=str(settings), saved_settings=saved)
        engine.save_json(authorization, frozen)
        self.hook = lambda output: write_settings(settings, {'profile': {'effort_audit': 'high'}})
        with self.assertRaisesRegex(ValueError, 'configuration changed'):
            self.correct(authorization=authorization)
        self.assertEqual(len(self.calls), 1)

    def test_cli_effort_and_distinct_correction_action_plumb_exact_arguments(self):
        with patch.object(engine.shutil, 'which', return_value='codex'), patch.object(engine, 'audit_correct', return_value=0) as correction:
            self.assertEqual(engine.main(['audit-correct', '--repo', str(self.repo), '--logs', str(self.logs),
                '--audit-batch', str(self.root / 'batch'), '--audit-model', 'chosen', '--audit-effort', 'medium', str(self.plan)]), 0)
            self.assertEqual(correction.call_args.kwargs['effort'], 'medium')
            self.assertEqual(correction.call_args.kwargs['model'], 'chosen')
        with patch.object(engine.shutil, 'which', return_value='codex'), patch.object(engine, 'audit', return_value=0) as audit:
            self.assertEqual(engine.main(['audit', '--repo', str(self.repo), '--logs', str(self.logs),
                '--audit-model', 'chosen', '--audit-effort', 'low', str(self.plan)]), 0)
            self.assertEqual(audit.call_args.kwargs['effort'], 'low')

    def test_desktop_distinct_flow_selects_exact_revision_and_launches_once(self):
        self.setup_session()
        from auto_coding.desktop_control import DesktopController
        from auto_coding import desktop_control
        from test_dashboard_configuration import catalog_fixture
        from unittest.mock import Mock
        controller = DesktopController(self.root / 'app' / 'runs')
        controller.repo = self.repo
        models = catalog_fixture() + [dict(model='fake-audit-model', displayName='Auditor', efforts=['medium', 'high'], default='high')]
        checks = dict(branch='feature/audit', clean=True, errors=[], start_error=None, resume_error=None)
        self.enterContext(patch.object(controller, 'preflight', return_value=checks))
        self.enterContext(patch.object(desktop_control, 'load_catalog', return_value=models))
        self.assertTrue(controller.configure_batch('save', parent=self.batch.parent, selected=self.batch)['ok'])
        self.assertTrue(controller.select_plan(self.plan)['ok'])
        self.plan = controller.plan
        profile = dict(model_audit='fake-audit-model', effort_audit='medium', model_a='fixture-a', effort_a='medium',
                       model_b='fixture-b', effort_b='high', attempts=3, goal='')
        self.assertTrue(controller.apply_configuration(profile)['ok'])
        process = Mock(pid=12345)
        process.poll.return_value = None
        with patch.object(desktop_control, 'check_audit_model') as capability, patch.object(desktop_control, 'Popen', return_value=process) as spawn:
            result = controller.start_correcting_audit('fake-audit-model')
            self.assertTrue(result['ok'], result)
            argv = spawn.call_args.args[0]
            self.assertIn('audit-correct', argv)
            self.assertEqual(argv[argv.index('--audit-effort') + 1], 'medium')
            capability.assert_called_once_with('fake-audit-model', self.repo, effort='medium')
            child_environment = spawn.call_args.kwargs['env']
        self.session = controller.logs / 'correction'
        with patch.dict(os.environ, child_environment), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(engine.audit_correct(self.plan, self.repo, self.session, batch=self.batch,
                model='fake-audit-model', effort='medium', execute=self.execute_loop,
                authorization=controller.logs / 'desktop-audit.json'), 0)
        self.assertFalse(controller.audit_status()['start_approved'], 'Completion does not replay historical launch')
        process.poll.return_value = 0
        controller.poll()
        selected = controller.accept_corrected_plan()
        self.assertTrue(selected['ok'], selected)
        self.assertTrue(selected['audit']['start_approved'], selected)
        self.assertEqual(controller.plan, Path(self.state()['approved_plan']))
        with patch.object(desktop_control, 'Popen', return_value=Mock(pid=54321, poll=Mock(return_value=None))) as spawn:
            result = controller.start(attempts=3)
            self.assertTrue(result['ok'], result)
            self.assertIn(str(controller.plan), spawn.call_args.args[0])
            self.assertFalse(controller.start(attempts=3)['ok'])
            self.assertEqual(spawn.call_count, 1)

    def test_dashboard_correction_selects_exact_approval_and_confirms_start_once(self):
        self.dashboard_correction()

    def test_dashboard_correction_declined_start_never_repeats_confirmation(self):
        self.dashboard_correction('decline')

    def test_dashboard_correction_stop_revokes_revision_and_automatic_start(self):
        self.dashboard_correction('stop')

    def test_dashboard_correction_changed_settings_never_selects_or_launches(self):
        self.dashboard_correction('tamper')

    def test_reopened_approved_correction_continues_only_after_start_confirmation(self):
        self.dashboard_correction('reopen')

    def test_reopened_approved_correction_declined_start_does_not_launch(self):
        self.dashboard_correction('reopen-decline')

    def test_reopened_approved_correction_changed_settings_blocks_start(self):
        self.dashboard_correction('reopen-tamper')

    def test_controller_restart_recovers_approved_correction_without_automatic_ticket(self):
        self.dashboard_correction('reopen', restart=True)

    def dashboard_correction(self, mode='approve', *, restart=False):
        self.setup_session()
        from auto_coding.desktop_app import Bridge
        from auto_coding.desktop_control import DesktopController
        from auto_coding import desktop_control
        from test_dashboard_configuration import catalog_fixture
        from unittest.mock import Mock
        controller = DesktopController(self.root / 'app' / 'runs')
        controller.repo = self.repo
        models = catalog_fixture() + [dict(model='fake-audit-model', displayName='Auditor', efforts=['medium', 'high'], default='high')]
        checks = dict(branch='feature/audit', clean=True, errors=[], start_error=None, resume_error=None)
        self.enterContext(patch.object(controller, 'preflight', return_value=checks))
        self.enterContext(patch.object(desktop_control, 'load_catalog', return_value=models))
        self.assertTrue(controller.configure_batch('save', parent=self.batch.parent, selected=self.batch)['ok'])
        self.assertTrue(controller.select_plan(self.plan)['ok'])
        self.plan = controller.plan
        profile = dict(model_audit='fake-audit-model', effort_audit='medium', model_a='fixture-a', effort_a='medium',
                       model_b='fixture-b', effort_b='high', attempts=3, goal='')
        self.assertTrue(controller.apply_configuration(profile)['ok'])
        dialogs = Mock()
        dialogs.confirm.return_value = True
        if mode == 'decline':
            dialogs.confirm.side_effect = [True, False]
        bridge = Bridge(controller=controller, dialogs=dialogs)
        process = Mock(pid=12345, poll=Mock(return_value=None))
        with patch.object(desktop_control, 'check_audit_model'), patch.object(desktop_control, 'Popen', return_value=process) as spawn:
            result = bridge.start_correcting_audit('fake-audit-model', '', False, True)
            self.assertTrue(result['ok'], result)
            self.assertIsNotNone(bridge._automatic_start)
            argv = spawn.call_args.args[0]
            self.assertEqual(argv[argv.index('--audit-effort') + 1], 'medium')
            child_environment = spawn.call_args.kwargs['env']
        self.session = controller.logs / 'correction'
        with patch.dict(os.environ, child_environment), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(engine.audit_correct(self.plan, self.repo, self.session, batch=self.batch,
                model='fake-audit-model', effort='medium', execute=self.execute_loop,
                authorization=controller.logs / 'desktop-audit.json'), 0)
        if mode == 'stop':
            result = bridge.stop_after_task(controller.poll()['stop_identity'])
            self.assertTrue(result['ok'], result)
        elif mode == 'tamper':
            controller.settings_path.write_text('{}')
        process.poll.return_value = 0
        if mode.startswith('reopen'):
            # Finish durable process tracking but lose the session-only ticket.
            controller.poll()
            if restart:
                logs = controller.logs
                controller = DesktopController(self.root / 'app' / 'runs')
                self.enterContext(patch.object(controller, 'preflight', return_value=checks))
                self.assertTrue(controller.reopen(logs)['ok'])
                self.assertTrue(controller.refresh_models()['ok'])
            bridge = Bridge(controller=controller, dialogs=dialogs)
            self.assertIsNone(bridge._automatic_start)
            before_plan, before_logs = controller.plan, controller.logs
            snapshot = bridge.snapshot()['controller']
            self.assertEqual(snapshot['audit']['status'], 'APPROVE', snapshot)
            self.assertTrue(snapshot['audit']['verified'], snapshot)
            self.assertTrue(snapshot['audit']['correction_ready'], snapshot)
            self.assertTrue(snapshot['start_ready'], snapshot)
            self.assertEqual((controller.plan, controller.logs), (before_plan, before_logs), 'Polling is read-only')
            if mode == 'reopen-tamper':
                controller.settings_path.write_text('{}')
                self.assertFalse(bridge.snapshot()['controller']['start_ready'])
            dialogs.confirm.return_value = mode != 'reopen-decline'
            with patch.object(desktop_control, 'Popen', return_value=Mock(pid=54321, poll=Mock(return_value=None))) as spawn:
                result = bridge.start(3)
                self.assertEqual(result['ok'], mode == 'reopen', result)
                self.assertEqual(spawn.call_count, int(mode == 'reopen'))
                self.assertEqual(dialogs.confirm.call_count, 1 if mode == 'reopen-tamper' else 2)
                if mode != 'reopen-tamper':
                    self.assertEqual(controller.plan, Path(self.state()['approved_plan']))
            return
        running = Mock(pid=54321, poll=Mock(return_value=None))
        with patch.object(desktop_control, 'Popen', return_value=running) as spawn:
            bridge.snapshot()
            if mode != 'approve':
                self.assertEqual(spawn.call_count, 0)
                if mode == 'stop':
                    self.assertFalse(controller.accept_corrected_plan()['ok'])
                elif mode == 'tamper':
                    self.assertEqual(controller.plan, self.plan)
                    self.assertIn('changed', bridge._automatic_notice.lower())
                else:
                    self.assertIn('cancelled', bridge._automatic_notice.lower())
                confirmations = dialogs.confirm.call_count
                bridge.snapshot()
                self.assertEqual(dialogs.confirm.call_count, confirmations)
                self.assertEqual(spawn.call_count, 0)
                self.assertIsNone(bridge._automatic_start)
                return
            self.assertIsNone(bridge._automatic_notice, bridge._automatic_notice)
            self.assertEqual(controller.plan, Path(self.state()['approved_plan']))
            self.assertEqual(spawn.call_count, 1)
            self.assertIn(str(controller.plan), spawn.call_args.args[0])
            self.assertEqual(dialogs.confirm.call_count, 2)
            bridge.snapshot()
            self.assertEqual(spawn.call_count, 1)
            self.assertIsNone(bridge._automatic_start)

    def test_desktop_stop_binds_exact_correction_and_is_durable(self):
        self.setup_session()
        from auto_coding.desktop_control import DesktopController
        from unittest.mock import Mock
        controller = DesktopController(self.root / 'app' / 'runs')
        controller.repo, controller.plan, controller.logs = self.repo, self.plan, self.session.parent
        controller.logs.mkdir(parents=True)
        _, _, identity, configuration = plan_audit.audit_inputs(engine, self.plan, self.repo,
            model='fake-audit-model', effort='medium', controller_tests=False)
        engine.save_json(controller.logs / 'desktop-audit.json', dict(correction=True, identity=identity, configuration=configuration))
        controller.process = Mock(pid=12345, poll=Mock(return_value=None))
        controller._metadata(controller.logs, pid=12345, status='running')
        binding = controller.poll()['stop_identity']
        self.assertTrue(binding)
        self.assertFalse(controller.stop_after_task(dict(binding, run_id='stale'))['ok'])
        self.assertTrue(controller.stop_after_task(binding)['ok'])
        self.assertTrue(controller.poll()['stop_requested'])
        with self.assertRaisesRegex(ValueError, 'Stop'):
            self.correct()
        self.assertEqual(self.calls, [])

    def test_stop_after_approval_revokes_exact_revision_before_launch(self):
        self.setup_session()
        state = self.approve()
        (self.session / 'STOP').write_text('stop')
        with self.assertRaisesRegex(ValueError, 'Stop'):
            plan_audit.load_evidence(engine, state['approved_audit'], self.repo,
                engine.load_tasks(Path(state['approved_plan']))[1], ['one', 'two'])
        self.assertFalse(list((self.batch / '03_Runs').iterdir()))

    def test_unsupported_selected_effort_stops_coordinator_before_model_invocation(self):
        self.setup_session()
        with patch.object(plan_audit, 'unwrap', return_value=engine.call), patch.object(engine, 'workflow_preflight'), patch(
                'auto_coding.reviewer_permissions.check_audit_model', side_effect=ReviewerEnvironmentError('unsupported medium')):
            with self.assertRaisesRegex(ReviewerEnvironmentError, 'unsupported'):
                self.correct()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.state()['status'], 'stopped')
        self.assertEqual(self.state()['rewrites'], 0)

    def test_reordering_keeps_every_task_requirement_and_requires_independent_approval(self):
        self.setup_session()
        candidate = copy.deepcopy(self.document)
        candidate['tasks'].reverse()
        self.candidates = [candidate]
        state = self.approve()
        approved = json.loads(Path(state['approved_plan']).read_text())
        self.assertEqual([task['id'] for task in approved['tasks']], ['two', 'one'])
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(approved['tasks'][1], self.document['tasks'][0])

    def test_oversized_rewrite_answer_stops_without_reaudit(self):
        self.setup_session()
        def oversized(output):
            if output.name == 'candidate-answer.json':
                output.write_bytes(b' ' * (plan_repair.MAX_BYTES + 1))
        self.hook = oversized
        with self.assertRaisesRegex(ValueError, 'oversized'):
            self.correct()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.state()['status'], 'stopped')

    def test_uncertain_rewrite_preflight_retains_process_protection_without_model_call(self):
        self.setup_session()
        real_preflight = engine.workflow_preflight
        error = RuntimeError('Uncertain preflight process')
        error.process_started, error.cleanup_confirmed = True, False
        def preflight(repo, logs, *args, **kwargs):
            if logs.name == 'call-001':
                raise error
            return real_preflight(repo, logs, *args, **kwargs)
        with patch.object(engine, 'workflow_preflight', side_effect=preflight), patch.object(
                plan_repair, 'preserve_process_uncertainty', wraps=plan_repair.preserve_process_uncertainty) as preserve:
            with self.assertRaisesRegex(RuntimeError, 'Uncertain'):
                self.correct()
            preserve.assert_called_once()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.state()['status'], 'stopped')

    def test_profile_migration_capability_validation_and_explicit_missing_effort(self):
        from auto_coding.model_catalog import validate_profile
        models = [{'model': 'fixture', 'efforts': ['medium', 'high']}]
        legacy = dict(model_audit='fixture', model_a='fixture', model_b='fixture', effort_a='high', effort_b='high', attempts=3, goal='')
        self.assertEqual(validate_profile(legacy, models)['effort_audit'], 'high')
        explicit = dict(legacy, effort_audit='medium')
        self.assertEqual(validate_profile(explicit, models)['effort_audit'], 'medium')
        for invalid in ('unsupported', None, ''):
            with self.subTest(effort=invalid), self.assertRaises(ValueError):
                validate_profile(dict(legacy, effort_audit=invalid), models)
