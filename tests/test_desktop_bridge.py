import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from auto_coding.desktop_app import Bridge, NativeDialogs, main
from auto_coding.desktop_control import DesktopController
from test_dashboard_configuration import catalog_fixture, configure_fixture


class FakeController:
    def __init__(self):
        self.repo = self.plan = self.logs = None
        self.result = {"ok": True, "error": None, "argv": ["fake-runner"]}
        self.start = Mock(return_value=self.result)
        self.resume = Mock(return_value=self.result)
        self.audit_status = Mock(return_value={"start_approved": True,
            "directory": "verified-fixture", "identity": {"plan_sha256": "fixture"}})
        self.job_status = Mock(return_value={"active": False, "uncertain": False,
                                           "exit_code": None, "error": None})

    def selected_paths(self):
        return {key: str(getattr(self, key)) if getattr(self, key) else None
                for key in ("repo", "plan", "logs")}

    def preflight(self):
        return {"branch": "feature/test", "clean": True, "errors": []}

    def publication_preference(self):
        return False

    def publication_choice(self):
        return {'repository': 'owner/repo', 'branch': 'feature/test', 'starting_head': 'a' * 40,
                'source_ref': 'refs/heads/feature/test', 'base_sha': 'a' * 40, 'final_only': True}

    def select_repo(self, path):
        self.repo = Path(path)
        return {"ok": True, "path": path, "error": None}

    def select_plan(self, path):
        self.plan = Path(path)
        return {"ok": True, "path": path, "error": None}

    def reopen(self, path):
        self.logs = Path(path)
        return {"ok": True, "path": path, "error": None}


