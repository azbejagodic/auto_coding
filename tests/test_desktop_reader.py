import json
import hashlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from auto_coding.desktop_reader import read_run, read_evidence, export_run, export_file
from auto_coding.desktop_app import HTML


class DesktopReaderTests(unittest.TestCase):
    def test_export_missing_truncated_unapproved_and_changed_evidence(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'state.json').write_text('{"status":"stopped"}')
            (root / 'events.jsonl').write_text('{"event":"stopped"}\n{"event":')
            (root / 'large.txt').write_bytes(b'x' * (1024 * 1024 + 1))
            (root / 'test.txt').write_text('original')
            approved = {'test.txt': hashlib.sha256(b'original').hexdigest(), 'large.txt': 'x', 'missing.txt': 'x'}
            data = export_run(root, approved)
            self.assertIn('Line 2', data['event_errors'][0])
            self.assertIn('1 MB', data['files']['large.txt']['text'])
            self.assertFalse(data['files']['missing.txt']['ok'])
            self.assertEqual(data['files']['test.txt']['text'], 'original')
            (root / 'test.txt').write_text('changed')
            self.assertIn('changed', export_run(root, approved)['files']['test.txt']['text'])
            for name in ('../test.txt', '/test.txt', 'C:\\test.txt', '.env', 'credentials.json',
                         'scratch/test.txt', 'task-a-prompt.txt', 'file.txt:stream'):
                self.assertFalse(export_file(root, name)['ok'], name)
            (root / 'events.jsonl').write_text(''.join('{"event":"stopped"}\n' for _ in range(2001)))
            data = export_run(root)
            self.assertTrue(data['events_truncated'])
            self.assertEqual(len(data['events']), 2000)

    def test_export_symlink_denial_is_deterministic_without_host_privileges(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'link.txt').write_text('must not read')
            original = Path.is_symlink
            with patch.object(Path, 'is_symlink', lambda path: path.name == 'link.txt' or original(path)):
                self.assertFalse(export_file(root, 'link.txt')['ok'])
            (root / 'state.json').write_text('{"status":"stopped"}')
            with patch.object(Path, 'is_symlink', lambda path: path.name == 'state.json' or original(path)):
                with self.assertRaisesRegex(ValueError, 'Linked run records'):
                    export_run(root)

    def test_export_denies_symlinks_even_within_log_directory(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'source.txt').write_text('source')
            try:
                (root / 'link.txt').symlink_to(root / 'source.txt')
            except (OSError, NotImplementedError):
                self.skipTest('symlinks unavailable')
            self.assertFalse(export_file(root, 'link.txt')['ok'])

    def test_cli_progress_clock_and_final_verification_evidence(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = {"task_ids": ["durable-b", "durable-a"], "start_time_utc": "2026-10-25T10:00:00Z"}
            state = {"status": "running", "completed": ["durable-b"], "current_task": "durable-a"}
            def snapshot():
                (root / "run-manifest.json").write_text(json.dumps(manifest))
                (root / "state.json").write_text(json.dumps(state))
                return read_run(root)["summary"]
            self.assertEqual(snapshot()["current"], 2)
            state["completed"] = ["durable-b", "durable-a"]
            self.assertEqual(snapshot()["current"], 2)  # checkpoint and retry keep their ID position
            state.update(status="completed", current_task=None)
            self.assertFalse(snapshot()["completion_confirmed"])
            state["final_verification_result"] = {"status": "failed", "outcome": "test_failure"}
            self.assertEqual(snapshot()["error"], "test_failure")
            self.assertFalse(snapshot()["completion_confirmed"])
            state["final_verification_result"] = {"status": "passed", "tests": [
                {"exit_code": 0, "timed_out": False, "cleanup_confirmed": True, "output": "final-test.txt"}]}
            self.assertFalse(snapshot()["completion_confirmed"], "Missing test evidence")
            self.assertFalse(snapshot()['verification_confirmed'])
            (root / "final-test.txt").write_text("Ran 1 test\nOK\n")
            event = {"actor": "controller", "event": "run_completed", "outcome": "success",
                     "timestamp_utc": "2026-10-25T11:01:01Z"}
            (root / "events.jsonl").write_text(json.dumps(event) + "\n")
            summary = snapshot()
            self.assertTrue(summary["completion_confirmed"])
            self.assertTrue(summary['verification_confirmed'])
            self.assertEqual(summary["current"], 2)
            self.assertEqual(summary["duration_seconds"], 3661)
            self.assertEqual(read_run(root)["summary"], summary, "Reopening uses persisted clock evidence")
            with (root / "events.jsonl").open("a") as stream:
                stream.write('{"event":')
            self.assertFalse(snapshot()["completion_confirmed"], "A torn event cannot establish completion")

    def test_repair_review_retest_publication_clock_and_original_task_count(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'run-manifest.json').write_text(json.dumps({
                'run_id': 'original', 'task_ids': ['one'], 'start_time_utc': '2026-10-25T10:00:00Z'}))
            (root / 'state.json').write_text(json.dumps({
                'run_id': 'original', 'status': 'stopped', 'completed': ['one'], 'current_task': 'one'}))
            events = []
            def add(actor, event, expected, **fields):
                events.append(dict(actor=actor, event=event, run_id='original', **fields))
                (root / 'events.jsonl').write_text('\n'.join(json.dumps(e) for e in events))
                data = read_run(root)
                self.assertEqual(data['summary']['stage'], expected)
                self.assertEqual(data['summary']['current'], 1)
                self.assertEqual(data['task_count'], 1)
                self.assertFalse(data['summary']['completion_confirmed'])
                self.assertEqual(read_run(root)['summary'], data['summary'])
                return data['summary']
            add('controller', 'run_started', None)
            add('controller', 'final_verification_started', 'Sandbox Testing')
            for number in (1, 2, 3, 4, 5):
                add('controller', 'sandbox_correction_reserved', f'Sandbox Fix {number}/5', metadata={'round': number})
                add('Codex B', 'review_started', 'Reviewing Fix')
                add('Codex A', 'process_started', f'Sandbox Fix {number}/5')
                add('controller', 'sandbox_correction_checkpoint', 'Sandbox Retesting')
                add('controller', 'final_verification_started', 'Sandbox Retesting')
            add('Git', 'push_started', 'Publishing')
            summary = add('Git', 'push_finished', 'Publishing', outcome='failed', timestamp_utc='2026-10-25T12:00:00Z')
            self.assertEqual(summary['duration_seconds'], 7200)
            self.assertIsNone(add('controller', 'resume_started', None)['duration_seconds'])
            add('Git', 'push_started', 'Publishing')
            summary = add('Git', 'push_finished', 'Publishing', outcome='success', timestamp_utc='2026-10-25T13:00:00Z')
            self.assertEqual(summary['duration_seconds'], 10800)

    def test_missing_malformed_legacy_clocks_and_task_ids(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "state.json").write_text(json.dumps({"status": "completed", "created_utc": "yesterday",
                                                       "completed": ["duplicate", "duplicate"]}))
            summary = read_run(root)["summary"]
            self.assertIsNone(summary["start_utc"])
            self.assertIsNone(summary["duration_seconds"])
            self.assertIsNone(summary["completed"])
            self.assertFalse(summary["completion_confirmed"])
            (root / "run-manifest.json").write_text('{"task_ids":["duplicate","duplicate"]}')
            self.assertIsNone(read_run(root)["task_count"])
            (root / "events.jsonl").write_text(json.dumps({"actor": "controller", "event": "run_started",
                "timestamp_utc": "2026-10-25T12:00:00Z"}) + "\n" + json.dumps({"actor": "controller",
                "event": "stopped", "timestamp_utc": "2026-10-25T11:00:00Z"}))
            summary = read_run(root)["summary"]
            self.assertEqual(summary["start_utc"], "2026-10-25T12:00:00+00:00")
            self.assertIsNone(summary["duration_seconds"], "Clock reversal cannot create a negative duration")

    def test_legacy_counts_resume_and_malformed_event_fields(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = {"status": "stopped", "completed": ["first"], "current_task": "second"}
            (root / "state.json").write_text(json.dumps(state))
            events = [
                {"actor": "controller", "event": "run_started", "timestamp_utc": "2026-10-25T10:00:00Z"},
                {"actor": "controller", "event": "plan_validated", "metadata": {"task_count": 3}},
                {"actor": "controller", "event": "stopped", "timestamp_utc": "2026-10-25T11:00:00Z",
                 "metadata": {"reason": "attempt limit"}}]
            def snapshot():
                (root / "events.jsonl").write_text("\n".join(json.dumps(e) for e in events))
                return read_run(root)
            data = snapshot()
            self.assertEqual(data["task_count"], 3)
            self.assertEqual(data["summary"]["current"], 2)
            self.assertEqual(data["summary"]["duration_seconds"], 3600)
            self.assertEqual(data["summary"]["error"], "attempt limit")
            events.append({"actor": "controller", "event": "resume_started", "timestamp_utc": "2026-10-25T12:00:00Z"})
            data = snapshot()
            self.assertTrue(data["summary"]["execution_open"])
            self.assertIsNone(data["summary"]["duration_seconds"], "Previous stop duration must not describe a resumed run")
            events.append({"actor": "controller", "event": [], "metadata": [], "timestamp_utc": {}})
            self.assertFalse(snapshot()["summary"]["completion_confirmed"])

    def test_populated_run_and_sequence_sort(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "state.json").write_text(json.dumps({"status":"completed", "completed":["one"], "history":[{"task":"one", "attempt":1}]}))
            events = [{"seq":2,"timestamp_utc":"t2","actor":"Git","event":"task_completed","outcome":"success"}, {"seq":1,"timestamp_utc":"t1","actor":"controller","event":"run_started","outcome":"started"}]
            (root / "events.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n")
            data = read_run(root)
            self.assertEqual(data["state"]["completed"], ["one"])
            self.assertEqual([e["seq"] for e in data["events"]], [1, 2])

    def test_timeline_reports_missing_and_safe_evidence_without_reading_it(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            evidence = root / "present.txt"
            evidence.write_text("possibly sensitive body", encoding="utf-8")
            event = {"seq": 1, "evidence": {"output": "missing.txt", "trace": "present.txt",
                                               "unsafe": "../outside.txt"}}
            (root / "events.jsonl").write_text(json.dumps(event), encoding="utf-8")
            original_open = Path.open
            def records_only(path, *args, **kwargs):
                self.assertNotIn(path.name, ('present.txt', 'missing.txt', 'outside.txt'),
                                 'Polling and unapproved export must not open evidence bodies')
                return original_open(path, *args, **kwargs)
            with patch.object(Path, 'open', records_only):
                snapshot = read_run(root)
                unapproved = export_run(root)
            listed = snapshot["events"][0]["_evidence_status"]
            self.assertEqual([(item["path"], item["status"]) for item in listed], [
                ("missing.txt", "missing"), ("present.txt", "available"),
                ("../outside.txt", "unsafe path")])
            self.assertNotIn("possibly sensitive body", json.dumps(snapshot))
            for name in ('present.txt', 'missing.txt', '../outside.txt'):
                self.assertNotIn(name, unapproved['files'])
            self.assertEqual(read_evidence(root, "present.txt")["text"], "possibly sensitive body")
            self.assertFalse(read_evidence(root, "missing.txt")["ok"])
            self.assertFalse(read_evidence(root, "../outside.txt")["ok"])
            approved = {"present.txt": hashlib.sha256(evidence.read_bytes()).hexdigest(),
                        "missing.txt": "missing", "../outside.txt": "unsafe"}
            exported = export_run(root, approved)["files"]
            self.assertEqual(exported["present.txt"]["text"], "possibly sensitive body")
            self.assertFalse(exported["missing.txt"]["ok"])
            self.assertFalse(exported["../outside.txt"]["ok"])

    def _reader_ui(self, scenario, data=None):
        from test_desktop_ui import RUN_COMMONJS
        node = shutil.which("node")
        self.assertIsNotNone(node, "Node.js is required for dashboard behavior regressions")
        if data is None:
            data = {"root": "fixture-run", "exists": True, "task_count": 1,
                    "state": {"status": "running", "current_task": "one", "completed": []},
                    "summary": {"current": 1, "completion_confirmed": False},
                    "files": [{"path": "log.txt", "status": "available"},
                              {"path": "gone.txt", "status": "missing"},
                              {"path": "../secret.txt", "status": "unsafe path"}]}
        data["controller"] = {"active": False, "uncertain": False, "logs": data["root"],
                              "plan": "fixture.json", "preflight": {"errors": []}}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            html, snapshot = root / "dashboard.html", root / "snapshot.json"
            html.write_text(HTML, encoding="utf-8")
            snapshot.write_text(json.dumps(data), encoding="utf-8")
            fixture = Path(__file__).with_name("desktop_reader_ui.cjs")
            result = subprocess.run([node, "-e", RUN_COMMONJS, str(fixture), str(html),
                                     scenario, str(snapshot)], capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Reader scenario passed: " + scenario, result.stdout)

    def test_browser_render_executes_with_real_log_snapshot_when_node_available(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "state.json").write_text(json.dumps({"status": "running", "completed": [],
                "current_task": "one", "history": [{"task": "one", "attempt": 2,
                "review": {"decision": "REJECTED"}, "feedback": "Fix a real issue"}]}))
            (root / "run-manifest.json").write_text(json.dumps({"task_ids": ["one"]}))
            (root / "log.txt").write_text("raw log evidence")
            (root / "events.jsonl").write_text('{"event":"review_finished"}\nnot-json\n')
            data = read_run(root)
            self.assertIn("Line 2", data["event_errors"][0])
            self.assertIn("Line 2", export_run(root)["event_errors"][0])
            self._reader_ui("snapshot", data)

    def test_missing_empty_and_state_only_legacy(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "logs"
            self.assertFalse(read_run(root)["exists"])
            root.mkdir()
            self.assertTrue(read_run(root)["empty"])
            (root / "state.json").write_text('{"status":"stopped","completed":[]}')
            data = read_run(root)
            self.assertFalse(data["empty"])
            self.assertEqual(data["events"], [])

    def test_legacy_files_are_listed_without_reading_bodies_and_manifest_counts(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "original-answer.txt").write_text("body is not loaded by polling")
            (root / "run-manifest.json").write_text('{"task_ids":["one","two"]}')
            data = read_run(root)
            self.assertEqual(data["task_count"], 2)
            self.assertIn({"label":"File", "path":"original-answer.txt", "status":"available"}, data["files"])
            self.assertNotIn("body is not loaded", json.dumps(data))
            self.assertEqual(read_evidence(root, "original-answer.txt")["text"], "body is not loaded by polling")
            (root / "run-manifest.json").write_text("{bad")
            data = read_run(root)
            self.assertIsNone(data["task_count"])
            self.assertIn("manifest.json is corrupt", data["event_errors"][0])

    def test_corrupt_state_and_event_line_reported(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "state.json").write_text("{")
            (root / "events.jsonl").write_text('{"seq":1}\nnot-json\n')
            data = read_run(root)
            self.assertIn("corrupt", data["state_error"])
            self.assertEqual(len(data["events"]), 1)
            self.assertIn("Line 2", data["event_errors"][0])

    def test_malformed_only_timeline_is_not_reported_as_empty(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "events.jsonl").write_text("not-json\n")
            data = read_run(root)
            self.assertFalse(data["empty"])
            self.assertIn("Line 1", data["event_errors"][0])

    def test_symlinked_standard_logs_cannot_escape_root(self):
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as outside:
            root, elsewhere = Path(td), Path(outside)
            secret = elsewhere / "state.json"
            secret.write_text('{"status":"completed","secret":"do not show"}')
            try:
                (root / "state.json").symlink_to(secret)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            data = read_run(root)
            self.assertIsNone(data["state"])
            self.assertIn("confined", data["state_error"])

    def test_attempt_history_shows_actual_review_and_feedback_fields(self):
        # The current dashboard exports selected evidence instead of rendering
        # the removed task/history tabs. Preserve actual review data end to end.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            history = [{"task": "one", "attempt": 2, "review": {"decision": "REJECTED"},
                        "feedback": "Fix a real issue"}]
            (root / "state.json").write_text(json.dumps({"status": "stopped", "history": history}))
            self.assertEqual(read_run(root)["state"]["history"], history)
            self.assertNotIn("state.json", export_run(root)["files"])
            selected = export_file(root, "state.json")
            self.assertTrue(selected["ok"])
            approved = {"state.json": hashlib.sha256(selected["text"].encode("utf-8")).hexdigest()}
            payload = export_run(root, approved)["files"]["state.json"]
            self.assertTrue(payload["ok"])
            self.assertEqual(json.loads(payload["text"])["history"], history)

    def test_current_task_is_displayed_without_fabricating_completion(self):
        self._reader_ui("current")

    def test_selected_evidence_survives_refresh_and_invalid_links_are_not_clickable(self):
        self._reader_ui("evidence")

    def test_no_corrupted_ui_text_and_no_invalid_fallback_operator(self):
        for bad in ("\u00e2", "\u00c2", "v\u00b7"):
            self.assertNotIn(bad, HTML)
        self._reader_ui("nulls")

    def test_embedded_javascript_parses_when_node_available(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js is optional; no JavaScript runtime found")
        script = HTML.split("<script>", 1)[1].split("</script>", 1)[0]
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "desktop.js"
            path.write_text(script, encoding="utf-8")
            result = subprocess.run([node, "--check", str(path)], capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_evidence_path_confinement_and_cap(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "ok.txt").write_text("safe")
            self.assertEqual(read_evidence(root, "ok.txt")["text"], "safe")
            self.assertFalse(read_evidence(root, "../outside")["ok"])
            self.assertFalse(read_evidence(root, str(root / "ok.txt"))["ok"])
            (root / "large").write_bytes(b"x" * (1024 * 1024 + 1))
            self.assertIn("1 MB", read_evidence(root, "large")["text"])

    def test_payload_rendering_uses_text_content(self):
        self.assertIn("textContent", HTML)
        self.assertNotIn("innerHTML", HTML)
        self.assertNotIn("eval(", HTML)
        self._reader_ui("text")


if __name__ == "__main__":
    unittest.main()
