import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from auto_coding import stop_control
from auto_coding.desktop_control import DesktopController


class FakeProcess:
    def __init__(self, argv, **kwargs):
        self.argv, self.kwargs, self.code, self.pid = argv, kwargs, None, 424242
        from auto_coding.repository_ownership import execution_lock
        self.gate = execution_lock(Path(argv[argv.index("--repo") + 1]), ".job.lock")
        reservation = self.gate / "reservation"
        # Model the runner's one-time handoff and its confirmed-clean exit.
        assert reservation.read_text() == kwargs["env"]["AUTOCODING_JOB_RESERVATION"]
        reservation.unlink()

    def poll(self):
        if self.code is not None and self.gate.exists():
            self.gate.rmdir()  # This fake child never creates subprocesses.
        return self.code


class DesktopControlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-b", "feature/test"], cwd=self.repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=self.repo, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=self.repo, check=True)
        (self.repo / "tracked.txt").write_text("clean")
        subprocess.run(["git", "add", "tracked.txt"], cwd=self.repo, check=True)
        subprocess.run(["git", "commit", "-m", "initial"], cwd=self.repo, check=True, capture_output=True)
        self.plan = self.root / "plan.txt"
        self.plan.write_text("Do a harmless test task")
        self.runs = self.root / "app-runs"
        self.controller = DesktopController(self.runs)
        self.assertTrue(self.controller.select_repo(self.repo)["ok"])
        self.assertTrue(self.controller.select_plan(self.plan)["ok"])
        # These process/recovery tests isolate launch mechanics from the audit
        # verifier, covered with durable evidence in test_desktop_bridge.
        approval = patch.object(self.controller, "audit_status", return_value={
            "start_approved":True, "directory":str(self.root / "verified-audit")})
        approval.start()
        self.addCleanup(approval.stop)

    def tearDown(self): self.temp.cleanup()

    def test_stop_idle_wrong_run_duplicates_and_reopen(self):
        from auto_coding import stop_control
        self.assertFalse(self.controller.stop_after_task(None)["ok"])
        logs = self.runs / "run-cli"
        logs.mkdir(parents=True)
        # Stop accepts the same bounded state size as the dashboard reader.
        state = {"run_id": "cli-run", "repo": str(self.repo), "plan_sha256": "sha", "status": "running",
                 "diagnostics": "x" * (1024 * 1024)}
        (logs / "state.json").write_text(json.dumps(state))
        (logs / "run-manifest.json").write_text(json.dumps({"run_id": "cli-run",
            "target_repo": str(self.repo), "plan_sha256": "sha"}))
        self.controller.reopen(logs)
        binding = self.controller.job_status()["stop_identity"]
        with patch("auto_coding.desktop_control.Popen") as launch:
            self.assertFalse(self.controller.stop_after_task(dict(binding, run_id="../other"))["ok"])
            self.assertTrue(self.controller.stop_after_task(binding)["ok"])
            request = logs / "stop-request-00000000.json"
            original = request.read_bytes()
            self.assertTrue(self.controller.stop_after_task(binding)["ok"])
            self.assertEqual(request.read_bytes(), original)
            reopened = DesktopController(self.runs)
            reopened.reopen(logs)
            self.assertTrue(reopened.job_status()["stop_requested"])
            launch.assert_not_called()
        self.assertEqual(stop_control.pending(logs), binding)
        state["status"] = "completed"
        (logs / "state.json").write_text(json.dumps(state))
        self.assertFalse(self.controller.stop_after_task(binding)["ok"])

    def test_stop_rejects_checkout_storage_and_other_run_evidence(self):
        from auto_coding import stop_control
        logs = self.repo / "logs"
        logs.mkdir()
        state = {"run_id": "one", "repo": str(self.repo), "plan_sha256": "sha"}
        manifest = {"run_id": "one", "target_repo": str(self.repo), "plan_sha256": "sha"}
        (logs / "state.json").write_text(json.dumps(state))
        (logs / "run-manifest.json").write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "outside"):
            stop_control.identity(logs)
        external = self.root / "external"
        external.mkdir()
        (external / "state.json").write_text(json.dumps(state))
        (external / "run-manifest.json").write_text(json.dumps(manifest))
        binding = stop_control.identity(external)
        (external / "stop-request-00000000.json").write_text(json.dumps(dict(binding, logs="../other")))
        with self.assertRaisesRegex(ValueError, "another run"):
            stop_control.request(external, binding)


    @patch("auto_coding.desktop_control.Popen", side_effect=FakeProcess)
    def test_explicit_auto_push_arguments_and_locked_resume_settings(self, popen):
        self.controller.repository = "owner/repo"
        # This argv/ownership fixture models the exact native consent. Separate
        # publication tests exercise discovery and confirmation identity checks.
        choice = {'repository': 'owner/repo', 'branch': 'feature/test'}
        with patch.object(self.controller, 'publication_choice', return_value=choice):
            self.assertFalse(self.controller.start(auto_push=True)['ok'])
            popen.assert_not_called()
            self.controller._publication_consent = dict(choice)
            self.assertTrue(self.controller.start(auto_push=True)["ok"])
        argv = popen.call_args.args[0]
        self.assertEqual(argv[argv.index('--auto-push-repository') + 1], 'owner/repo')
        self.assertEqual(argv[argv.index('--auto-push-branch') + 1], 'feature/test')
        self.assertFalse(self.controller.start(auto_push=False)["ok"])
        from auto_coding.simple_run import load_tasks
        config = {'repository':'owner/repo', 'branch':'feature/test'}
        (self.controller.logs / 'state.json').write_text(json.dumps({
            'status':'stopped', 'repo':str(self.repo), 'plan_sha256':load_tasks(self.plan)[1],
            'auto_push':config, 'completed':[], 'history':[]}))
        self.controller.process.code = 1
        self.controller.job_status()
        self.assertTrue(self.controller.resume()["ok"])
        resumed = popen.call_args.args[0]
        self.assertIn('--resume', resumed)
        self.assertEqual(resumed[resumed.index('--auto-push-branch') + 1], 'feature/test')

    @patch("auto_coding.desktop_control.Popen")
    def test_failed_child_then_durable_recovery_survives_poll_and_reopen(self, popen):
        popen.side_effect = lambda argv, **kw: FakeProcess(argv, **kw)
        self.assertTrue(self.controller.start()["ok"])
        logs = self.controller.logs
        raw = logs / "runner-output.txt"
        raw.write_text("original index.lock interruption; exit 1")
        state_path = logs / "state.json"
        state_path.write_text(json.dumps({"status":"checkpointing", "completed":[]}))
        self.controller.error = "Earlier launch metadata warning"
        self.controller.process.code = 1
        status = self.controller.job_status()
        self.assertEqual(status["outcome"], "checkpointing")
        self.assertEqual(status["exit_code"], 1)
        self.assertIn("exit code 1", status["error"])
        self.assertFalse(self.controller.resume()["ok"])
        state = {"status":"completed", "completed":["task-1"], "checkpoint":"d836d75"}
        state_path.write_text(json.dumps(state))
        status = self.controller.job_status()
        self.assertEqual(status["outcome"], "completed")
        self.assertEqual(status["exit_code"], 1)
        self.assertEqual(status["process_history"][0]["exit_code"], 1)
        self.assertEqual(status["process_history"][0]["launch_warning"], "Earlier launch metadata warning")
        reopened = DesktopController(self.runs)
        self.assertTrue(reopened.reopen(logs)["ok"])
        self.assertEqual(reopened.job_status()["outcome"], "completed")
        self.assertEqual(reopened.job_status()["exit_code"], 1)
        self.assertEqual(reopened.job_status()["process_history"], status["process_history"])
        self.assertEqual(json.loads(state_path.read_text()), state)
        self.assertEqual(raw.read_text(), "original index.lock interruption; exit 1")
        self.assertEqual(popen.call_count, 1)

    @patch("auto_coding.desktop_control.Popen")
    def test_completed_state_cannot_override_live_or_unknown_process(self, popen):
        popen.side_effect = lambda argv, **kw: FakeProcess(argv, **kw)
        self.assertTrue(self.controller.start()["ok"])
        logs = self.controller.logs
        (logs / "state.json").write_text('{"status":"completed"}')
        self.assertEqual(self.controller.job_status()["outcome"], "active")
        self.controller.process = None
        (logs / "desktop-run.json").write_text('{"status":"launching"}')
        self.assertEqual(self.controller.job_status()["outcome"], "unknown")
        self.assertFalse(self.controller.start()["ok"])
        self.assertEqual(popen.call_count, 1)

    @patch("auto_coding.desktop_control.Popen")
    def test_exact_argv_cwd_env_and_unique_external_logs(self, popen):
        popen.side_effect = lambda argv, **kw: FakeProcess(argv, **kw)
        result = self.controller.start()
        self.assertTrue(result["ok"], result)
        args, kwargs = popen.call_args
        src = str(Path(__file__).resolve().parents[1] / "src")
        self.assertEqual(args[0], [__import__("sys").executable, "-B", "-m", "auto_coding.simple_run",
                                   "--repo", str(self.repo), "--logs", str(self.controller.logs),
                                   "--attempts", "3", "--approved-audit", str(self.root / "verified-audit"), str(self.plan)])
        self.assertFalse(kwargs["shell"])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.STDOUT)
        self.assertEqual(Path(kwargs["stdout"].name), self.controller.logs / "runner-output.txt")
        if __import__("os").name == "nt":
            self.assertEqual(kwargs["creationflags"], subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
        self.assertEqual(kwargs["cwd"], src)
        self.assertIn(src, kwargs["env"]["PYTHONPATH"])
        self.assertFalse(self.controller.logs.is_relative_to(self.repo))
        self.assertTrue((self.controller.logs / "desktop-run.json").is_file())
        self.controller.process.code = 0
        self.controller.poll()
        self.controller.process = None
        self.assertTrue(self.controller.start()["ok"])
        self.assertNotEqual(self.controller.logs, json.loads((self.runs / next(p.name for p in self.runs.iterdir() if p != self.controller.logs) / "desktop-run.json").read_text())["logs"])

    @patch("auto_coding.desktop_control.Popen")
    def test_dirty_and_default_branch_are_blocked(self, popen):
        (self.repo / "new.txt").write_text("dirty")
        self.assertIn("staged or unstaged", self.controller.start()["error"])
        self.assertFalse(popen.called)
        (self.repo / "new.txt").unlink()
        subprocess.run(["git", "checkout", "-b", "main"], cwd=self.repo, check=True, capture_output=True)
        self.assertIn("main/master", self.controller.start()["error"])
        self.assertFalse(popen.called)

    @patch("auto_coding.desktop_control.Popen")
    def test_detached_head_is_blocked_and_preflight_is_read_only(self, popen):
        subprocess.run(["git", "checkout", "--detach"], cwd=self.repo, check=True, capture_output=True)
        check = self.controller.preflight()
        self.assertFalse(check["branch"])
        self.assertIn("detached HEAD", " ".join(check["errors"]))
        self.assertFalse(self.controller.start()["ok"])
        self.assertFalse(self.runs.exists())
        popen.assert_not_called()

    @patch("auto_coding.desktop_control.Popen")
    def test_resume_rejects_different_exact_plan_even_if_hash_matches(self, popen):
        popen.side_effect = lambda argv, **kw: FakeProcess(argv, **kw)
        self.assertTrue(self.controller.start()["ok"])
        logs = self.controller.logs
        self.controller.process.code = 1
        self.controller.poll()
        import hashlib
        (logs / "state.json").write_text(json.dumps({"status":"stopped", "repo":str(self.repo),
            "plan_sha256":hashlib.sha256(self.plan.read_bytes()).hexdigest()}))
        copy = self.root / "same-content.txt"
        copy.write_bytes(self.plan.read_bytes())
        self.controller.select_plan(copy)
        self.assertIn("original exact", self.controller.resume()["error"])
        self.assertEqual(popen.call_count, 1)
        self.assertEqual(json.loads((logs / "desktop-run.json").read_text())["plan"], str(self.plan))

    @unittest.skipUnless(__import__("os").name == "nt", "Windows PID query")
    def test_windows_pid_probe_queries_without_os_kill(self):
        import ctypes
        from unittest.mock import Mock
        kernel = Mock()
        kernel.OpenProcess.return_value = 123
        def alive(handle, code):
            code._obj.value = 259
            return 1
        kernel.GetExitCodeProcess.side_effect = alive
        with patch("ctypes.WinDLL", return_value=kernel), patch("os.kill") as kill:
            self.assertTrue(self.controller._pid_active(424242))
            kernel.OpenProcess.assert_called_once_with(0x1000, False, 424242)
            kernel.CloseHandle.assert_called_once_with(123)
            kill.assert_not_called()
            kernel.OpenProcess.return_value = None
            with patch("ctypes.get_last_error", return_value=87):
                self.assertFalse(self.controller._pid_active(424242))
            with patch("ctypes.get_last_error", return_value=5):
                self.assertTrue(self.controller._pid_active(424242))
    @patch("auto_coding.desktop_control.Popen")
    def test_nested_missing_run_storage_is_rejected_without_creating_it(self, popen):
        nested = self.repo / "not-created" / "runs"
        controller = DesktopController(nested)
        controller.select_repo(self.repo)
        controller.select_plan(self.plan)
        result = controller.start()
        self.assertFalse(result["ok"])
        self.assertIn("outside the target repository", result["error"])
        self.assertFalse(nested.exists())
        self.assertFalse(popen.called)

    @patch("auto_coding.desktop_control.Popen")
    def test_stopped_run_pid_is_not_treated_as_active(self, popen):
        popen.side_effect = lambda argv, **kw: FakeProcess(argv, **kw)
        self.assertTrue(self.controller.start()["ok"])
        logs = self.controller.logs
        self.controller.process.code = 0
        status = self.controller.poll()
        self.assertFalse(status["active"])
        metadata = json.loads((logs / "desktop-run.json").read_text())
        self.assertEqual(metadata["status"], "stopped")
        self.assertNotIn("pid", metadata)
        # A reused OS PID cannot cause this stopped record to block another run.
        with patch.object(self.controller, "_pid_active", return_value=True):
            self.assertTrue(self.controller.start()["ok"])

    @patch("auto_coding.desktop_control.Popen")
    def test_single_active_job_and_resume_preserves_paths(self, popen):
        popen.side_effect = lambda argv, **kw: FakeProcess(argv, **kw)
        self.controller.start()
        logs = self.controller.logs
        self.assertIn("already active", self.controller.start()["error"])
        # Existing staged changes are deliberately allowed through to runner reconciliation.
        (self.repo / "tracked.txt").write_text("staged edit")
        subprocess.run(["git", "add", "tracked.txt"], cwd=self.repo, check=True)
        (logs / "state.json").write_text(json.dumps({"status": "stopped", "repo": str(self.repo), "plan_sha256": __import__("hashlib").sha256(self.plan.read_bytes()).hexdigest()}))
        self.controller.process.code = 1
        self.controller.poll()
        self.assertTrue(self.controller.resume()["ok"])
        argv = popen.call_args[0][0]
        self.assertIn("--resume", argv)
        self.assertEqual(argv[argv.index("--logs") + 1], str(logs))
        self.assertEqual(argv[-1], str(self.plan))

    @patch("auto_coding.desktop_control.Popen")
    def test_resume_mismatch_stopped_truth_and_missing_paths(self, popen):
        logs = self.root / "oldrun"
        logs.mkdir()
        self.controller.logs = logs
        (logs / "state.json").write_text(json.dumps({"status": "stopped", "repo": str(self.repo), "plan_sha256": "wrong"}))
        self.assertIn("mismatch", self.controller.resume()["error"])
        self.assertFalse(popen.called)
        self.assertFalse(self.controller.select_plan(self.root / "missing.txt")["ok"])
        self.assertFalse(self.controller.select_repo(self.root / "missing")["ok"])
        self.assertFalse(self.controller.select_logs(self.root / "missing-logs")["ok"])

    @patch("auto_coding.desktop_control.Popen", side_effect=OSError("no process"))
    def test_subprocess_failure_is_reported(self, popen):
        result = self.controller.start()
        self.assertFalse(result["ok"])
        self.assertIn("Could not start", result["error"])

    @patch("auto_coding.desktop_control.Popen")
    def test_zero_child_exit_preserves_running_state_and_selected_logs(self, popen):
        popen.side_effect = lambda argv, **kw: FakeProcess(argv, **kw)
        self.assertTrue(self.controller.start()["ok"])
        logs = self.controller.logs
        (logs / "state.json").write_text('{"status":"running","current_task":"one","completed":[]}')
        self.controller.process.code = 0
        data = self.controller.snapshot()
        self.assertFalse(data["controller"]["active"])
        self.assertEqual(data["controller"]["exit_code"], 0)
        self.assertEqual(data["state"]["status"], "running")
        self.assertEqual(data["state"]["completed"], [])
        self.assertEqual(self.controller.logs, logs)

    @patch("auto_coding.desktop_control.Popen")
    def test_reopen_metadata_and_exit_status(self, popen):
        popen.side_effect = lambda argv, **kw: FakeProcess(argv, **kw)
        self.controller.start()
        logs = self.controller.logs
        reopened = DesktopController(self.runs)
        self.assertTrue(reopened.reopen(logs)["ok"])
        self.assertEqual(reopened.repo, self.repo)
        self.assertEqual(reopened.plan, self.plan)
        self.controller.process.code = 7
        status = self.controller.poll()
        self.assertEqual(status["exit_code"], 7)
        self.assertIn("exit code 7", status["error"])

    @patch("auto_coding.desktop_control.Popen")
    def test_resume_rejects_active_child_even_when_reopened_outside_runs_dir(self, popen):
        popen.side_effect = lambda argv, **kw: FakeProcess(argv, **kw)
        self.assertTrue(self.controller.start()["ok"])
        logs = self.controller.logs
        reopened = DesktopController(self.root / "other-app-runs")
        self.assertTrue(reopened.reopen(logs)["ok"])
        # Even a misleading stopped state cannot override the persisted live PID.
        (logs / "state.json").write_text(json.dumps({
            "status": "stopped", "repo": str(self.repo),
            "plan_sha256": __import__("hashlib").sha256(self.plan.read_bytes()).hexdigest(),
        }))
        with patch.object(reopened, "_pid_active", return_value=True):
            result = reopened.resume()
        self.assertFalse(result["ok"])
        self.assertIn("child process is still active", result["error"])
        self.assertEqual(popen.call_count, 1)

    @patch("auto_coding.desktop_control.Popen")
    def test_pid_persistence_failure_keeps_live_job_and_blocks_reopened_resume(self, popen):
        popen.side_effect = lambda argv, **kw: FakeProcess(argv, **kw)
        original_metadata = self.controller._metadata

        def fail_pid_write(logs, pid=None, status="stopped"):
            if pid is not None:
                raise OSError("metadata disk failure")
            return original_metadata(logs, pid=pid, status=status)

        with patch.object(self.controller, "_metadata", side_effect=fail_pid_write):
            result = self.controller.start()
        self.assertTrue(result["ok"])
        self.assertIsNotNone(self.controller.process)
        self.assertTrue(self.controller.job_status()["active"])
        self.assertIn("PID could not be saved", self.controller.job_status()["error"])
        self.assertEqual(json.loads((self.controller.logs / "desktop-run.json").read_text())["status"], "launching")

        reopened = DesktopController(self.root / "elsewhere")
        self.assertTrue(reopened.reopen(self.controller.logs)["ok"])
        # START on a second controller must treat the unresolved launch intent
        # as blocking even though no PID was persisted.
        starter = DesktopController(self.runs)
        starter.select_repo(self.repo)
        starter.select_plan(self.plan)
        result = starter.start()
        self.assertFalse(result["ok"])
        self.assertIn("still active", result["error"])
        self.assertEqual(popen.call_count, 1)
        (self.controller.logs / "state.json").write_text(json.dumps({
            "status": "stopped", "repo": str(self.repo),
            "plan_sha256": __import__("hashlib").sha256(self.plan.read_bytes()).hexdigest(),
        }))
        result = reopened.resume()
        self.assertFalse(result["ok"])
        self.assertIn("active or uncertain", result["error"])
        self.assertTrue(reopened._launch_uncertain)
        self.assertTrue(self.controller.process.gate.is_dir())
        self.assertEqual(popen.call_count, 1)

    @patch("auto_coding.desktop_control.Popen")
    def test_reopen_unknown_pid_reports_uncertainty_and_blocks_new_start(self, popen):
        logs = self.root / "external-run"
        logs.mkdir()
        (logs / "desktop-run.json").write_text(json.dumps({
            "repo": str(self.repo), "plan": str(self.plan),
            "logs": str(logs), "status": "running",
        }))
        reopened = DesktopController(self.root / "different-storage")
        result = reopened.reopen(logs)
        self.assertTrue(result["ok"])
        self.assertIn("unknown", result["warning"].lower())
        status = reopened.job_status()
        self.assertIsNone(status["active"], status)
        self.assertTrue(status["uncertain"])
        self.assertIn("unknown", status["error"].lower())
        self.assertIn("runner may still be active", status["error"].lower())
        self.assertFalse(reopened.start()["ok"])
        self.assertIn("unresolved launch", reopened.error)
        self.assertFalse(popen.called)

    @patch("auto_coding.desktop_control.Popen")
    def test_select_unknown_pid_without_reopen_blocks_start(self, popen):
        logs = self.root / "external-run"
        logs.mkdir()
        (logs / "desktop-run.json").write_text(json.dumps({
            "repo": str(self.repo), "plan": str(self.plan),
            "logs": str(logs), "status": "launching", "pid": "invalid",
        }))
        controller = DesktopController(self.root / "different-storage")
        self.assertTrue(controller.select_repo(self.repo)["ok"])
        self.assertTrue(controller.select_plan(self.plan)["ok"])
        self.assertTrue(controller.select_logs(logs)["ok"])
        self.assertFalse(controller.start()["ok"])
        self.assertFalse(popen.called)
        status = controller.job_status()
        self.assertIsNone(status["active"])
        self.assertTrue(status["uncertain"])

    def test_reopen_stopped_metadata_ignores_stale_pid(self):
        logs = self.root / "old-run"
        logs.mkdir()
        (logs / "desktop-run.json").write_text(json.dumps({
            "repo": str(self.repo), "plan": str(self.plan),
            "logs": str(logs), "status": "stopped", "pid": 424242,
        }))
        reopened = DesktopController(self.runs)
        self.assertTrue(reopened.reopen(logs)["ok"])
        with patch.object(reopened, "_pid_active", return_value=True):
            status = reopened.job_status()
        self.assertIs(status["active"], False)
        self.assertFalse(status["uncertain"])
        self.assertIsNone(status["error"])

    def test_invalid_pids_remain_uncertain(self):
        logs = self.root / "invalid-pid-run"
        logs.mkdir()
        controller = DesktopController(self.root / "elsewhere")
        for bad_pid in [None, 0, -1, "424242", True]:
            with self.subTest(pid=bad_pid):
                (logs / "desktop-run.json").write_text(json.dumps({
                    "repo": str(self.repo), "plan": str(self.plan),
                    "logs": str(logs), "status": "running", "pid": bad_pid,
                }))
                self.assertTrue(controller.reopen(logs)["ok"])
                result = controller.job_status()
                self.assertIsNone(result["active"], result)
                self.assertTrue(result["uncertain"])

    @patch("auto_coding.desktop_control.Popen")
    def test_missing_reopened_child_reports_stopped_without_changing_runner_state(self, popen):
        popen.side_effect = lambda argv, **kw: FakeProcess(argv, **kw)
        self.assertTrue(self.controller.start()["ok"])
        logs = self.controller.logs
        runner_state = {"status": "stopped", "reason": "interrupted"}
        (logs / "state.json").write_text(json.dumps(runner_state))
        reopened = DesktopController(self.runs)
        self.assertTrue(reopened.reopen(logs)["ok"])
        with patch.object(reopened, "_pid_active", return_value=False):
            status = reopened.job_status()
        self.assertFalse(status["active"])
        self.assertIn("no longer running", status["error"])
        self.assertEqual(json.loads((logs / "state.json").read_text()), runner_state)
        self.assertEqual(json.loads((logs / "desktop-run.json").read_text())["status"], "stopped")

    def save_batch(self, name):
        from auto_coding.batch_storage import create_batch
        parent = self.root / 'batches'
        batch = create_batch(parent, name, (self.repo,))
        result = self.controller.configure_batch('save', parent=parent, selected=batch)
        self.assertTrue(result['ok'], result)
        return batch

    @patch('auto_coding.desktop_control.Popen', side_effect=FakeProcess)
    def test_batch_import_launch_switch_restart_and_original_resume(self, spawn):
        from auto_coding.simple_run import load_tasks
        first = self.save_batch('first')
        self.assertTrue(self.controller.select_plan(self.plan)['ok'])
        imported = self.controller.plan
        original = imported.read_bytes()
        self.plan.write_text('Source edited after import')
        self.assertEqual(imported.read_bytes(), original)
        self.assertTrue(self.controller.start()['ok'])
        logs = self.controller.logs
        self.assertEqual(logs.parent, first / '03_Runs')
        self.assertTrue(logs.name.startswith('Run_'))
        self.assertEqual(spawn.call_args.args[0][-1], str(imported))
        self.assertNotIn('--auto-push-repository', spawn.call_args.args[0])
        self.assertFalse(self.controller.select_plan(self.plan)['ok'])
        self.assertEqual(self.controller.plan, imported)
        self.assertFalse(self.controller.configure_batch('save', parent=first.parent, selected=first)['ok'])
        state = {'run_id': 'original-run', 'status': 'stopped', 'repo': str(self.repo), 'plan_sha256': load_tasks(imported)[1],
                 'completed': [], 'history': [{'commit': 'approved-local'}]}
        (logs / 'state.json').write_text(json.dumps(state))
        (logs / 'run-manifest.json').write_text(json.dumps({'run_id': state['run_id'],
            'target_repo': str(self.repo), 'plan_sha256': state['plan_sha256']}))
        self.controller.process.code = 0
        self.controller.poll()
        second = self.save_batch('second')
        self.assertEqual(self.controller.logs, logs)
        self.assertIn('approved-local', self.controller._approved_checkpoints())
        from auto_coding.desktop_app import Bridge
        dialogs = Mock()
        bridge = Bridge(controller=self.controller, dialogs=dialogs)
        bridge._root = logs
        (logs / 'one-01-test-1.txt').write_text('Permitted test evidence')
        (logs / 'one-01-a-prompt.txt').write_text('Excluded fixture prompt')
        def exported_archive(export_bridge):
            result = export_bridge.download_logs()
            self.assertTrue(result['ok'], result)
            export = Path(result['path'])
            self.assertEqual(export.parent, first / '04_Exports')
            self.assertRegex(export.name, r'^Run_Diagnostics_[0-9a-f]{32}\.zip$')
            with zipfile.ZipFile(export) as archive:
                self.assertIsNone(archive.testzip())
                manifest = json.loads(archive.read('manifest.json'))
                self.assertEqual(manifest['batch_id'], json.loads((first / 'batch.json').read_text())['id'])
                self.assertEqual(manifest['kind'], 'run')
                self.assertEqual(json.loads(archive.read('evidence/state.json'))['run_id'], 'original-run')
                run_manifest = json.loads(archive.read('evidence/run-manifest.json'))
                self.assertEqual(run_manifest['run_id'], 'original-run')
                self.assertEqual(run_manifest['target_repo'], str(self.repo))
                self.assertEqual(run_manifest['plan_sha256'], state['plan_sha256'])
                self.assertEqual(archive.read('evidence/one-01-test-1.txt'), b'Permitted test evidence')
                self.assertNotIn('evidence/one-01-a-prompt.txt', archive.namelist())
            self.assertEqual(list((second / '04_Exports').iterdir()), [])
            dialogs.save.assert_not_called()
            return export
        export = exported_archive(bridge)
        original_export = export.read_bytes()
        self.assertNotEqual(exported_archive(bridge), export)
        self.assertEqual(export.read_bytes(), original_export)
        # Recover and stop the original job; the selected batch must not receive its request.
        state['status'] = 'running'
        (logs / 'state.json').write_text(json.dumps(state))
        request = stop_control.identity(logs)
        with patch.object(self.controller, 'poll', return_value={'active': None, 'uncertain': True}):
            self.assertTrue(self.controller.stop_after_task(request)['ok'])
        self.assertTrue((logs / 'stop-request-00000000.json').exists())
        self.assertEqual(list((second / '03_Runs').iterdir()), [])
        state['status'] = 'stopped'
        (logs / 'state.json').write_text(json.dumps(state))
        self.assertFalse(self.controller.start()['ok'])  # Explicitly import into the new batch first.
        restarted = DesktopController(self.runs)
        self.assertIn(logs, restarted._run_directories())
        self.assertTrue(restarted.reopen(logs)['ok'])
        self.assertEqual(restarted.plan, imported)
        self.assertTrue(restarted.resume()['ok'])
        argv = spawn.call_args.args[0]
        self.assertIn('--resume', argv)
        self.assertEqual(argv[-1], str(imported))
        self.assertEqual(argv[argv.index('--logs') + 1], str(logs))
        restarted.process.code = 0
        restarted.poll()
        reopened_bridge = Bridge(controller=restarted, dialogs=dialogs)
        reopened_bridge._root = logs
        self.assertNotEqual(exported_archive(reopened_bridge), export)
        self.assertEqual(export.read_bytes(), original_export)
        self.assertEqual(subprocess.run(['git', 'status', '--porcelain'], cwd=self.repo,
                         capture_output=True, text=True, check=True).stdout, '')

    def test_prior_batch_running_and_cleanup_uncertain_block_after_switch_and_restart(self):
        from auto_coding.repository_ownership import preserve_process_uncertainty
        first = self.save_batch('first')
        old = first / '03_Runs' / 'Run_prior'
        old.mkdir()
        second = self.save_batch('second')
        # A previous desktop can still report activity after this selection.
        metadata = {'repo': str(self.repo), 'plan': str(self.plan), 'status': 'running', 'pid': 99999999}
        (old / 'desktop-run.json').write_text(json.dumps(metadata))
        legacy = self.runs / 'run-legacy'
        legacy.mkdir(parents=True)
        (legacy / 'state.json').write_text(json.dumps({'repo': str(self.repo), 'status': 'stopped'}))
        for controller in (self.controller, DesktopController(self.runs)):
            controller.select_repo(self.repo)
            self.assertIn(old, controller._run_directories())
            self.assertIn(legacy, controller._run_directories())
            self.assertTrue(controller.checkout_busy(self.repo))
            self.assertTrue(controller._other_active_run())
            with patch('auto_coding.desktop_control.Popen') as launch:
                self.assertFalse(controller.start()['ok'])
                self.assertFalse(controller.start_audit('fake')['ok'])
                launch.assert_not_called()
        metadata['status'] = 'stopped'
        (old / 'desktop-run.json').write_text(json.dumps(metadata))
        preserve_process_uncertainty(self.repo, old)
        restarted = DesktopController(self.runs)
        restarted.select_repo(self.repo)
        self.assertTrue(restarted.checkout_busy(self.repo))
        self.assertTrue(restarted._other_active_run())
        self.assertIsNone(self.controller.logs)
        self.assertEqual(self.controller.runs_dir, second / '03_Runs')

    def test_imported_plan_tampering_and_publication_block_before_spawn(self):
        self.save_batch('first')
        self.assertTrue(self.controller.select_plan(self.plan)['ok'])
        imported = self.controller.plan
        imported.write_text('Changed imported bytes')
        with patch('auto_coding.desktop_control.Popen') as launch:
            self.assertFalse(self.controller.start()['ok'])
            self.assertFalse(self.controller.start_audit('fake')['ok'])
            launch.assert_not_called()
        self.assertTrue(self.controller.select_plan(self.plan)['ok'])
        self.controller.repository = 'owner/repo'
        with patch('auto_coding.desktop_control.Popen') as launch:
            self.assertFalse(self.controller.start(auto_push=True)['ok'])
            launch.assert_not_called()


class DesktopAuditTests(unittest.TestCase):
    def setUp(self):
        # Reuse disposable Git and deterministic read-only auditor fixtures.
        from test_plan_audit import PlanAuditTests
        self.fixture = PlanAuditTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.controller = DesktopController(self.fixture.root / "desktop-runs")
        self.controller.select_repo(self.fixture.repo)
        self.controller.select_plan(self.fixture.plan)

    def launch(self):
        with patch("auto_coding.desktop_control.check_audit_model"), patch(
                "auto_coding.desktop_control.Popen", side_effect=FakeProcess) as spawn:
            result = self.controller.start_audit("fake-audit-model", "Complete the goal")
        self.assertTrue(result["ok"], result)
        return spawn.call_args

    def test_batch_audit_uses_imported_bytes_and_original_ledger_location(self):
        from auto_coding.batch_storage import create_batch
        from auto_coding import plan_audit, simple_run
        batch = create_batch(self.fixture.root / 'batches', 'first', (self.fixture.repo,))
        self.assertTrue(self.controller.configure_batch('save', parent=batch.parent, selected=batch)['ok'])
        self.assertTrue(self.controller.select_plan(self.fixture.plan)['ok'])
        imported = self.controller.plan
        before = self.fixture.files()
        args, _ = self.launch()
        logs = self.controller.logs
        self.assertEqual(logs.parent, batch / '02_Audit')
        self.assertTrue(logs.name.startswith('Audit_'))
        self.assertEqual(args[0][-1], str(imported))
        self.controller.process.code = 0
        self.controller.poll()
        # Execute the actual constructed CLI with only the agent replaced.
        import contextlib
        import io
        original = simple_run.audit
        def fake_agent(*args, **kwargs):
            return original(*args, execute=self.fixture.execute, **kwargs)
        with patch.object(simple_run, 'audit', side_effect=fake_agent), patch.object(
                simple_run.shutil, 'which', return_value='codex'), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(simple_run.main(args[0][4:]), 0)
        ledger = plan_audit.read_json(plan_audit.ledger_path(self.fixture.repo, self.fixture.identity()))
        self.assertEqual(Path(ledger['directory']), logs / 'audit')
        self.assertTrue(self.controller.audit_status()['start_approved'])
        self.assertEqual(self.fixture.files(), before)
        self.fixture.plan.write_text('{}')
        self.assertTrue(self.controller.audit_status()['start_approved'])
        imported.write_text('{}')
        self.assertFalse(self.controller.audit_status()['start_approved'])

    def test_batch_change_cannot_retry_consumed_audit_intent_without_cli_ledger(self):
        from auto_coding.batch_storage import create_batch
        first = create_batch(self.fixture.root / 'batches', 'first', (self.fixture.repo,))
        self.assertTrue(self.controller.configure_batch('save', parent=first.parent, selected=first)['ok'])
        self.assertTrue(self.controller.select_plan(self.fixture.plan)['ok'])
        with patch('auto_coding.desktop_control.check_audit_model'), patch(
                'auto_coding.desktop_control.Popen', side_effect=OSError('fixture spawn failure')):
            self.assertFalse(self.controller.start_audit('fake-audit-model')['ok'])
        original = self.controller.logs
        second = create_batch(first.parent, 'second', (self.fixture.repo,))
        self.assertTrue(self.controller.configure_batch('save', parent=second.parent, selected=second)['ok'])
        self.assertTrue(self.controller.select_plan(self.fixture.plan)['ok'])
        self.controller.logs = None  # A fresh application has no selected historical logs.
        self.assertFalse(self.controller.audit_status()['audit_ready'])
        with patch('auto_coding.desktop_control.check_audit_model'), patch('auto_coding.desktop_control.Popen') as spawn:
            result = self.controller.start_audit('fake-audit-model')
            self.assertFalse(result['ok'])
            self.assertIn('already recorded', result['error'])
            spawn.assert_not_called()
        self.assertTrue(original.exists())
        self.assertEqual(list((second / '02_Audit').iterdir()), [])

    def test_cli_argv_identity_external_storage_and_duplicate_click(self):
        args, options = self.launch()
        argv = args[0]
        self.assertEqual(argv, [__import__('sys').executable, '-B', '-m', 'auto_coding.simple_run',
            'audit', '--repo', str(self.fixture.repo), '--logs', str(self.controller.logs / 'audit'),
            '--audit-model', 'fake-audit-model', '--audit-goal', 'Complete the goal',
            '--audit-effort', 'high', '--timeout', '300', str(self.fixture.plan)])
        self.assertFalse(options['shell'])
        self.assertEqual(options['env']['PYTHONPATH'], str(Path(__file__).resolve().parents[1] / 'src'))
        saved = json.loads((self.controller.logs / 'desktop-audit.json').read_text())
        self.assertEqual(saved['identity'], self.fixture.identity())
        self.assertEqual(saved['configuration']['reasoning'], 'high')
        self.assertIs(saved['configuration']['controller_tests'], False)
        self.assertFalse(self.controller.logs.is_relative_to(self.fixture.repo))
        self.assertEqual(self.controller.audit_status()['status'], 'Running')
        with patch('auto_coding.desktop_control.Popen') as spawn:
            self.assertFalse(self.controller.start_audit('fake-audit-model')['ok'])
            spawn.assert_not_called()
        self.controller.process.code = 0
        self.controller.poll()
        self.assertEqual(self.controller.audit_status()['status'], 'Infrastructure error')
        with patch('auto_coding.desktop_control.check_audit_model'), patch('auto_coding.desktop_control.Popen') as spawn:
            result = self.controller.start_audit('fake-audit-model')
            self.assertIn('already recorded', result['error'])
            spawn.assert_not_called()
        self.assertFalse(self.controller.resume()['ok'])

    def test_crash_unknown_pid_and_failed_spawn_never_retry(self):
        self.launch()
        logs = self.controller.logs
        with patch.object(DesktopController, '_pid_active', return_value=True):
            live = DesktopController(self.controller.runs_dir)
            live.reopen(logs)
            self.assertEqual(live.audit_status()['status'], 'Running')
        metadata = json.loads((logs / 'desktop-run.json').read_text())
        metadata.pop('pid')
        (logs / 'desktop-run.json').write_text(json.dumps(metadata))
        reopened = DesktopController(self.controller.runs_dir)
        self.assertTrue(reopened.reopen(logs)['ok'])
        self.assertIsNone(reopened.job_status()['active'])
        self.assertEqual(reopened.audit_status()['status'], 'Unknown')
        with patch('auto_coding.desktop_control.Popen') as spawn:
            self.assertFalse(reopened.start_audit('fake-audit-model')['ok'])
            spawn.assert_not_called()
        self.controller.process.code = 1
        self.controller.poll()

    def test_constructed_command_executes_existing_cli_audit_only(self):
        from auto_coding import simple_run as runner
        import contextlib
        import io
        args, _ = self.launch()
        # The fake launcher has claimed the reservation. Its confirmed exit
        # lets this test execute the exact CLI argv in-process with a fake agent.
        self.controller.process.code = 0
        self.controller.poll()
        original = runner.audit
        def fake_agent(*args, **kwargs):
            return original(*args, execute=self.fixture.execute, **kwargs)
        before = self.fixture.files()
        with patch.object(runner, 'audit', side_effect=fake_agent), patch.object(
                runner.shutil, 'which', return_value='codex'), patch.object(runner, 'run') as implementation, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(runner.main(args[0][4:]), 0)
            implementation.assert_not_called()
        self.assertEqual(self.fixture.files(), before)
        self.assertEqual(len(self.fixture.calls), 1)
        self.assertEqual(self.controller.audit_status()['status'], 'APPROVE')
        reopened = DesktopController(self.controller.runs_dir)
        reopened.reopen(self.controller.logs)
        self.assertEqual(reopened.audit_status()['status'], 'APPROVE')
        self.controller.exit_code = 1
        self.assertEqual(self.controller.audit_status()['status'], 'APPROVE')
        self.controller.exit_code = 0
        identity = self.controller.audit_status()['identity']
        (self.fixture.repo / 'changed-source').write_text('changed after audit')
        self.assertEqual(reopened.audit_status()['status'], 'Unknown')
        self.assertEqual(reopened.audit_status()['identity'], identity)

    def test_failed_spawn_consumes_desktop_intent_and_preserves_diagnostics(self):
        with patch('auto_coding.desktop_control.check_audit_model'), patch(
                'auto_coding.desktop_control.Popen', side_effect=OSError('spawn failed')) as spawn:
            self.assertFalse(self.controller.start_audit('fake-audit-model')['ok'])
            logs = self.controller.logs
            self.assertTrue((logs / 'desktop-audit.json').is_file())
            self.assertTrue((logs / 'runner-output.txt').is_file())
            self.assertFalse(self.controller.start_audit('fake-audit-model')['ok'])
            spawn.assert_called_once()

    def test_powershell_cli_reports_load_without_second_model_call(self):
        from auto_coding import simple_run as runner
        from auto_coding.desktop_app import Bridge
        import contextlib
        import io
        for decision in ('APPROVE', 'REVISE', 'BLOCK'):
            with self.subTest(decision=decision):
                # Each input version receives its own one-shot identity.
                self.fixture.document['tasks'][0]['prompt'] = 'Plan for ' + decision
                self.fixture.plan.write_text(json.dumps(self.fixture.document))
                self.fixture.report['decision'] = decision
                self.fixture.report['recommended_changes'] = ['Revise scope'] if decision == 'REVISE' else []
                self.fixture.report['blocking_issues'] = ['Dependency missing'] if decision == 'BLOCK' else []
                directory = self.fixture.root / decision
                original = runner.audit
                def fake_agent(*args, **kwargs):
                    return original(*args, execute=self.fixture.execute, **kwargs)
                with patch.object(runner, 'audit', side_effect=fake_agent), patch.object(
                        runner.shutil, 'which', return_value='codex'), contextlib.redirect_stdout(io.StringIO()):
                    code = runner.main(['audit', '--repo', str(self.fixture.repo), '--logs', str(directory),
                        '--audit-model', 'fake-audit-model', '--audit-goal', 'CLI goal', '--timeout', '300',
                        str(self.fixture.plan)])
                self.assertEqual(code, 0 if decision == 'APPROVE' else 1)
                count = len(self.fixture.calls)
                controller = DesktopController(self.controller.runs_dir)
                controller.reopen(directory)
                controller.select_plan(self.fixture.plan)
                self.assertEqual(controller.audit_status()['status'], decision)
                with patch('auto_coding.desktop_control.Popen') as spawn, patch(
                        'auto_coding.desktop_control.check_audit_model') as check:
                    self.assertTrue(controller.start_audit('fake-audit-model')['reused'])
                    spawn.assert_not_called()
                    check.assert_not_called()
                self.assertEqual(len(self.fixture.calls), count)
                bridge = Bridge(controller=controller)
                self.assertEqual(bridge.job_status()['audit']['report']['decision'], decision)
                (directory / 'audit-report.json').write_text('{}')
                self.assertEqual(controller.audit_status()['status'], 'Unknown')

    def test_missing_model_auth_config_and_dirty_target_fail_before_spawn(self):
        with patch('auto_coding.desktop_control.Popen') as spawn:
            self.assertIn('audit-model', self.controller.start_audit('')['error'])
            with patch('auto_coding.desktop_control.check_audit_model', side_effect=ValueError('Sign in first')):
                self.assertIn('Sign in', self.controller.start_audit('fake-audit-model')['error'])
            self.assertFalse(self.controller.runs_dir.exists())
            (self.fixture.repo / 'dirty').write_text('dirty')
            self.assertFalse(self.controller.start_audit('fake-audit-model')['ok'])
            spawn.assert_not_called()

    def test_uncertain_configuration_probe_preserves_process_boundary(self):
        from auto_coding.repository_ownership import execution_lock
        failure = OSError('Configuration process cleanup unknown')
        failure.process_started = True
        failure.cleanup_confirmed = False
        with patch('auto_coding.desktop_control.check_audit_model', side_effect=failure), patch(
                'auto_coding.desktop_control.Popen') as spawn:
            self.assertFalse(self.controller.start_audit('fake-audit-model')['ok'])
            self.assertTrue(self.controller.job_status()['uncertain'])
            self.assertTrue(execution_lock(self.fixture.repo, '.process-uncertain.json').is_file())
            spawn.assert_not_called()


class StopPublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / "target"
        self.repo.mkdir()
        self.logs = self.root / "logs"
        self.logs.mkdir()
        state = {"run_id": "run-1", "repo": str(self.repo), "plan_sha256": "plan-sha", "status": "running"}
        manifest = {"run_id": "run-1", "target_repo": str(self.repo), "plan_sha256": "plan-sha"}
        (self.logs / "state.json").write_text(json.dumps(state))
        (self.logs / "run-manifest.json").write_text(json.dumps(manifest))
        self.binding = stop_control.identity(self.logs)
        self.target = self.logs / "stop-request-00000000.json"
        self.publisher_name = "rename" if stop_control.os.name == "nt" else "link"
        self.publish = getattr(stop_control.os, self.publisher_name)

    def assert_no_temporary_files(self):
        self.assertEqual(list(self.logs.glob(".stop-*.tmp")), [])

    def test_stop_publication_uses_native_atomic_operation_after_fsync(self):
        other = "link" if self.publisher_name == "rename" else "rename"
        def publish(temporary, target):
            self.assertTrue(sync.called)
            self.assertEqual(Path(temporary).parent, self.logs)
            self.assertEqual(json.loads(Path(temporary).read_text()), self.binding)
            self.assertFalse(Path(target).exists())
            return self.publish(temporary, target)
        with patch.object(stop_control.os, "fsync", wraps=stop_control.os.fsync) as sync, \
                patch.object(stop_control.os, self.publisher_name, side_effect=publish) as publication, \
                patch.object(stop_control.os, other, side_effect=AssertionError("Wrong platform publication operation")):
            self.assertEqual(stop_control.request(self.logs, self.binding), self.binding)
        sync.assert_called_once()
        publication.assert_called_once()
        self.assertEqual(stop_control.pending(self.logs), self.binding)
        self.assert_no_temporary_files()

    def test_stop_repeated_request_keeps_existing_evidence_without_republishing(self):
        with patch.object(stop_control.os, self.publisher_name, wraps=self.publish) as publication:
            self.assertEqual(stop_control.request(self.logs, self.binding), self.binding)
            original = self.target.read_bytes()
            self.assertEqual(stop_control.request(self.logs, self.binding), self.binding)
        publication.assert_called_once()
        self.assertEqual(self.target.read_bytes(), original)
        self.assert_no_temporary_files()

    def test_stop_conflicting_existing_evidence_is_never_overwritten(self):
        original = json.dumps(dict(self.binding, run_id="another-run")).encode("utf-8")
        self.target.write_bytes(original)
        with patch.object(stop_control.os, self.publisher_name, side_effect=AssertionError("Must not publish")):
            with self.assertRaisesRegex(ValueError, "another run"):
                stop_control.request(self.logs, self.binding)
        self.assertEqual(self.target.read_bytes(), original)
        self.assert_no_temporary_files()

    def test_stop_conflicting_race_preserves_evidence_and_cleans_temporary_file(self):
        original = json.dumps(dict(self.binding, run_id="another-run")).encode("utf-8")
        def publish(temporary, target):
            Path(target).write_bytes(original)
            return self.publish(temporary, target)
        with patch.object(stop_control.os, self.publisher_name, side_effect=publish):
            with self.assertRaisesRegex(ValueError, "another run"):
                stop_control.request(self.logs, self.binding)
        self.assertEqual(self.target.read_bytes(), original)
        self.assert_no_temporary_files()

    def test_stop_matching_race_is_idempotent_without_overwrite(self):
        original = json.dumps(self.binding, indent=2).encode("utf-8")
        def publish(temporary, target):
            Path(target).write_bytes(original)
            return self.publish(temporary, target)
        with patch.object(stop_control.os, self.publisher_name, side_effect=publish):
            self.assertEqual(stop_control.request(self.logs, self.binding), self.binding)
        self.assertEqual(self.target.read_bytes(), original)
        self.assert_no_temporary_files()

    def test_stop_publication_failure_cleans_temporary_file_without_fallback(self):
        with patch.object(stop_control.os, self.publisher_name, side_effect=PermissionError("publication denied")):
            with self.assertRaisesRegex(PermissionError, "publication denied"):
                stop_control.request(self.logs, self.binding)
        self.assertFalse(self.target.exists())
        self.assert_no_temporary_files()


if __name__ == "__main__": unittest.main()