class DesktopBridgeTests(unittest.TestCase):
    def test_download_save_cancel_errors_bounds_and_preserves_logs(self):
        self.controller.logs = self.logs
        self.controller.repo = self.root / 'target'
        self.controller.repo.mkdir()
        self.bridge._root = self.logs
        (self.logs / 'state.json').write_text('{"status":"stopped","password":"hidden"}')
        original = b'output\npassword=hidden\nsk-testcredential\n'
        (self.logs / 'test.txt').write_bytes(original)
        (self.logs / 'unapproved.txt').write_text('unapproved body')
        self.bridge.evidence('test.txt')
        self.dialogs.save.return_value = None
        self.assertTrue(self.bridge.download_logs()['cancelled'])
        for destination in (self.logs / 'export.json', self.controller.repo / 'export.json'):
            self.dialogs.save.return_value = str(destination)
            self.assertIn('outside', self.bridge.download_logs()['error'])
            self.assertFalse(destination.exists())
        destination = self.root / 'export.json'
        self.dialogs.save.return_value = str(destination)
        self.assertTrue(self.bridge.download_logs()['ok'])
        payload = json.loads(destination.read_text(encoding='utf-8'))
        self.assertEqual(payload['state'], {'status': 'stopped'})
        self.assertNotIn('unapproved body', destination.read_text())
        self.assertNotIn('hidden', destination.read_text())
        self.assertNotIn('sk-testcredential', destination.read_text())
        self.assertIn('[redacted]', payload['files']['test.txt']['text'])
        self.assertIn('exists', self.bridge.download_logs()['error'])
        self.assertEqual((self.logs / 'test.txt').read_bytes(), original)
        self.controller.start.assert_not_called()
        self.controller.resume.assert_not_called()
        self.dialogs.save.return_value = str(self.root / 'missing' / 'export.json')
        self.assertFalse(self.bridge.download_logs()['ok'])

    def test_download_rejects_directory_change_during_save(self):
        self.controller.logs = self.logs
        self.bridge._root = self.logs
        (self.logs / 'state.json').write_text('{"status":"stopped"}')
        destination = self.root / 'download.json'
        def changed(_):
            self.logs.rename(self.root / 'moved')
            self.logs.mkdir()
            return str(destination)
        self.dialogs.save.side_effect = changed
        self.assertIn('changed', self.bridge.download_logs()['error'])
        self.assertFalse(destination.exists())

    def test_download_unavailable_and_native_save_dialog(self):
        self.assertIn('No run', self.bridge.download_logs()['error'])
        self.assertIn('No verified', self.bridge.download_audit()['error'])
        window = Mock()
        window.create_file_dialog.return_value = ('chosen.json',)
        webview = SimpleNamespace(FileDialog=SimpleNamespace(SAVE='save'))
        self.assertEqual(NativeDialogs(webview, window).save('audit-report.json'), 'chosen.json')
        window.create_file_dialog.assert_called_once_with('save', save_filename='audit-report.json',
                                                          file_types=('JSON report (*.json)',))

    def test_reopened_cli_and_desktop_audit_exports_rejection_without_launch(self):
        from auto_coding import plan_audit
        for nested in (False, True):
            with self.subTest(desktop=nested):
                logs = self.logs / ('desktop' if nested else 'cli')
                audit = logs / 'audit' if nested else logs
                audit.mkdir(parents=True)
                repo = self.root / 'target'
                identity = {'target': {'repo': str(repo)}, 'plan_sha256': 'fixture'}
                report = {'decision': 'REVISE', 'overall_risk': 'medium', 'summary': 'Needs work',
                          'recommended_changes': ['Revise'], 'blocking_issues': [], 'tasks': [
                              {'task_id': 'D07', 'findings': ['Finding'], 'recommended_changes': ['Fix'],
                               'blocking_issues': []}]}
                evidence = {'version': plan_audit.VERSION, 'identity': identity,
                            'configuration': {'reasoning': 'high', 'prompt_version': plan_audit.VERSION,
                                'permissions': 'b07-read-only-target-scratch-v1', 'model': 'fake'},
                            'report_sha256': plan_audit.digest(report)}
                (audit / 'audit-evidence.json').write_text(json.dumps(evidence))
                (audit / 'audit-report.json').write_text(json.dumps(report))
                (audit / 'audit-output.txt').write_text('diagnostic password=hidden')
                ledger = self.root / 'ledger.json'
                ledger.write_text(json.dumps({'status': 'completed', 'directory': str(audit.resolve()),
                                              'evidence_sha256': plan_audit.digest(evidence)}))
                self.bridge._root = logs
                self.controller.logs = logs
                self.dialogs.save.return_value = str(self.root / ('desktop.json' if nested else 'cli.json'))
                with patch.object(plan_audit, 'ledger_path', return_value=ledger):
                    self.assertTrue(self.bridge.download_audit()['ok'])
                payload = json.loads(Path(self.dialogs.save.return_value).read_text())
                self.assertEqual(payload['report'], report)
                self.assertIn('[redacted]', payload['diagnostics']['audit-output.txt']['text'])
                self.controller.start.assert_not_called()
                self.controller.resume.assert_not_called()
                run_logs = self.logs / ('desktop-run' if nested else 'cli-run')
                run_logs.mkdir()
                binding = {'directory': str(audit), 'evidence_sha256': plan_audit.digest(evidence)}
                (run_logs / 'state.json').write_text(json.dumps({'plan_audit': binding,
                    'repo': str(repo), 'plan_sha256': 'fixture'}))
                (run_logs / 'run-manifest.json').write_text(json.dumps({'plan_audit': binding}))
                self.bridge._root = run_logs
                self.controller.logs = run_logs
                self.dialogs.save.return_value = str(self.root / ('desktop-run.json' if nested else 'cli-run.json'))
                with patch.object(plan_audit, 'ledger_path', return_value=ledger):
                    self.assertTrue(self.bridge.download_audit()['ok'])
                (audit / 'audit-report.json').write_text(json.dumps(dict(report, summary='tampered')))
                with patch.object(plan_audit, 'ledger_path', return_value=ledger):
                    self.assertIn('changed', self.bridge.download_audit()['error'])

    def test_stop_bridge_forwards_exact_identity_without_launch_or_confirmation(self):
        controller = FakeController()
        controller.stop_after_task = Mock(return_value={"ok": True, "stop_requested": True})
        bridge = Bridge(controller=controller)
        identity = {"run_id": "selected-run", "generation": 0}
        self.assertTrue(bridge.stop_after_task(identity)["ok"])
        controller.stop_after_task.assert_called_once_with(identity)
        controller.start.assert_not_called()
        controller.resume.assert_not_called()

    def test_reopen_cli_run_preserves_progress_duration_errors_without_launch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            logs = root / "cli-logs"
            logs.mkdir()
            (logs / "run-manifest.json").write_text(json.dumps({"task_ids": ["one"],
                "start_time_utc": "2026-10-25T10:00:00Z"}))
            state = {"repo": str(root / "target"), "status": "stopped", "completed": ["one"],
                     "current_task": None, "final_verification_result": {"status": "failed", "outcome": "test_failure"}}
            (logs / "state.json").write_text(json.dumps(state))
            (logs / "events.jsonl").write_text(json.dumps({"actor": "controller",
                "event": "final_verification_finished", "outcome": "failed", "timestamp_utc": "2026-10-25T11:00:00Z"}))
            controller = DesktopController(root / "runs")
            with patch("auto_coding.desktop_control.Popen") as launch:
                self.assertTrue(controller.reopen(logs)["ok"])
                data = controller.snapshot()
                self.assertEqual(data["task_count"], 1)
                self.assertEqual(data["summary"]["current"], 1)
                self.assertEqual(data["summary"]["duration_seconds"], 3600)
                self.assertEqual(data["summary"]["error"], "test_failure")
                self.assertFalse(data["summary"]["completion_confirmed"])
                self.assertFalse(data["controller"]["active"])
                self.assertEqual(controller.repo, root / "target")
                state["status"] = "running"
                state["final_verification_result"] = {"status": "running"}
                (logs / "state.json").write_text(json.dumps(state))
                self.assertTrue(controller.reopen(logs)["ok"])
                self.assertIsNone(controller.snapshot()["controller"]["active"])
                launch.assert_not_called()
                self.assertFalse((logs / "desktop-run.json").exists())

    def test_audit_cancel_duplicate_confirmation_and_options(self):
        self.controller.start_audit = Mock(return_value={"ok": True})
        self.dialogs.confirm.return_value = False
        self.assertTrue(self.bridge.start_audit('audit-model', 'goal')['cancelled'])
        self.controller.start_audit.assert_not_called()
        self.assertFalse(self.bridge.start_audit('')['ok'])
        self.dialogs.confirm.return_value = True
        self.assertTrue(self.bridge.start_audit('audit-model', 'goal')['ok'])
        self.controller.start_audit.assert_called_once_with(model='audit-model', goal='goal')
        self.assertIn('read-only', self.dialogs.confirm.call_args.args[0])
        self.assertIn('High', self.dialogs.confirm.call_args.args[0])
        self.bridge._launch_lock.acquire()
        try:
            self.assertFalse(self.bridge.start_audit('audit-model')['ok'])
        finally:
            self.bridge._launch_lock.release()
        self.controller.start_audit.assert_called_once()

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'AUTOCODING_FINAL_TEST_BACKEND': 'mxc'}))
        self.enterContext(patch('auto_coding.desktop_control.load_catalog', return_value=catalog_fixture()))
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.logs = self.root / "logs"
        self.logs.mkdir()
        self.plan = self.root / "task.md"
        self.plan.write_text("A local test task", encoding="utf-8")
        self.controller = FakeController()
        self.dialogs = Mock()
        self.dialogs.confirm.return_value = True
        self.bridge = Bridge(controller=self.controller, dialogs=self.dialogs,
                             controller_factory=FakeController)

    @patch("auto_coding.desktop_control.Popen")
    @patch.object(DesktopController, "preflight", return_value={"branch":"feature/smoke", "clean":True, "errors":[]})
    @patch.object(DesktopController, "audit_status", return_value={"status":"APPROVE", "verified":True, "start_approved":True, "directory":"verified-fixture"})
    def test_full_lifecycle_confirmation_live_completion_and_existing_run(self, approval, preflight, popen):
        controller = DesktopController(self.root / "runs")
        bridge = Bridge(controller=controller, dialogs=self.dialogs)
        self.assertFalse(bridge.job_status()["start_ready"])
        # Repository validation is tested separately; all launch/process calls are mocked.
        controller.repo = self.root / "project"
        controller.repo.mkdir()
        self.plan = self.root / 'task.json'
        self.plan.write_text(json.dumps({'tasks':[{'id':'task-1','prompt':'Do test'}]}))
        bridge.select_plan(str(self.plan))
        configure_fixture(controller, 'fixture-model')
        approval.return_value['configuration'] = {'model':'fixture-model', 'goal':''}
        self.assertTrue(bridge.job_status()["start_ready"])
        preflight.return_value["clean"] = False
        self.assertFalse(bridge.job_status()["start_ready"])
        preflight.return_value.update(clean=True, errors=["main/master blocked"])
        self.assertFalse(bridge.job_status()["start_ready"])
        preflight.return_value["errors"] = []
        self.dialogs.confirm.return_value = False
        self.assertTrue(bridge.start()["cancelled"])
        popen.assert_not_called()
        self.dialogs.confirm.return_value = True
        process = Mock(pid=424242)
        process.poll.return_value = None
        popen.return_value = process
        self.assertTrue(bridge.start()["ok"])
        logs = controller.logs
        self.assertEqual(bridge.snapshot()["root"], str(logs))
        self.assertFalse(bridge.start()["ok"])
        popen.assert_called_once()
        webview = Mock()
        with patch.dict(sys.modules, {"webview": webview}), patch("auto_coding.desktop_app.Bridge", return_value=bridge):
            self.assertEqual(main([]), 0)  # Mock GUI event loop returns as if the user closed it.
        process.terminate.assert_not_called()
        process.kill.assert_not_called()
        self.assertTrue(bridge.job_status()["active"])
        (logs / "state.json").write_text('{"status":"running","current_task":"task-1"}')
        self.assertEqual(bridge.snapshot()["state"]["current_task"], "task-1")
        process.poll.return_value = 1
        self.assertNotEqual(bridge.job_status()["outcome"], "completed")
        (logs / "state.json").write_text('{"status":"completed","completed":["task-1"]}')
        self.assertEqual(bridge.job_status()["outcome"], "completed")
        reopened = Bridge(logs)
        status = reopened.job_status()
        self.assertEqual(status["outcome"], "completed")
        self.assertEqual(status["exit_code"], 1)
        self.assertFalse(status["resume_ready"])
        process.terminate.assert_not_called()
        process.kill.assert_not_called()

    def test_selections_never_launch_and_cancel_preserves_paths(self):
        self.dialogs.choose.side_effect = [str(self.root), str(self.plan), None, ()]
        self.assertTrue(self.bridge.select_repo()["ok"])
        self.assertTrue(self.bridge.select_plan()["ok"])
        before = self.bridge.selected_paths()
        self.assertTrue(self.bridge.select_repo()["cancelled"])
        self.assertTrue(self.bridge.select_plan()["cancelled"])
        self.assertEqual(self.bridge.selected_paths(), before)
        self.assertTrue(self.bridge.open_run(str(self.logs))["ok"])
        before = self.bridge.selected_paths()
        self.dialogs.choose.side_effect = [None]
        self.assertTrue(self.bridge.open_run()["cancelled"])
        self.assertEqual(self.bridge.selected_paths(), before)
        self.controller.start.assert_not_called()
        self.controller.resume.assert_not_called()
        self.bridge._controller.start.assert_not_called()
        self.dialogs.confirm.assert_not_called()

    def test_start_resume_forward_exact_result_once(self):
        for name in ("start", "resume"):
            with self.subTest(name=name):
                method = getattr(self.controller, name)
                result = getattr(self.bridge, name)(attempts=4)
                self.assertIs(result, self.controller.result)
                method.assert_called_once_with(attempts=4)
        self.assertEqual(self.dialogs.confirm.call_count, 2)
        self.controller.start.return_value = {"ok": False, "error": "already active"}
        self.assertEqual(self.bridge.start(), {"ok": False, "error": "already active"})

    def test_auto_push_requires_native_confirmation_and_is_explicit_in_launch(self):
        self.dialogs.confirm.return_value = False
        self.assertTrue(self.bridge.start(auto_push=True)["cancelled"])
        self.controller.start.assert_not_called()
        self.assertIn("Publish only after final full Sandbox success", self.dialogs.confirm.call_args.args[0])
        self.assertIn("refs/heads/feature/test", self.dialogs.confirm.call_args.args[0])
        self.assertIn('a' * 40, self.dialogs.confirm.call_args.args[0])
        self.dialogs.confirm.return_value = True
        self.assertTrue(self.bridge.start(auto_push=True)["ok"])
        self.controller.start.assert_called_once_with(attempts=3, auto_push=True)

    def test_confirmation_required_and_invalid_attempts_never_launch(self):
        self.dialogs.confirm.return_value = False
        self.assertTrue(self.bridge.start()["cancelled"])
        self.assertTrue(self.bridge.resume()["cancelled"])
        self.bridge._dialogs = None
        self.assertIn("confirmation", self.bridge.start()["error"])
        for attempts in (True, "3", 0, 11, -1, 2.5, "", None, float('nan')):
            self.assertFalse(self.bridge.resume(attempts)["ok"])
        self.controller.start.assert_not_called()
        self.controller.resume.assert_not_called()

    def test_numeric_attempt_range_and_cancel_never_launches(self):
        for name in ("start", "resume"):
            method = getattr(self.controller, name)
            for attempts in (1, 3, 5, 10):
                with self.subTest(action=name, attempts=attempts):
                    self.dialogs.confirm.return_value = False
                    self.assertTrue(getattr(self.bridge, name)(attempts)["cancelled"])
                    method.assert_not_called()
                    self.dialogs.confirm.return_value = True
                    self.assertTrue(getattr(self.bridge, name)(attempts)["ok"])
                    method.assert_called_once_with(attempts=attempts)
                    method.reset_mock()

    def test_controller_dialog_and_poll_errors_are_json_safe(self):
        self.dialogs.choose.side_effect = RuntimeError("picker unavailable")
        self.assertIn("picker unavailable", self.bridge.select_repo()["error"])
        self.controller.start.side_effect = RuntimeError("launch failed")
        self.assertIn("launch failed", self.bridge.start()["error"])
        self.controller.job_status.side_effect = OSError("status unavailable")
        data = self.bridge.snapshot()
        self.assertIsNone(data["controller"]["active"])
        self.assertFalse(data["controller"]["resume_ready"])
        json.dumps(data)

    def test_active_or_uncertain_job_cannot_be_replaced(self):
        for active, uncertain in ((True, False), (None, True)):
            self.controller.job_status.return_value.update(active=active, uncertain=uncertain)
            self.assertFalse(self.bridge.open_run(str(self.logs))["ok"])
            self.assertFalse(self.bridge.select_repo(str(self.root))["ok"])
            self.assertFalse(self.bridge.select_plan(str(self.plan))["ok"])
            self.assertIs(self.bridge._controller, self.controller)

    def test_public_bridge_surface_contains_only_scoped_methods(self):
        self.assertEqual({name for name in dir(self.bridge) if not name.startswith("_")},
                         {"select_repo", "select_plan", "open_run", "selected_paths",
                          "start_correcting_audit", "accept_corrected_plan", "job_status", "download_audit", "download_logs", "start", "start_audit", "resume", "stop_after_task", "snapshot", "evidence",
                          "connect_github", "github_repositories", "github_branches",
                          "create_github_branch", "checkout_github_branch", "fetch_github", "push_approved_commits", "select_github_ref", "use_local_github", "save_publication_preference",
                          "refresh_models", "apply_configuration", "discover_models", "save_model_preferences", "choose_batch_parent",
                          "choose_batch", "create_batch", "save_batch", "batch_draft_status"})

    @patch("auto_coding.desktop_control.Popen")
    def test_real_controller_invalid_selections_and_launch_failure(self, popen):
        bridge = Bridge(dialogs=self.dialogs)
        self.assertFalse(bridge.select_repo(str(self.root / "missing"))["ok"])
        self.assertFalse(bridge.select_repo(str(self.root))["ok"])
        self.assertFalse(bridge.select_plan(str(self.root / "missing.md"))["ok"])
        invalid = self.root / "invalid.json"
        invalid.write_text("{broken")
        self.assertFalse(bridge.select_plan(str(invalid))["ok"])
        self.assertFalse(bridge.start()["ok"])
        popen.assert_not_called()
        json.dumps(bridge.snapshot())

    def test_legacy_logs_snapshot_evidence_and_missing_files(self):
        (self.logs / "state.json").write_text('{"status":"stopped"}')
        (self.logs / "events.jsonl").write_text('{"event":"stopped"}\n')
        (self.logs / "evidence.txt").write_text("evidence")
        bridge = Bridge(self.logs)
        data = bridge.snapshot()
        self.assertEqual(data["state"]["status"], "stopped")
        self.assertEqual(len(data["events"]), 1)
        self.assertFalse(data["controller"]["resume_ready"])
        self.assertEqual(bridge.evidence("evidence.txt")["text"], "evidence")
        for name in ("../task.md", str(self.plan), None, {}):
            self.assertFalse(bridge.evidence(name)["ok"])
        (self.logs / "evidence.txt").unlink()
        self.assertFalse(bridge.evidence("evidence.txt")["ok"])
        self.logs.rename(self.root / "moved")
        self.assertFalse(bridge.snapshot()["exists"])
        self.assertEqual(bridge.selected_paths()["logs"], str(self.logs))
        self.assertFalse(bridge.open_run(str(self.root / "absent"))["ok"])
        self.assertEqual(bridge.selected_paths()["logs"], str(self.logs))

    def test_legacy_open_clears_previous_run_paths(self):
        self.bridge.select_repo(str(self.root))
        self.bridge.select_plan(str(self.plan))
        self.bridge.open_run(str(self.logs))
        self.assertIsNone(self.bridge.selected_paths()["repo"])
        self.assertIsNone(self.bridge.selected_paths()["plan"])
        self.assertFalse(self.bridge.job_status()["resume_ready"])

    @patch("auto_coding.desktop_control.Popen")
    @patch.object(DesktopController, "preflight", return_value={"branch": "feature/test", "clean": True, "errors": []})
    def test_reopen_desktop_metadata_recovers_original_paths_without_launch(self, preflight, popen):
        (self.logs / "desktop-run.json").write_text(json.dumps({
            "repo": str(self.root), "plan": str(self.plan), "status": "stopped"}))
        state = {"status": "stopped", "repo": str(self.root),
                 "plan_sha256": hashlib.sha256(self.plan.read_bytes()).hexdigest()}
        (self.logs / "state.json").write_text(json.dumps(state))
        bridge = Bridge(self.logs)
        self.assertEqual(bridge.selected_paths(), {
            "repo": str(self.root), "plan": str(self.plan), "logs": str(self.logs)})
        self.assertTrue(bridge.job_status()["resume_ready"])
        state["status"] = "running"
        (self.logs / "state.json").write_text(json.dumps(state))
        self.assertFalse(bridge.job_status()["resume_ready"])
        (self.logs / "desktop-run.json").write_text('{"status":"running"}')
        self.assertFalse(bridge.open_run(str(self.logs))["ok"])
        self.assertIsNone(bridge.job_status()["active"])
        self.assertFalse(bridge.job_status()["resume_ready"])
        popen.assert_not_called()

    def test_confirmation_names_branch_paths_and_local_only_policy(self):
        self.bridge.select_repo(str(self.root))
        self.bridge.select_plan(str(self.plan))
        self.bridge.start(5)
        text = self.dialogs.confirm.call_args.args[0]
        for value in (str(self.root), str(self.plan), "feature/test", "Attempts: 5",
                      "No automatic push", "authentication is required", "leaves the runner alive"):
            self.assertIn(value, text)

    def test_changed_branch_after_confirmation_requires_new_confirmation(self):
        self.controller.preflight = Mock(side_effect=[{"branch":"feature/one"}, {"branch":"feature/two"}])
        self.assertIn("branch changed", self.bridge.start()["error"])
        self.controller.start.assert_not_called()

    def test_concurrent_launch_is_rejected_while_confirmation_is_open(self):
        import threading
        entered, release = threading.Event(), threading.Event()

        def confirm(message):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test confirmation timed out")
            return False

        self.dialogs.confirm.side_effect = confirm
        worker = threading.Thread(target=self.bridge.start)
        worker.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertIn("already in progress", self.bridge.start()["error"])
            self.assertIn("already in progress", self.bridge.resume()["error"])
        finally:
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.controller.start.assert_not_called()
        self.assertEqual(self.dialogs.confirm.call_count, 1)

    def test_resume_readiness_requires_matching_stopped_state_and_live_paths(self):
        self.bridge.open_run(str(self.logs))
        self.bridge.select_repo(str(self.root))
        self.bridge.select_plan(str(self.plan))
        state = {"status": "stopped", "repo": str(self.root),
                 "plan_sha256": hashlib.sha256(self.plan.read_bytes()).hexdigest()}
        (self.logs / "state.json").write_text(json.dumps(state))
        self.assertTrue(self.bridge.job_status()["resume_ready"])
        self.plan.write_text("changed task")
        self.assertFalse(self.bridge.job_status()["resume_ready"])
        self.plan.unlink()
        status = self.bridge.job_status()
        self.assertFalse(status["resume_ready"])
        self.assertIn("plan", status["validation_errors"])

    def test_empty_and_invalid_startup_logs(self):
        bridge = Bridge()
        self.assertIn("Ready", bridge.snapshot()["state_error"])
        self.assertFalse(bridge.evidence("file")["ok"])
        bridge = Bridge(self.root / "missing")
        self.assertFalse(bridge.snapshot()["exists"])
        self.assertIn("selection failed", bridge.job_status()["selection_error"])

    @patch("auto_coding.desktop_control.Popen")
    def test_corrupt_desktop_metadata_is_inspectable_but_cannot_launch(self, popen):
        (self.logs / "desktop-run.json").write_text("{torn")
        (self.logs / "state.json").write_text('{"status":"stopped"}')
        bridge = Bridge(self.logs, dialogs=self.dialogs)
        status = bridge.job_status()
        self.assertIsNone(status["active"])
        self.assertTrue(status["uncertain"])
        self.assertIn("corrupt", status["error"])
        self.assertFalse(status["resume_ready"])
        self.assertEqual(bridge.evidence("desktop-run.json")["text"], "{torn")
        self.assertEqual(bridge.snapshot()["state"]["status"], "stopped")
        self.assertFalse(bridge.start()["ok"])
        self.assertFalse(bridge.resume()["ok"])
        popen.assert_not_called()

    def test_native_enum_and_legacy_constants(self):
        for module in (SimpleNamespace(FileDialog=SimpleNamespace(OPEN=10, FOLDER=20)),
                       SimpleNamespace(OPEN_DIALOG=10, FOLDER_DIALOG=20)):
            window = Mock()
            window.create_file_dialog.return_value = (str(self.plan),)
            dialogs = NativeDialogs(module, window)
            self.assertEqual(dialogs.choose("plan"), str(self.plan))
            self.assertEqual(window.create_file_dialog.call_args.args, (10,))
            self.assertIn("*.json", window.create_file_dialog.call_args.kwargs["file_types"][0])
            dialogs.choose("repo")
            self.assertEqual(window.create_file_dialog.call_args.args, (20,))
            window.create_file_dialog.return_value = None
            self.assertIsNone(dialogs.choose("run"))
            dialogs.confirm("START?")
            window.create_confirmation_dialog.assert_called_once()

    def test_explicit_repo_startup_validates_without_inference_or_branch_changes(self):
        webview = Mock()
        api = Mock()
        api._controller.repo = None
        api.select_repo.return_value = {'ok': True}
        api._controller.preflight.return_value = {'errors': [], 'clean': True}
        with patch.dict(sys.modules, {'webview': webview}), patch(
                'auto_coding.desktop_app.Bridge', return_value=api):
            self.assertEqual(main([]), 0)
            api.select_repo.assert_not_called()
            self.assertEqual(main(['--repo', str(self.root)]), 0)
            api.select_repo.assert_called_once_with(str(self.root))
            api._controller.github.assert_not_called()
            api._controller.preflight.return_value = {'errors': ['Feature branch required'], 'clean': False}
            webview.create_window.reset_mock()
            self.assertEqual(main(['--repo', str(self.root)]), 2)
            webview.create_window.assert_not_called()

    def test_help_is_gui_free_and_main_wires_window_and_startup_error(self):
        with patch.dict(sys.modules, {"webview": None}):
            with self.assertRaises(SystemExit) as exc:
                main(["--help"])
            self.assertEqual(exc.exception.code, 0)
            self.assertEqual(main([]), 2)
        webview = Mock()
        with patch.dict(sys.modules, {"webview": webview}):
            self.assertEqual(main(["--logs", str(self.logs)]), 0)
            api = webview.create_window.call_args.kwargs["js_api"]
            self.assertIsInstance(api._dialogs, NativeDialogs)
            self.assertEqual(api.selected_paths()["logs"], str(self.logs))
            webview.start.assert_called_once()
            webview.create_window.side_effect = RuntimeError("window failure")
            self.assertEqual(main([]), 2)

    @patch("auto_coding.desktop_control.Popen")
    def test_real_controller_duplicate_start_and_resume_without_process_launch(self, popen):
        # Use the real controller gates with a fake process; never spawn a runner.
        controller = DesktopController(self.root / "runs")
        repo = self.root / "repo"
        repo.mkdir()
        self.plan = self.root / 'task.json'
        self.plan.write_text(json.dumps({'tasks':[{'id':'task-1','prompt':'Do test'}]}))
        controller.repo, controller.plan = repo, self.plan
        subprocess.run(['git', 'init', '-b', 'feature/test'], cwd=repo, check=True, capture_output=True)
        configure_fixture(controller, 'fixture-model')
        bridge = Bridge(controller=controller, dialogs=self.dialogs)
        process = Mock(pid=424242)
        process.poll.return_value = None
        popen.return_value = process
        with patch.object(controller, "_validate"), patch.object(controller, "audit_status",
                return_value={"start_approved":True, "directory":"verified-fixture",
                              "configuration":{"model":"fixture-model", "goal":""}}):
            self.assertTrue(bridge.start()["ok"])
            self.assertIn("already active", bridge.start()["error"])
        self.assertEqual(popen.call_count, 1)
        self.assertEqual(bridge.snapshot()["root"], str(controller.logs))
        self.assertTrue(bridge.job_status()["active"])
        from auto_coding.github_workspace import managed_job
        @managed_job
        def fake_child_finished(plan, repo, logs):
            pass  # Exercise the real claim/release; no agent or child is launched.
        with patch.dict(os.environ, popen.call_args.kwargs["env"]):
            fake_child_finished(self.plan, repo, controller.logs)
        process.poll.return_value = 1
        bridge.job_status()
        state = {"status": "stopped", "repo": str(repo),
                 "plan_sha256": hashlib.sha256(self.plan.read_bytes()).hexdigest()}
        state['model_profile'] = dict(model_a='fixture-a', model_b='fixture-b', reasoning_a='medium', reasoning_b='high')
        (controller.logs / 'run-manifest.json').write_text(json.dumps({'model_profile':state['model_profile']}))
        (controller.logs / "state.json").write_text(json.dumps(state))
        process.poll.return_value = None
        def git(argv, **kwargs):
            if argv[1] == "config":
                return SimpleNamespace(returncode=1, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout="feature/test", stderr="")
        with patch("auto_coding.desktop_control.bounded_run", side_effect=git):
            result = bridge.resume()
            self.assertTrue(result["ok"], result)
        self.assertEqual(popen.call_count, 2)
        self.assertIn("--resume", popen.call_args.args[0])



