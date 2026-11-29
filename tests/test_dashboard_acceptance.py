"""Integrated desktop/CLI journeys with real Git and durable authorization.

Only the child process and model executors are fake. Audit validation, launch
reservations, CLI parsing, reviews, checkpoints, recovery and final verification
are production code. The fake A runs real focused tests; B only reads code.
"""
import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from unittest.mock import Mock, patch

from auto_coding import event_log, plan_audit, run_lifecycle, simple_run as runner
from auto_coding.desktop_app import Bridge, HTML
from auto_coding.desktop_control import DesktopController
from test_dashboard_configuration import catalog_fixture, configure_fixture


class Clock(datetime.datetime):
    elapsed = 0

    @classmethod
    def now(cls, tz=None):
        value = cls(2026, 1, 1, tzinfo=datetime.timezone.utc) + datetime.timedelta(seconds=cls.elapsed)
        return value.astimezone(tz) if tz else value.replace(tzinfo=None)


class Child:
    """Deferred Popen: the test explicitly executes its exact CLI argv/env."""
    pid = 424242

    def __init__(self, argv, **options):
        self.argv, self.options, self.code = argv, options, None
        assert options['shell'] is False
        assert options['stdin'] == subprocess.DEVNULL

    def poll(self):
        return self.code


class DashboardAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'AUTOCODING_FINAL_TEST_BACKEND': 'mxc'}))
        self.enterContext(patch('auto_coding.desktop_control.load_catalog', return_value=catalog_fixture()))
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / 'target'
        self.repo.mkdir()
        self.git('init', '-b', 'feature/acceptance')
        self.git('config', 'user.name', 'Acceptance fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.source = self.repo / 'app.py'
        self.source.write_text('# Three dependent steps\n')
        (self.repo / 'test_app.py').write_text(
            'import unittest\nimport app\nclass AppTests(unittest.TestCase):\n'
            '    def test_one(self): self.assertEqual(app.one(), 1)\n'
            '    def test_two(self): self.assertEqual(app.two(), 2)\n'
            '    def test_three(self): self.assertEqual(app.three(), 3)\n')
        self.git('add', '-A')
        self.git('commit', '-m', 'Seed disposable acceptance fixture')
        self.initial = self.git('rev-parse', 'HEAD')
        self.ids = ['one', 'two', 'three']
        self.parts = ['def one(): return 1\n', 'def two(): return one() + 1\n',
                      'def three(): return two() + 1\n']
        self.focused = [[sys.executable, '-B', '-m', 'unittest', 'test_app.AppTests.test_' + key]
                        for key in self.ids]
        self.final = [sys.executable, '-B', '-m', 'unittest', 'test_app']
        self.plan = self.root / 'plan.json'
        self.plan.write_text(json.dumps({'tasks': [
            {'id': key, 'prompt': 'Implement ' + key + ' using the preceding step; run its focused test',
             'test_commands': [self.focused[i]]} for i, key in enumerate(self.ids)],
            'final_verification': {'test_commands': [self.final], 'minimum_tests': 3, 'timeout_seconds': 30}}))
        self.audit_dir = self.root / 'cli-audit'
        self.run_logs = self.root / 'cli-run'
        self.controller = DesktopController(self.root / 'runs')
        self.dialogs = Mock()
        self.dialogs.confirm.return_value = True
        self.bridge = Bridge(controller=self.controller, dialogs=self.dialogs,
                             controller_factory=lambda: DesktopController(self.root / 'runs'))
        self.assertTrue(self.bridge.select_repo(str(self.repo))['ok'])
        self.assertTrue(self.bridge.select_plan(str(self.plan))['ok'])
        self.assertTrue(self.bridge.apply_configuration(configure_fixture(self.controller, 'fixture-auditor'))['ok'])
        self.calls, self.audits, self.children = [], [], []
        self.decision, self.reject_once, self.stop_on_a = 'APPROVE', False, False
        Clock.elapsed = 0
        self.enterContext(patch.object(event_log.datetime, 'datetime', Clock))
        # Fail closed if any test accidentally reaches the real model launcher.
        self.real_call = runner.call
        def git_only(argv, *args, **kwargs):
            self.assertEqual(argv[0], 'git', 'Real model execution forbidden')
            self.assertNotIn(argv[1], ('push', 'merge', 'rebase', 'reset'),
                             'Acceptance runs must keep approved checkpoints local')
            return self.real_call(argv, *args, **kwargs)
        self.enterContext(patch.object(runner, 'call', side_effect=git_only))
        self.enterContext(patch('auto_coding.desktop_control.check_audit_model'))
        self.spawn = self.enterContext(patch('auto_coding.desktop_control.Popen', side_effect=self.spawn_child))
        locate = shutil.which
        self.enterContext(patch.object(runner.shutil, 'which', side_effect=lambda name, *a, **kw:
            'fake-codex' if name == 'codex' else locate(name, *a, **kw)))
        original_audit, original_run = runner.audit, runner.run
        self.enterContext(patch.object(runner, 'audit', side_effect=lambda *a, **kw:
            original_audit(*a, execute=self.auditor, **kw)))
        self.enterContext(patch.object(runner, 'run', side_effect=lambda *a, **kw:
            original_run(*a, execute=self.execute, **kw)))

    def git(self, *argv):
        return subprocess.run(['git', *argv], cwd=self.repo, capture_output=True,
                              text=True, check=True, timeout=15).stdout.strip()

    def spawn_child(self, argv, **options):
        child = Child(argv, **options)
        self.children.append(child)
        return child

    def cli(self, argv, env=None):
        output = io.StringIO()
        with patch.dict(os.environ, env or {}), contextlib.redirect_stdout(output), \
                contextlib.redirect_stderr(output):
            code = runner.main(argv)
        self.last_cli_output = output.getvalue()
        return code

    def finish_child(self):
        child = self.children[-1]
        child.code = self.cli(child.argv[4:], child.options['env'])
        self.bridge._controller.poll()
        return child.code

    def automatic_audit(self):
        parent = self.root / 'batches'
        parent.mkdir()
        created = self.bridge.create_batch(str(parent), 'Automatic')
        self.assertTrue(created['ok'], created)
        self.assertTrue(self.bridge.save_batch(str(parent), created['path'])['ok'])
        self.assertTrue(self.bridge.select_plan(str(self.plan))['ok'])
        self.assertTrue(self.bridge.apply_configuration(dict(self.controller.configuration))['ok'])
        result = self.bridge.start_audit('fixture-auditor', '')
        self.assertTrue(result['ok'], result)
        self.assertIsNotNone(self.bridge._automatic_start)
        return self.children[-1]

    def assert_automatic_blocked(self):
        for _ in range(3):
            self.bridge.snapshot()
        self.assertEqual(len(self.children), 1)
        self.assertIsNone(self.bridge._automatic_start)
        self.assertEqual(self.calls, [])

    def fresh_saved_session(self):
        """Use the normal startup/storage path, independent of legacy fixtures."""
        self.enterContext(patch.dict(os.environ, {
            'AUTOCODING_CONFIG_DIR': str(self.root / 'session-settings')}))
        self.controller = DesktopController()
        self.bridge = Bridge(controller=self.controller, dialogs=self.dialogs)
        self.assertTrue(self.bridge.select_repo(str(self.repo))['ok'])
        idle = self.bridge.snapshot()
        self.assertIsNone(self.controller.plan)
        self.assertFalse(idle['controller']['configuration_ready'])
        self.assertEqual(self.children, [])
        parent = self.root / 'saved-batches'
        created = self.bridge.create_batch(str(parent), 'Acceptance batch')
        self.assertTrue(created['ok'], created)
        self.assertTrue(self.bridge.save_batch(str(parent), created['path'])['ok'])
        preferences = dict(model_audit='fixture-auditor', effort_audit='high',
                           model_a='fixture-a', effort_a='medium',
                           model_b='fixture-b', effort_b='high')
        self.assertTrue(self.bridge.save_model_preferences(preferences)['ok'])
        # A new application restores choices, never a launch ticket or a plan.
        self.controller = DesktopController()
        self.bridge = Bridge(controller=self.controller, dialogs=self.dialogs)
        self.assertTrue(self.bridge.select_repo(str(self.repo))['ok'])
        self.assertEqual(self.controller.model_preferences, preferences)
        self.assertEqual(self.controller.batch.selected, Path(created['path']))
        for _ in range(2):
            self.bridge.snapshot()
        self.assertEqual(self.children, [])
        self.assertEqual(self.dialogs.confirm.call_count, 0)
        self.assertIsNone(self.bridge._automatic_start)
        self.assertTrue(self.bridge.select_plan(str(self.plan))['ok'])
        self.assertEqual(self.controller.plan.read_bytes(), self.plan.read_bytes())
        self.assertEqual(self.controller.plan.parent, Path(created['path']) / '01_Plans')
        profile = {key: value for key, value in preferences.items() if key != 'effort_audit'}
        profile.update(attempts=3, goal='')
        self.assertTrue(self.bridge.apply_configuration(profile)['ok'])
        return Path(created['path'])

    def test_saved_startup_automatic_run_local_checkpoints_final_result_and_zip(self):
        batch = self.fresh_saved_session()
        self.assertTrue(self.bridge.start_audit('fixture-auditor')['ok'])
        audit_logs = self.controller.logs
        imported_plan = self.controller.plan
        self.assertEqual(audit_logs.parent, batch / '02_Audit')
        self.assertEqual(self.finish_child(), 0)
        self.bridge.snapshot()  # Completed audit requests native Start confirmation.
        self.assertEqual(len(self.children), 2)
        self.assertEqual(self.dialogs.confirm.call_count, 2)
        child = self.children[-1]
        self.assertEqual(child.argv[-1], str(imported_plan))
        approval = child.argv[child.argv.index('--approved-audit') + 1]
        self.assertEqual(Path(approval), audit_logs / 'audit')
        self.assertNotIn('--auto-push-repository', child.argv)
        trusted_source = str(Path(runner.__file__).resolve().parents[1])
        self.assertEqual(child.options['cwd'], trusted_source)
        self.assertEqual(child.options['env']['PYTHONPATH'], trusted_source)
        self.assertNotIn('PYTHONHOME', child.options['env'])
        self.run_logs = self.controller.logs
        self.assertEqual(self.run_logs.parent, batch / '03_Runs')
        self.assertEqual(self.finish_child(), 0, self.last_cli_output)
        done = self.completed()
        self.assertFalse(done['state']['auto_push'])
        self.assertEqual(self.calls, ['A', 'B'] * 3 + ['final'])
        before = {path: path.read_bytes() for root in (audit_logs, self.run_logs)
                  for path in root.rglob('*') if path.is_file()}
        for method, kind in ((self.bridge.download_audit, 'audit'), (self.bridge.download_logs, 'run')):
            result = method()
            self.assertTrue(result['ok'], result)
            archive_path = Path(result['path'])
            self.assertEqual(archive_path.parent, batch / '04_Exports')
            with zipfile.ZipFile(archive_path) as archive:
                self.assertIsNone(archive.testzip())
                manifest = json.loads(archive.read('manifest.json'))
                self.assertEqual(manifest['kind'], kind)
                self.assertFalse(manifest['partial_snapshot'])
                self.assertIn('evidence/plan/' + imported_plan.name, archive.namelist())
                if kind == 'run':
                    state = json.loads(archive.read('evidence/state.json'))
                    self.assertEqual(state['completed'], self.ids)
                    self.assertEqual(state['final_verification_result']['test_count'], 3)
        self.dialogs.save.assert_not_called()
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        for _ in range(3):
            self.bridge.snapshot()
        self.assertEqual(len(self.children), 2)
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.assertEqual(self.git('remote'), '')

    def test_saved_session_stop_during_audit_never_launches_run(self):
        self.fresh_saved_session()
        self.assertTrue(self.bridge.start_audit('fixture-auditor')['ok'])
        self.assertTrue(self.bridge.snapshot()['controller']['automatic_start_pending'])
        result = self.bridge.stop_after_task(None)
        self.assertTrue(result['ok'], result)
        self.assertIn('read-only audit finishes normally', result['message'])
        self.assertFalse(self.bridge.snapshot()['controller']['automatic_start_pending'])
        self.assertEqual(self.finish_child(), 0, self.last_cli_output)
        self.assert_automatic_blocked()
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.initial)

    def test_saved_session_rejected_audit_exports_zip_without_run(self):
        batch = self.fresh_saved_session()
        self.decision = 'BLOCK'
        self.assertTrue(self.bridge.start_audit('fixture-auditor')['ok'])
        self.assertEqual(self.finish_child(), 1, self.last_cli_output)
        self.assert_automatic_blocked()
        result = self.bridge.download_audit()
        self.assertTrue(result['ok'], result)
        self.assertEqual(Path(result['path']).parent, batch / '04_Exports')
        with zipfile.ZipFile(result['path']) as archive:
            self.assertIsNone(archive.testzip())
            manifest = json.loads(archive.read('manifest.json'))
            self.assertEqual(manifest['kind'], 'audit')
            self.assertFalse(manifest['partial_snapshot'])
            self.assertIn('evidence/audit/audit-report.json', archive.namelist(), manifest['files'])
            report = json.loads(archive.read('evidence/audit/audit-report.json'))
            self.assertEqual(report['decision'], 'BLOCK')
            expected_plan = json.loads(self.plan.read_bytes())
            for task in expected_plan['tasks']:
                task['prompt'] = '[redacted]'
            self.assertEqual(json.loads(archive.read('evidence/plan/' + self.controller.plan.name)),
                             expected_plan)
        self.dialogs.save.assert_not_called()
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.initial)

    def test_saved_session_stopped_automatic_run_never_restarts(self):
        self.fresh_saved_session()
        self.assertTrue(self.bridge.start_audit('fixture-auditor')['ok'])
        self.assertEqual(self.finish_child(), 0)
        self.bridge.snapshot()
        self.assertEqual(len(self.children), 2)
        self.run_logs = self.controller.logs
        self.stop_on_a = True
        self.assertEqual(self.finish_child(), 1)
        for _ in range(3):
            stopped = self.bridge.snapshot()
        self.assertEqual(stopped['state']['status'], 'stopped')
        self.assertEqual(stopped['state']['completed'], ['one'], self.last_cli_output)
        self.assertEqual(self.calls, ['A', 'B'])
        self.assertEqual(len(self.children), 2)
        head = self.git('rev-parse', 'HEAD')
        self.controller = DesktopController()
        self.bridge = Bridge(controller=self.controller, dialogs=self.dialogs)
        self.assertTrue(self.bridge.select_repo(str(self.repo))['ok'])
        for _ in range(2):
            self.bridge.snapshot()
        self.assertEqual(len(self.children), 2)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)

    def test_automatic_start_waits_for_exit_recovers_lost_callback_and_consumes_once(self):
        child = self.automatic_audit()
        code = self.cli(child.argv[4:], child.options['env'])
        self.assertEqual(code, 0)
        for _ in range(2):
            self.bridge.snapshot()  # Durable approval alone cannot prove completion.
        self.assertEqual(len(self.children), 1)
        child.code = code  # No completion callback: the next snapshot recovers it.
        self.bridge.snapshot()
        self.assertEqual(len(self.children), 2)
        self.assertIn('--approved-audit', self.children[-1].argv)
        self.assertNotIn('--auto-push-repository', self.children[-1].argv)
        self.assertEqual(self.dialogs.confirm.call_count, 2)
        for _ in range(3):
            self.bridge.snapshot()
        self.assertEqual(len(self.children), 2)

    def test_automatic_start_declined_confirmation_is_never_retried(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        self.dialogs.confirm.return_value = False
        self.assert_automatic_blocked()
        self.assertEqual(self.dialogs.confirm.call_count, 2)

    def test_automatic_start_without_native_dialogs_never_launches(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        self.bridge._dialogs = None
        self.assert_automatic_blocked()

    def test_automatic_start_stop_between_approval_and_launch(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        self.bridge.stop_after_task(None)
        self.assert_automatic_blocked()

    def test_automatic_start_stop_during_native_confirmation(self):
        import threading
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        threads = []
        def stop(_):
            thread = threading.Thread(target=lambda: self.bridge.stop_after_task(None))
            threads.append(thread)
            thread.start()
            self.assertTrue(self.bridge._auto_cancel.wait(5))
            return True
        self.dialogs.confirm.side_effect = stop
        self.assert_automatic_blocked()
        for thread in threads:
            thread.join(5)
            self.assertFalse(thread.is_alive())

    def test_automatic_start_overlapping_manual_start_and_repeated_event(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        def manual(_):
            self.bridge.snapshot()  # Reentrant poll cannot reuse a consumed ticket.
            self.assertFalse(self.bridge.start()['ok'])
            return True
        self.dialogs.confirm.side_effect = manual
        self.assert_automatic_blocked()

    def test_automatic_start_restart_does_not_restore_ticket(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        self.bridge = Bridge(controller=self.controller, dialogs=self.dialogs)
        self.assert_automatic_blocked()

    def test_automatic_start_manual_start_consumes_pending_transition(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        self.assertTrue(self.bridge.start()['ok'])
        for _ in range(3):
            self.bridge.snapshot()
        self.assertEqual(len(self.children), 2)

    def test_automatic_start_rejects_saved_configuration_change(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        saved = json.loads(self.controller.settings_path.read_text())
        saved['profile']['attempts'] = 4
        self.controller.settings_path.write_text(json.dumps(saved))
        self.assert_automatic_blocked()

    def test_automatic_start_rejects_audit_process_failure_even_with_approval(self):
        child = self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        child.code = 1
        self.assert_automatic_blocked()

    def test_automatic_start_rejects_uncertain_cleanup(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        self.controller._launch_uncertain = True
        self.assert_automatic_blocked()

    def test_automatic_start_rejects_malformed_evidence(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        (self.controller.logs / 'audit' / 'audit-evidence.json').write_text('{}')
        self.assert_automatic_blocked()

    def test_automatic_start_rejects_changed_plan(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        self.controller.plan.write_text('{}')
        self.assert_automatic_blocked()

    def test_automatic_start_rejects_changed_head(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        self.git('commit', '--allow-empty', '-m', 'Changed target')
        self.assert_automatic_blocked()

    def test_automatic_start_rejects_nonapproval(self):
        self.decision = 'REVISE'
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 1)
        self.assert_automatic_blocked()

    def test_automatic_start_rejects_rejection(self):
        self.decision = 'REJECT'
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 1)
        self.assert_automatic_blocked()

    def test_automatic_start_rejects_block(self):
        self.decision = 'BLOCK'
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 1)
        self.assert_automatic_blocked()

    def test_automatic_start_does_not_arm_reused_historical_approval(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        result = self.bridge.start_audit('fixture-auditor', '')
        self.assertTrue(result['reused'], result)
        self.assert_automatic_blocked()

    def test_automatic_start_rejects_overlapping_active_run(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        self.controller.process = Mock()
        self.controller.process.poll.return_value = None
        self.assert_automatic_blocked()

    def test_automatic_start_stop_during_final_input_verification(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        original = self.controller.automatic_audit_context
        def stop_during_check():
            context = original()
            self.bridge.stop_after_task(None)
            return context
        def confirm(_):
            self.controller.automatic_audit_context = stop_during_check
            return True
        self.dialogs.confirm.side_effect = confirm
        self.assert_automatic_blocked()

    def test_automatic_start_stop_during_controller_preflight_cleans_reservation(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        audit_logs = self.controller.logs
        original = self.controller.refresh_models
        def stop_during_discovery():
            result = original()
            if self.controller.logs != audit_logs:
                self.bridge._auto_cancel.set()
            return result
        self.controller.refresh_models = stop_during_discovery
        self.assert_automatic_blocked()
        from auto_coding.repository_ownership import execution_lock
        lock = execution_lock(self.repo, '.job.lock')
        self.assertTrue(lock is None or not lock.exists())
        metadata = json.loads((self.controller.logs / 'desktop-run.json').read_text())
        self.assertEqual(metadata['status'], 'stopped')

    def test_automatic_start_stop_after_final_guard_prevents_spawn(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        original = self.bridge._check_automatic_start
        threads = []

        def checked(ticket, *, spawning=False):
            original(ticket, spawning=spawning)
            if spawning:
                # Stop lands after the final input/cancellation check returned,
                # exactly where the former check-then-Popen race existed.
                thread = threading.Thread(target=lambda: self.bridge.stop_after_task(None))
                threads.append(thread)
                thread.start()
                self.assertTrue(ticket['cancel'].wait(5))

        with patch.object(self.bridge, '_check_automatic_start', side_effect=checked):
            self.assert_automatic_blocked()
        for thread in threads:
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(threads), 1)
        from auto_coding.repository_ownership import execution_lock
        lock = execution_lock(self.repo, '.job.lock')
        self.assertTrue(lock is None or not lock.exists())
        metadata = json.loads((self.controller.logs / 'desktop-run.json').read_text())
        self.assertEqual(metadata['status'], 'stopped')

    def test_automatic_spawn_serializes_stop_then_uses_ordinary_stop(self):
        self.automatic_audit()
        self.assertEqual(self.finish_child(), 0)
        threads, results = [], []
        entered = threading.Event()

        def stop():
            entered.set()
            results.append(self.bridge.stop_after_task(None))

        def spawn(argv, **options):
            acquired = self.bridge._auto_spawn_lock.acquire(blocking=False)
            if acquired:
                self.bridge._auto_spawn_lock.release()
            self.assertFalse(acquired, 'Popen must share the cancellation lock')
            thread = threading.Thread(target=stop)
            threads.append(thread)
            thread.start()
            self.assertTrue(entered.wait(5))
            self.assertFalse(self.bridge._auto_cancel.is_set())
            return self.spawn_child(argv, **options)

        with patch('auto_coding.desktop_control.Popen', side_effect=spawn), patch.object(
                self.controller, 'stop_after_task', wraps=self.controller.stop_after_task) as ordinary_stop:
            self.bridge.snapshot()
            for thread in threads:
                thread.join(5)
                self.assertFalse(thread.is_alive())
            ordinary_stop.assert_called_once_with(None)
        self.assertEqual(len(self.children), 2)
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]['ok'])  # No valid durable stop identity yet.
        self.assertTrue(self.bridge._auto_cancel.is_set())
        for _ in range(3):
            self.bridge.snapshot()
        self.assertEqual(len(self.children), 2)

    def cli_audit(self):
        return self.cli(['audit', '--repo', str(self.repo), '--logs', str(self.audit_dir),
                         '--audit-model', 'fixture-auditor', str(self.plan)])

    def cli_start(self, resume=False):
        return self.cli(['start', '--repo', str(self.repo), '--logs', str(self.run_logs),
                         *(['--resume'] if resume else ['--approved-audit', str(self.audit_dir)]),
                         *(['--model-a', 'fixture-a', '--model-b', 'fixture-b', '--reasoning-a', 'medium', '--reasoning-b', 'high']
                           if resume and (self.run_logs / 'desktop-models.json').exists() else []), str(self.plan)])

    def auditor(self, argv, cwd, timeout, *, prompt):
        self.audits.append(argv)
        self.assertEqual(cwd, self.repo)
        self.assertIn('model_reasoning_effort="high"', argv)
        self.assertTrue(any('extends=":read-only"' in value for value in argv))
        report = {'decision': self.decision, 'summary': 'Reviewed all three dependent steps', 'overall_risk': 'low',
                  'tasks': [{'task_id': key, 'findings': ['Dependency and focused check specified'],
                             'recommended_changes': [], 'blocking_issues': []} for key in self.ids],
                  'recommended_changes': ['Clarify requirements'] if self.decision == 'REVISE' else [],
                  'blocking_issues': ['Unresolved requirement'] if self.decision == 'BLOCK' else []}
        Path(argv[argv.index('--output-last-message') + 1]).write_text(json.dumps(report))
        return runner._CallResult(0, 'Auditor response', False, True, True)

    def execute(self, argv, cwd, timeout, *, prompt=None):
        self.assertEqual(cwd, self.repo)
        state = plan_audit.read_json(self.run_logs / 'state.json')
        if argv == self.final:
            self.assertEqual(state['completed'], self.ids)
            self.assertEqual(self.git('status', '--porcelain'), '')
            self.calls.append('final')
            Clock.elapsed += 10
            return self.real_call(argv, cwd, timeout)
        # No focused command is dispatched by the controller. Fake A owns it.
        self.assertIn('--output-last-message', argv)
        answer = Path(argv[argv.index('--output-last-message') + 1])
        index = len(state['completed'])
        self.assertIn(self.ids[index], prompt)
        role = 'b' if '--output-schema' in argv else 'a'
        profile = state.get('model_profile') or {}
        if profile.get('model_' + role):
            self.assertEqual(argv[argv.index('--model') + 1], profile['model_' + role])
            self.assertIn('model_reasoning_effort=' + json.dumps(profile['reasoning_' + role]), argv)
        if '--output-schema' in argv:
            self.calls.append('B')
            self.assertIn('Do not execute tests, linting, builds or verification commands', prompt)
            self.assertTrue(any('extends=":read-only"' in value for value in argv))
            rejected = self.reject_once
            self.reject_once = False
            verdict = {'decision': 'REJECTED' if rejected else 'APPROVED',
                       'issues': ['Correct one() to return 1'] if rejected else [],
                       'summary': 'Incorrect value' if rejected else 'Implementation meets requirements',
                       'verification': {'status': 'not_run', 'details': 'Code review only'}}
            answer.write_text(json.dumps(verdict))
        else:
            self.calls.append('A')
            self.assertEqual(state['completed'], self.ids[:index])
            self.assertIn(json.dumps([self.focused[index]]), prompt)
            if len(self.calls) > 1 and self.calls[-2] == 'B' and index == 0:
                self.assertIn('Correct one()', prompt)
            # Build from the real approved predecessors, including correction.
            content = '# Three dependent steps\n' + ''.join(self.parts[:index + 1])
            if self.reject_once:
                content = content.replace('return 1', 'return 0')
            self.source.write_text(content)
            result = self.real_call(self.focused[index], cwd, timeout)
            self.assertEqual(result[0], 1 if self.reject_once else 0, result[1])
            answer.write_text('Executed ' + json.dumps(self.focused[index]) + '\n' + result[1])
            if self.stop_on_a:
                self.stop_on_a = False
                identity = self.bridge.job_status()['stop_identity']
                self.assertTrue(self.bridge.stop_after_task(identity)['ok'])
                self.assertTrue(self.bridge.stop_after_task(identity)['ok'])
        Clock.elapsed += 5
        return runner._CallResult(0, 'Fake agent finished', False, True, True)

    def gui_audit(self):
        self.assertTrue(self.bridge.job_status()['audit_ready'])
        self.assertTrue(self.bridge.start_audit('fixture-auditor')['ok'])
        self.assertFalse(self.bridge.start_audit('fixture-auditor')['ok'])
        self.assertEqual(self.spawn.call_count, 1)
        self.assertEqual(self.finish_child(), 0 if self.decision == 'APPROVE' else 1)
        self.audit_dir = Path(self.bridge.job_status()['audit']['directory'])
        self.assertEqual(len(self.audits), 1)
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.initial)
        self.assertEqual(self.git('status', '--porcelain'), '')

    def completed(self):
        data = self.bridge.snapshot()
        self.assertEqual(data['state']['status'], 'completed')
        self.assertEqual(data['state']['completed'], self.ids)
        self.assertEqual(data['task_count'], 3)
        self.assertEqual(data['summary']['current'], 3)
        self.assertTrue(data['summary']['completion_confirmed'])
        self.assertEqual(data['summary']['duration_seconds'], Clock.elapsed)
        state = data['state']
        self.assertEqual(state['final_verification_result']['test_count'], 3)
        self.assertEqual(state['final_verification_result']['head'], self.git('rev-parse', 'HEAD'))
        self.assertTrue(runner.final_evidence_valid(self.repo, self.run_logs, state))
        approved = [item for item in state['history'] if item.get('commit')]
        self.assertEqual([item['task'] for item in approved], self.ids)
        self.assertEqual(self.git('rev-list', '--count', self.initial + '..HEAD'), '3')
        self.assertTrue(all(item['tests'] == [] for item in state['history']))
        events = data['events']
        self.assertLess(max(e['seq'] for e in events if e['event'] == 'checkpoint_committed'),
                        next(e['seq'] for e in events if e['event'] == 'final_verification_started'))
        return data

    def test_selected_json_audit_once_native_start_three_checkpoints_completed(self):
        idle = self.bridge.snapshot()
        self.assertFalse(idle['controller']['start_ready'])
        self.gui_audit()
        approved = self.bridge.snapshot()
        self.assertEqual(approved['controller']['audit']['status'], 'APPROVE')
        self.assertTrue(approved['controller']['audit']['verified'])
        self.assertTrue(approved['controller']['start_ready'])
        self.dialogs.confirm.return_value = False
        self.assertTrue(self.bridge.start()['cancelled'])
        self.assertEqual(self.spawn.call_count, 1)
        self.dialogs.confirm.return_value = True
        result = self.bridge.start()
        self.assertTrue(result['ok'], result)
        self.assertIn('Approved audit: ' + str(self.audit_dir), self.dialogs.confirm.call_args.args[0])
        self.run_logs = self.controller.logs
        self.assertFalse(self.bridge.start()['ok'])
        self.assertEqual(self.spawn.call_count, 2)
        self.assertEqual(self.finish_child(), 0)
        done = self.completed()
        self.assertEqual(self.calls, ['A', 'B'] * 3 + ['final'])
        self.render_snapshots([idle, approved, done])
        before = {'calls': list(self.calls), 'head': self.git('rev-parse', 'HEAD')}
        self.assertTrue(self.bridge.open_run(str(self.run_logs))['ok'])
        self.completed()
        self.assertFalse(self.bridge.job_status()['resume_ready'])
        self.assertEqual(self.cli_start(resume=True), 0)
        self.assertEqual(self.calls, before['calls'])
        self.assertEqual(self.git('rev-parse', 'HEAD'), before['head'])
        self.assertEqual(len(self.audits), 1)

    def render_snapshots(self, snapshots):
        node = shutil.which('node')
        self.assertIsNotNone(node, 'Node.js is required for acceptance UI checks')
        fixture = self.root / 'ui.json'
        fixture.write_text(json.dumps({'html': HTML, 'script': HTML.split('<script>')[1].split('</script>')[0],
                                      'snapshots': snapshots}), encoding='utf-8')
        from test_desktop_ui import RUN_COMMONJS
        result = subprocess.run([node, '-e', RUN_COMMONJS,
            str(Path(__file__).with_name('dashboard_acceptance_ui.cjs')), str(fixture)],
            capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_cli_audit_gui_start_same_evidence(self):
        self.assertEqual(self.cli_audit(), 0)
        evidence = (self.audit_dir / 'audit-evidence.json').read_bytes()
        self.assertTrue(self.bridge.open_run(str(self.audit_dir))['ok'])
        self.assertTrue(self.bridge.select_plan(str(self.plan))['ok'])
        self.assertTrue(self.bridge.job_status()['start_ready'])
        self.assertTrue(self.bridge.start()['ok'])
        self.assertEqual(self.children[-1].argv[self.children[-1].argv.index('--approved-audit') + 1], str(self.audit_dir))
        self.run_logs = self.bridge._controller.logs
        self.assertEqual(self.finish_child(), 0)
        self.completed()
        self.assertEqual((self.audit_dir / 'audit-evidence.json').read_bytes(), evidence)
        self.assertEqual(len(self.audits), 1)

    def test_gui_audit_cli_start_reopen_exact_status_tasks_logs_and_exports(self):
        self.gui_audit()
        self.assertEqual(self.cli_start(), 0)
        self.assertFalse((self.run_logs / 'desktop-run.json').exists())
        self.assertTrue(self.bridge.open_run(str(self.run_logs))['ok'])
        data = self.completed()
        # Reader annotations describe display order and evidence availability;
        # the underlying durable event fields must remain byte-for-byte values.
        self.assertEqual([{k: v for k, v in event.items() if not k.startswith('_')}
                          for event in data['events']],
                         [json.loads(line) for line in (self.run_logs / 'events.jsonl').read_text().splitlines()])
        self.assertFalse(data['controller']['active'])
        output = data['state']['final_verification_result']['tests'][0]['output']
        self.assertEqual(self.bridge.evidence(output)['text'], (self.run_logs / output).read_text())
        for method, name in ((self.bridge.download_audit, 'audit-export.json'), (self.bridge.download_logs, 'logs-export.json')):
            destination = self.root / name
            self.dialogs.save.return_value = str(destination)
            self.assertTrue(method()['ok'])
            payload = json.loads(destination.read_text())
            if name.startswith('audit'):
                self.assertEqual(payload['report'], plan_audit.read_json(self.audit_dir / 'audit-report.json'))
            else:
                self.assertEqual(payload['state']['completed'], self.ids)
                self.assertEqual(payload['files'][output]['text'], (self.run_logs / output).read_text())
            self.assertFalse(method()['ok'], 'Existing exports must not be overwritten')
        self.assertEqual(self.spawn.call_count, 1)
        self.assertEqual(self.calls, ['A', 'B'] * 3 + ['final'])

    def test_b_rejection_correction_and_stop_handoff_resume_without_replay(self):
        self.gui_audit()
        self.assertTrue(self.bridge.start()['ok'])
        self.run_logs = self.controller.logs
        self.reject_once, self.stop_on_a = True, True
        self.assertEqual(self.finish_child(), 1)
        stopped = self.bridge.snapshot()
        self.assertEqual(stopped['state']['status'], 'stopped')
        self.assertEqual(stopped['state']['completed'], ['one'])
        self.assertEqual(self.calls, ['A', 'B', 'A', 'B'])
        self.assertEqual([h['review']['decision'] for h in stopped['state']['history']], ['REJECTED', 'APPROVED'])
        checkpoint = self.git('rev-parse', 'HEAD')
        self.assertTrue(self.bridge.open_run(str(self.run_logs))['ok'])
        self.controller = self.bridge._controller
        self.assertTrue(self.bridge.job_status()['resume_ready'])
        self.assertTrue(self.bridge.resume()['ok'])
        self.assertFalse(self.bridge.resume()['ok'])
        self.assertEqual(self.finish_child(), 0)
        done = self.completed()
        self.assertEqual(done['state']['history'][1]['commit'], checkpoint)
        self.assertEqual(self.calls, ['A', 'B', 'A', 'B', 'A', 'B', 'A', 'B', 'final'])
        self.assertEqual(self.cli_start(resume=True), 0)
        self.assertEqual(len(self.calls), 9)
        self.assertEqual(len(self.audits), 1)

    def test_missing_changed_and_rejected_approval_blocks_both_entry_points(self):
        for change in ('missing', 'REJECT', 'REVISE', 'BLOCK', 'plan', 'head', 'branch', 'report', 'ledger'):
            with self.subTest(change=change):
                self.audit_dir = self.root / ('audit-' + change)
                if change != 'missing':
                    self.decision = change if change in ('REJECT', 'REVISE', 'BLOCK') else 'APPROVE'
                    self.assertEqual(self.cli_audit(), 1 if self.decision != 'APPROVE' else 0)
                if change == 'plan':
                    self.plan.write_text(self.plan.read_text() + '\n')
                elif change == 'head':
                    self.git('commit', '--allow-empty', '-m', 'Unrelated fixture change')
                elif change == 'branch':
                    self.git('checkout', '-b', 'feature/changed')
                elif change == 'report':
                    report = plan_audit.read_json(self.audit_dir / 'audit-report.json')
                    report['summary'] = 'Altered report'
                    runner.save_json(self.audit_dir / 'audit-report.json', report)
                elif change == 'ledger':
                    evidence = plan_audit.read_json(self.audit_dir / 'audit-evidence.json')
                    plan_audit.ledger_path(self.repo, evidence['identity']).unlink()
                self.assertFalse(self.bridge.job_status()['start_ready'])
                self.assertFalse(self.bridge.start()['ok'])
                self.run_logs = self.root / ('blocked-' + change)
                self.assertEqual(self.cli_start(), 1)
                self.assertEqual(self.calls, [])
                # A revised exact-byte identity for each subsequent audit.
                self.plan.write_text(self.plan.read_text() + '\n')
        self.spawn.assert_not_called()

    def test_approval_arrives_during_active_run_is_revalidated_without_second_audit(self):
        self.assertTrue(self.bridge.start_audit('fixture-auditor')['ok'])
        child = self.children[-1]
        # The audit writes its real evidence while the parent still sees a live
        # child. Approval must be retained even while Run Start is unavailable.
        code = self.cli(child.argv[4:], child.options['env'])
        self.assertEqual(code, 0)
        busy = self.bridge.job_status()
        self.assertTrue(busy['active'])
        self.assertEqual(busy['audit']['status'], 'APPROVE')
        self.assertTrue(busy['audit']['verified'])
        self.assertFalse(busy['start_ready'])
        evidence = Path(busy['audit']['directory']) / 'audit-evidence.json'
        before = evidence.read_bytes()
        child.code = code
        self.controller.poll()
        # Another run remains active as the audit's child finishes. Use real
        # launch metadata and a real live PID, not a mocked preflight verdict.
        other = self.controller.runs_dir / 'run-other'
        other.mkdir()
        run_lifecycle.write_launch_metadata(other, repo=self.repo, plan=self.plan,
                                            pid=os.getpid(), status='running')
        busy = self.bridge.job_status()
        self.assertEqual(busy['audit']['status'], 'APPROVE')
        self.assertTrue(busy['audit']['verified'])
        self.assertFalse(busy['start_ready'])
        self.assertFalse(self.bridge.start()['ok'])
        self.assertEqual(self.spawn.call_count, 1)
        run_lifecycle.write_launch_metadata(other, repo=self.repo, plan=self.plan, status='stopped')
        self.assertTrue(self.bridge.job_status()['start_ready'])
        self.assertFalse(self.bridge.job_status()['audit_ready'])
        self.assertEqual(evidence.read_bytes(), before)
        self.assertTrue(self.bridge.start()['ok'])
        self.run_logs = self.controller.logs
        self.assertEqual(self.finish_child(), 0)
        self.completed()
        self.assertEqual(len(self.audits), 1)

    def test_download_permissions_paths_changed_opened_evidence_and_tampered_audit(self):
        self.assertEqual(self.cli_audit(), 0)
        self.assertEqual(self.cli_start(), 0)
        self.assertTrue(self.bridge.open_run(str(self.run_logs))['ok'])
        data = self.completed()
        output = data['state']['final_verification_result']['tests'][0]['output']
        for path in ('../plan.json', str(self.plan), 'review-scratch/file.txt', '.env'):
            self.assertFalse(self.bridge.evidence(path)['ok'])
        self.assertTrue(self.bridge.evidence(output)['ok'])
        original = (self.run_logs / output).read_bytes()
        (self.run_logs / output).write_bytes(original + b'changed\n')
        self.dialogs.save.return_value = str(self.root / 'changed.json')
        self.assertTrue(self.bridge.download_logs()['ok'])
        exported = plan_audit.read_json(self.root / 'changed.json')
        self.assertFalse(exported['files'][output]['ok'])
        self.assertIn('changed since', exported['files'][output]['text'])
        (self.run_logs / output).write_bytes(original)
        for method in (self.bridge.download_audit, self.bridge.download_logs):
            for destination in (self.repo / 'export.json', self.run_logs / 'export.json', Path('relative.json')):
                self.dialogs.save.return_value = str(destination)
                self.assertFalse(method()['ok'])
                self.assertFalse(destination.exists())
            self.dialogs.save.return_value = str(self.root / 'denied.json')
            original_open = Path.open
            def denied(path, *args, **kwargs):
                if path == self.root / 'denied.json':
                    raise PermissionError('Fixture denied export destination')
                return original_open(path, *args, **kwargs)
            with patch.object(Path, 'open', denied):
                result = method()
                self.assertFalse(result['ok'])
                self.assertIn('denied', result['error'])
        report = self.audit_dir / 'audit-report.json'
        report.write_text(report.read_text().replace('Reviewed', 'Tampered'))
        self.dialogs.save.return_value = str(self.root / 'tampered.json')
        self.assertFalse(self.bridge.download_audit()['ok'])
        self.assertFalse((self.root / 'tampered.json').exists())
        self.assertEqual(self.calls, ['A', 'B'] * 3 + ['final'])


if __name__ == '__main__':
    unittest.main()