class DurableAuditBridgeTests(unittest.TestCase):
    """Real verification/ledger helpers; no model, network, or child launch."""

    def setUp(self):
        self.enterContext(patch('auto_coding.desktop_control.load_catalog', return_value=catalog_fixture()))
        from auto_coding import plan_audit, simple_run
        self.enterContext(patch.dict(os.environ, {'AUTOCODING_FINAL_TEST_BACKEND': 'mxc'}))
        self.audit, self.engine = plan_audit, simple_run
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "target"
        self.repo.mkdir()
        self.plan = self.root / "plan.json"
        # Match the existing final verification schema.
        from test_plan_audit import POLICY
        self.policy = POLICY
        self.plan.write_text(json.dumps({"tasks":[{"id":"one", "prompt":"Implement one",
            "test_commands":[["python", "-B", "-m", "unittest"]]}], "final_verification":self.policy}))
        self.target = {"repo":str(self.repo), "file_id":[1, 2], "git_dir":str(self.repo / ".git"),
                       "head":"initial", "branch":"feature/test"}
        self.snapshot = patch.object(plan_audit, "snapshot", side_effect=lambda *args:dict(self.target)).start()
        self.addCleanup(patch.stopall)
        patch.object(simple_run, "safe_repo", return_value=self.repo).start()
        self.controller = DesktopController(self.root / "runs")
        self.controller.repo, self.controller.plan = self.repo, self.plan
        self.check = {"branch":"feature/test", "clean":True, "errors":[], "start_error":None}
        patch.object(self.controller, "preflight", side_effect=lambda:dict(self.check)).start()
        self.dialogs = Mock()
        self.dialogs.confirm.return_value = True
        configure_fixture(self.controller, 'fixture-model')
        self.bridge = Bridge(controller=self.controller, dialogs=self.dialogs)
        self.directory = self.root / "audit"
        self.directory.mkdir()
        self.controller.logs = self.directory
        self.report = {"decision":"APPROVE", "summary":"Feasible <script>data</script>", "overall_risk":"low",
            "tasks":[{"task_id":"one", "findings":["Specific"], "recommended_changes":[], "blocking_issues":[]}],
            "recommended_changes":[], "blocking_issues":[]}

    def save_evidence(self, decision="APPROVE"):
        self.report["decision"] = decision
        if decision == "REVISE":
            self.report["recommended_changes"] = ["Specify acceptance criteria"]
        if decision == "BLOCK":
            self.report["blocking_issues"] = ["Missing dependency"]
        _, _, identity, config = self.audit.audit_inputs(self.engine, self.plan, self.repo,
            model="fixture-model", controller_tests=False)
        evidence = {"version":1, "identity":identity, "configuration":config,
                    "report_sha256":self.audit.digest(self.report)}
        self.engine.save_json(self.directory / "audit-report.json", self.report)
        self.engine.save_json(self.directory / "audit-evidence.json", evidence)
        self.ledger = self.audit.ledger_path(self.repo, identity)
        self.record = {"status":"completed", "directory":str(self.directory),
                       "evidence_sha256":self.audit.digest(evidence)}
        self.engine.save_json(self.ledger, self.record)
        return evidence

    def test_audit_snapshot_rejects_applied_changes_but_preferences_leave_approval_unchanged(self):
        from auto_coding.model_catalog import model_preferences
        evidence = self.save_evidence()
        original = dict(self.controller.configuration)
        launch_logs = self.controller._audit_launch_path(evidence['identity'])
        launch_logs.mkdir(parents=True)
        intent = launch_logs / 'desktop-audit.json'
        self.engine.save_json(intent, {'model_profile': original})
        protected = [intent, self.ledger, self.directory / 'audit-evidence.json']
        before = {path: path.read_bytes() for path in protected}
        self.assertTrue(self.controller.audit_status()['start_approved'])
        preferences = dict(model_preferences(original), effort_a='low')
        self.assertTrue(self.bridge.save_model_preferences(preferences)['ok'])
        self.assertTrue(self.controller.audit_status()['start_approved'])
        self.controller.configuration = dict(original, effort_a='low')
        status = self.controller.audit_status()
        self.assertFalse(status['start_approved'])
        self.assertIn('changed since audit', status['error'])
        with patch.object(self.controller, 'start') as launch:
            self.assertFalse(self.bridge.start()['ok'])
            launch.assert_not_called()
        self.assertEqual({path: path.read_bytes() for path in protected}, before)
        self.controller.configuration = original
        self.assertTrue(self.controller.audit_status()['start_approved'])

    def test_approval_arrives_while_other_run_busy_then_recovers_without_second_audit(self):
        self.check["errors"] = ["An earlier desktop run may still be active."]
        self.assertFalse(self.bridge.job_status()["start_ready"])
        self.save_evidence()
        status = self.bridge.job_status()
        self.assertEqual(status["audit"]["status"], "APPROVE")
        self.assertTrue(status["audit"]["verified"])
        self.assertFalse(status["start_ready"])
        self.assertIn("earlier desktop run", status["start_reason"])
        before = self.ledger.read_bytes()
        self.check["errors"] = []
        status = self.bridge.job_status()
        self.assertTrue(status["start_ready"])
        self.assertFalse(status["audit_ready"])
        self.assertEqual(before, self.ledger.read_bytes())
        with patch("auto_coding.desktop_control.Popen") as spawn:
            spawn.return_value.poll.return_value = None
            spawn.return_value.pid = 12345
            self.assertTrue(self.bridge.start()["ok"])
            argv = spawn.call_args.args[0]
            self.assertEqual(argv[argv.index("--approved-audit") + 1], str(self.directory))
            self.assertNotIn("--controller-tests", argv)

    def test_changed_identity_invalidates_even_after_busy_run_finishes(self):
        self.save_evidence()
        for field in ("head", "branch", "repo"):
            with self.subTest(field=field):
                original = self.target[field]
                self.target[field] = "changed"
                self.assertFalse(self.bridge.job_status()["start_ready"])
                self.assertFalse(self.controller.audit_status()["verified"])
                self.target[field] = original
        with patch.object(self.engine, "requested_verification", return_value={"changed":True}):
            self.assertFalse(self.bridge.job_status()["start_ready"])
        self.plan.write_text(self.plan.read_text() + "\n")
        status = self.bridge.job_status()
        self.assertFalse(status["start_ready"])
        self.assertFalse(status['audit_ready'], 'Changed bytes require configuration revalidation')
        configure_fixture(self.controller, 'fixture-model')
        self.assertTrue(self.bridge.job_status()['audit_ready'], 'Revalidated corrected bytes get a new one-shot identity')

    def test_missing_forged_incomplete_and_tampered_evidence_cannot_start(self):
        with patch("auto_coding.desktop_control.Popen") as spawn:
            self.assertFalse(self.bridge.start()["ok"])
            self.save_evidence()
            self.ledger.unlink()
            self.assertFalse(self.bridge.job_status()["start_ready"])
            self.record["status"] = "invoking"
            self.engine.save_json(self.ledger, self.record)
            self.assertFalse(self.bridge.job_status()["start_ready"])
            self.assertFalse(self.bridge.job_status()["audit_ready"])
            self.record["status"] = "completed"
            self.engine.save_json(self.ledger, self.record)
            self.report["summary"] = "forged"
            self.engine.save_json(self.directory / "audit-report.json", self.report)
            self.assertFalse(self.bridge.start()["ok"])
            spawn.assert_not_called()

    def test_revise_block_and_success_exit_without_evidence_are_not_approval(self):
        for decision in ("REVISE", "BLOCK"):
            with self.subTest(decision=decision):
                self.save_evidence(decision)
                self.controller.exit_code = 1
                status = self.bridge.job_status()
                self.assertEqual(status["audit"]["status"], decision)
                self.assertEqual(status["audit"]["report"]["summary"], self.report["summary"])
                self.assertFalse(status["start_ready"])
                self.assertFalse(status["audit_ready"])
                self.assertIn("exact revised bytes", status["start_reason"])
        (self.directory / "audit-evidence.json").unlink()
        self.controller.exit_code = 0
        self.assertFalse(self.bridge.job_status()["start_ready"])

    def test_reopen_and_different_run_selection_do_not_reuse_ui_permission(self):
        self.save_evidence()
        fresh = DesktopController(self.root / "runs")
        self.assertTrue(fresh.reopen(self.directory)["ok"])
        fresh.plan = self.plan
        self.assertTrue(fresh.audit_status()["start_approved"])
        unrelated = self.root / "other-run"
        unrelated.mkdir()
        self.bridge._controller_factory = lambda: DesktopController(self.root / "runs")
        self.assertTrue(self.bridge.open_run(str(unrelated))["ok"])
        self.assertFalse(self.bridge.job_status()["start_ready"])

    def test_running_unknown_and_failed_intent_remains_one_shot(self):
        self.controller.logs = None
        with patch("auto_coding.desktop_control.check_audit_model"), patch(
                "auto_coding.desktop_control.Popen") as spawn:
            process = spawn.return_value
            process.pid = 12345
            process.poll.return_value = None
            self.assertTrue(self.bridge.job_status()["audit_ready"])
            self.assertTrue(self.bridge.start_audit("fixture-model")["ok"])
            status = self.bridge.job_status()
            self.assertEqual(status["audit"]["status"], "Running")
            self.assertFalse(status["audit_ready"])
            self.assertFalse(self.bridge.start_audit("another-model")["ok"])
            process.poll.return_value = 1
            status = self.bridge.job_status()
            self.assertEqual(status["audit"]["status"], "Infrastructure error")
            self.assertFalse(status["audit_ready"])
            self.assertFalse(self.bridge.start_audit("another-model")["ok"])
            spawn.assert_called_once()
        intent = self.controller.logs / "desktop-run.json"
        intent.write_text(json.dumps({"repo":str(self.repo), "plan":str(self.plan), "status":"launching"}))
        reopened = DesktopController(self.controller.runs_dir)
        reopened.reopen(self.controller.logs)
        status = Bridge(controller=reopened).job_status()
        self.assertEqual(status["audit"]["status"], "Unknown")
        self.assertFalse(status["audit_ready"])
        self.assertFalse(status["start_ready"])

    def test_changes_during_native_confirmation_are_revalidated(self):
        self.save_evidence()
        self.assertTrue(self.bridge.job_status()["start_ready"])
        self.dialogs.confirm.side_effect = lambda _: self.target.update(head="changed") or True
        with patch("auto_coding.desktop_control.Popen") as spawn:
            self.assertFalse(self.bridge.start()["ok"])
            spawn.assert_not_called()

    def test_confirmation_names_approval_and_cancellation_creates_no_run(self):
        evidence = self.save_evidence()
        self.dialogs.confirm.return_value = False
        self.controller.configuration['attempts'] = 4
        with patch("auto_coding.desktop_control.Popen") as spawn:
            self.assertTrue(self.bridge.start(4)["cancelled"])
            spawn.assert_not_called()
        text = self.dialogs.confirm.call_args.args[0]
        for value in (str(self.repo), str(self.plan), str(self.directory),
                      self.target["branch"], evidence["identity"]["plan_sha256"], "Attempts: 4"):
            self.assertIn(value, text)
        self.assertFalse(self.controller.runs_dir.exists())

    def test_different_valid_approval_during_confirmation_needs_new_consent(self):
        self.save_evidence()
        def replace_approval(_):
            self.plan.write_text(self.plan.read_text() + "\n")
            self.save_evidence()
            self.assertTrue(self.controller.audit_status()["start_approved"])
            return True
        self.dialogs.confirm.side_effect = replace_approval
        with patch("auto_coding.desktop_control.Popen") as spawn:
            result = self.bridge.start()
            self.assertFalse(result["ok"])
            self.assertIn("changed during confirmation", result["error"])
            spawn.assert_not_called()

    def test_old_stopped_run_cannot_borrow_approval_for_new_start(self):
        self.save_evidence()
        old = self.root / "run-old"
        old.mkdir()
        self.engine.save_json(old / "state.json", {"status": "stopped",
            "repo": str(self.repo), "plan_sha256": self.engine.load_tasks(self.plan)[1],
            "completed": [], "history": []})
        self.controller.logs = old
        with patch("auto_coding.desktop_control.Popen") as spawn:
            self.assertFalse(self.controller.start()["ok"])
            spawn.assert_not_called()
        self.assertFalse(self.controller.audit_status()["start_approved"])


if __name__ == "__main__":
    unittest.main()
