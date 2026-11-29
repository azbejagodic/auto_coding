"""Diagnostic ZIP policy and publication checks, using local synthetic evidence."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from auto_coding import diagnostic_export as export
from auto_coding.batch_storage import create_batch
from auto_coding.desktop_app import Bridge
from test_desktop_bridge import FakeController


class DiagnosticExportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.batch = create_batch(self.root / 'batches', 'Original')
        self.logs = self.batch / '03_Runs' / 'Run_example'
        self.logs.mkdir()
        self.write('state.json', dict(run_id='example', status='stopped', pending_checkpoint={'head': 'abc'}))
        self.write('run-manifest.json', dict(run_id='example', task_ids=['one']))
        self.write('events.jsonl', '')
        self.write('metrics.json', dict(retries=2))

    def write(self, name, value, root=None):
        path = (root or self.logs) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value) if not isinstance(value, str) else value, encoding='utf-8')
        return path

    def unpack(self, path):
        with zipfile.ZipFile(path) as archive:
            self.assertIsNone(archive.testzip())
            names = archive.namelist()
            self.assertEqual(len(names), len(set(names)))
            bodies = {name: archive.read(name) for name in names}
        manifest = json.loads(bodies['manifest.json'])
        records = {item['path']: item for item in manifest['files']}
        self.assertEqual({name for name in bodies if name != 'manifest.json'},
                         {'evidence/' + name for name, item in records.items() if item['status'] == 'included'})
        for name, item in records.items():
            if item['status'] == 'included':
                data = bodies['evidence/' + name]
                self.assertEqual(len(data), item['exported_bytes'])
                self.assertEqual(hashlib.sha256(data).hexdigest(), item['exported_sha256'])
        return manifest, records, bodies

    def no_publication(self):
        self.assertEqual(list((self.batch / '04_Exports').iterdir()), [])

    def test_full_correction_retest_and_publication_export_chain(self):
        chain = [
            ('correction/session.json', {'status': 'approved', 'rewrites': 1}),
            ('correction/revision-001.json', {'parent_sha256': 'a' * 64}),
            ('correction/call-001/audit-report.json', {'decision': 'APPROVE'}),
            ('sandbox-correction-01-reservation.json', {'number': 1, 'task': {'prompt': 'PRIVATE_PROMPT'}}),
            ('sandbox-correction-01-state.json', {'status': 'stopped'}),
            ('sandbox-correction-01-checkpoint.json', {'commit': 'b' * 40}),
            ('sandbox-verification-' + 'b' * 40 + '-attempt-1.json', {'attempt': 1}),
            ('final-verification-0002-test-1.txt', 'Retest passed'),
        ]
        for name, value in chain:
            self.write(name, value)
        self.write('state.json', {'run_id': 'example', 'status': 'stopped', 'publication': {
            'outcome': 'pending', 'commit': 'b' * 40, 'error_code': 'offline'}})
        self.write('publication-authorization.json', {'authorization': 'PRIVATE_AUTH'})
        manifest, records, bodies = self.unpack(export.export_diagnostics(self.logs, 'run'))
        self.assertEqual(manifest['batch_id'], json.loads((self.batch / 'batch.json').read_text())['id'])
        for name, _ in chain:
            self.assertEqual(records[name]['status'], 'included', name)
        self.assertEqual(records['publication-authorization.json']['status'], 'excluded')
        self.assertNotIn(b'PRIVATE_PROMPT', b''.join(bodies.values()))
        self.assertNotIn(b'PRIVATE_AUTH', b''.join(bodies.values()))
        self.assertEqual(json.loads(bodies['evidence/state.json'])['publication']['error_code'], 'offline')
        self.assertEqual(json.loads((self.logs / chain[3][0]).read_text())['task']['prompt'], 'PRIVATE_PROMPT')

    def test_run_zip_includes_bound_correction_from_its_original_batch_only(self):
        audit = self.batch / '02_Audit' / 'Audit_original'
        call = audit / 'correction' / 'call-002'
        call.mkdir(parents=True)
        self.write('desktop-audit.json', {'identity': {'plan_sha256': 'a' * 64}}, audit)
        self.write('correction/session.json', {'status': 'approved'}, audit)
        self.write('correction/revision-001.json', {'sha256': 'b' * 64}, audit)
        self.write('audit-report.json', {'decision': 'APPROVE'}, call)
        binding = {'directory': str(call), 'evidence_sha256': 'c' * 64}
        for name in ('state.json', 'run-manifest.json'):
            self.write(name, {'run_id': 'example', 'status': 'stopped', 'plan_audit': binding})
        _, records, bodies = self.unpack(export.export_diagnostics(self.logs, 'run'))
        self.assertEqual(records['authorized-audit/correction/session.json']['status'], 'included')
        self.assertEqual(records['authorized-audit/correction/call-002/audit-report.json']['status'], 'included')
        self.assertIn('evidence/authorized-audit/correction/revision-001.json', bodies)
        other = create_batch(self.root / 'batches', 'Other')
        foreign = other / '02_Audit' / 'Audit_foreign' / 'audit'
        foreign.mkdir(parents=True)
        self.write('audit-report.json', {'message': 'FOREIGN_EVIDENCE'}, foreign)
        for name in ('state.json', 'run-manifest.json'):
            self.write(name, {'run_id': 'example', 'status': 'stopped', 'plan_audit': {'directory': str(foreign)}})
        _, records, bodies = self.unpack(export.export_diagnostics(self.logs, 'run'))
        self.assertEqual(records['authorized-audit']['status'], 'excluded')
        self.assertNotIn(b'FOREIGN_EVIDENCE', b''.join(bodies.values()))

    def test_complete_stopped_failed_active_and_historical_snapshots(self):
        for status, active in [('completed', False), ('stopped', False), ('failed', False), ('running', True)]:
            with self.subTest(status=status):
                self.write('state.json', dict(run_id='example', status=status, retries=2,
                    cleanup={'confirmed': False}, pending_checkpoint={'head': 'abc'},
                    final_verification_result={'tests': [{'output': 'final-verification-0001-test-1.txt'}]}))
                self.write('one-01-a-answer.txt', 'Implementation evidence')
                self.write('one-01-b-verdict.json', dict(decision='REJECTED'))
                self.write('one-02-b-verdict.json', dict(decision='APPROVED'))
                self.write('one-01-test-1.txt', 'Failed tests\n' + 'full output\n' * 110000)
                self.write('final-verification-0001-test-1.txt', 'Ran 2 tests\nOK')
                path = export.export_diagnostics(self.logs, 'run', active=active)
                self.assertEqual(path.parent, self.batch / '04_Exports')
                self.assertRegex(path.name, r'^Run_Diagnostics_[0-9a-f]{32}\.zip$')
                manifest, records, bodies = self.unpack(path)
                self.assertEqual(manifest['partial_snapshot'], active)
                self.assertEqual(bodies['evidence/one-01-test-1.txt'], (self.logs / 'one-01-test-1.txt').read_bytes())
                self.assertEqual(json.loads(bodies['evidence/state.json'])['pending_checkpoint'], {'head': 'abc'})
                self.assertEqual(records['plan']['status'], 'missing')

    def test_audit_plan_configuration_nested_results_and_failure_diagnostics(self):
        audit = self.batch / '02_Audit' / 'Audit_example'
        audit.mkdir()
        raw = b'{"tasks": [{"id": "one", "title": "Do work"}]}'
        digest = hashlib.sha256(raw).hexdigest()
        plan = self.batch / '01_Plans' / ('Plan_' + 'a' * 32 + '_' + digest + '.json')
        plan.write_bytes(raw)
        self.write('desktop-audit.json', dict(identity={'plan_sha256': digest}, configuration={'model': 'audit'}), audit)
        self.write('desktop-run.json', dict(status='stopped'), audit)
        self.write('audit/audit-evidence.json', dict(identity={'plan_sha256': digest}, configuration={'model': 'audit'}), audit)
        self.write('audit/audit-report.json', dict(decision='REVISE'), audit)
        self.write('audit/audit-output.txt', 'Failed execution password=DO_NOT_EXPORT', audit)
        path = export.export_diagnostics(audit, 'audit')
        manifest, records, bodies = self.unpack(path)
        self.assertRegex(path.name, '^Audit_Diagnostics_')
        self.assertEqual(records['plan/' + plan.name]['source_sha256'], digest)
        self.assertIn('snapshot_utc', manifest)
        self.assertEqual(plan.read_bytes(), raw)
        self.assertNotIn(b'DO_NOT_EXPORT', b''.join(bodies.values()))
        self.assertIn('evidence/audit/audit-report.json', bodies)
        (audit / 'audit/audit-report.json').unlink()
        _, records, _ = self.unpack(export.export_diagnostics(audit, 'audit'))
        self.assertEqual(records['audit/audit-report.json']['status'], 'missing')

    def test_redaction_allowlist_receipts_and_no_source_mutation(self):
        original = {'token': 'TOKEN_VALUE', 'nested': {'api-key': 'API_VALUE'},
                    'environment': {'ANY_NAME': 'ENV_VALUE'}, 'system_prompt': 'RESTRICTED_PROMPT',
                    'inputMappings': ['SECRET_MAPPING'], 'message': 'https://user:pass@example.com sk-testcredential'}
        state = self.write('state.json', dict(status='stopped', **original))
        before = state.read_bytes()
        text = ('password=TEXT_VALUE\nAuthorization: Bearer BEARER_VALUE\n'
                'password="FIRST_LINE\nSECOND_LINE"\n'
                '-----BEGIN RSA PRIVATE KEY-----\nPRIVATE_VALUE\n-----END RSA PRIVATE KEY-----')
        self.write('one-01-a-answer.txt', text)
        self.write('metrics.json', {'input_tokens': 123, 'output_tokens': 45, 'access_token': 'TOKEN_VALUE'})
        self.write('test-environment-one-01-1.json', {'cleanup': False, 'environment': {'secret': 'ENV_VALUE'}})
        for name in ('auth.json', 'one-01-a-prompt.txt', 'one-01-a-events.jsonl', 'arbitrary.txt', 'source.zip'):
            self.write(name, 'EXCLUDED_BODY')
        receipt = 'windows-sandbox-' + 'a' * 32
        self.write(receipt + '/summary.json', {'cleanupVerified': True, **original})
        self.write(receipt + '/results/session-suite-1.stdout.log', 'Ran 2 tests\nOK')
        self.write(receipt + '/input/baseline.zip', 'EXCLUDED_BODY')
        self.write(receipt + '/request.json', {'environment': 'EXCLUDED_BODY'})
        _, records, bodies = self.unpack(export.export_diagnostics(self.logs, 'run'))
        combined = b''.join(bodies.values())
        for secret in ('TOKEN_VALUE', 'API_VALUE', 'ENV_VALUE', 'RESTRICTED_PROMPT', 'SECRET_MAPPING',
                       'TEXT_VALUE', 'FIRST_LINE', 'SECOND_LINE', 'BEARER_VALUE', 'PRIVATE_VALUE',
                       'sk-testcredential', 'user:pass', 'EXCLUDED_BODY'):
            self.assertNotIn(secret.encode(), combined)
        self.assertEqual(records[receipt + '/input']['status'], 'excluded')
        self.assertIn('evidence/' + receipt + '/summary.json', bodies)
        self.assertEqual(json.loads(bodies['evidence/metrics.json'])['input_tokens'], 123)
        self.assertIn('evidence/test-environment-one-01-1.json', bodies)
        self.assertEqual(state.read_bytes(), before)

    def test_explicit_event_references_discovered_without_manual_selection(self):
        self.write('legacy-test.txt', 'Historical test evidence')
        self.write('events.jsonl', json.dumps(dict(event='test_finished', evidence={'output': 'legacy-test.txt',
            'missing': 'old-missing.txt', 'prompt': 'one-01-a-prompt.txt'})))
        _, records, bodies = self.unpack(export.export_diagnostics(self.logs, 'run'))
        self.assertEqual(bodies['evidence/legacy-test.txt'], b'Historical test evidence')
        self.assertEqual(records['old-missing.txt']['status'], 'missing')
        self.assertEqual(records['one-01-a-prompt.txt']['status'], 'excluded')

    def test_malformed_binary_oversize_and_total_budget_have_explicit_omissions(self):
        self.write('metrics.json', '{malformed')
        (self.logs / 'one-01-a-answer.txt').write_bytes(b'\x00\xffBINARY')
        self.write('one-01-test-1.txt', 'x' * 4096)
        with patch.object(export, 'MAX_FILE', 1024):
            _, records, _ = self.unpack(export.export_diagnostics(self.logs, 'run'))
        self.assertEqual(records['metrics.json']['status'], 'excluded')
        self.assertEqual(records['one-01-a-answer.txt']['status'], 'excluded')
        self.assertEqual(records['one-01-test-1.txt']['status'], 'truncated')
        with patch.object(export, 'MAX_INPUT', 0):
            _, records, bodies = self.unpack(export.export_diagnostics(self.logs, 'run'))
        self.assertEqual(records['state.json']['status'], 'truncated')
        self.assertNotIn('evidence/state.json', bodies)

    def test_collision_and_publication_failure_preserve_existing_exports(self):
        fixed = SimpleNamespace(hex='a' * 32)
        with patch.object(export.uuid, 'uuid4', return_value=fixed):
            path = export.export_diagnostics(self.logs, 'run')
            before = path.read_bytes()
            with self.assertRaisesRegex(ValueError, 'collision'):
                export.export_diagnostics(self.logs, 'run')
        self.assertEqual(path.read_bytes(), before)
        with patch.object(export.os, 'link', side_effect=PermissionError('denied')):
            with self.assertRaises(PermissionError):
                export.export_diagnostics(self.logs, 'run')
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_temporary_collision_never_deletes_existing_file(self):
        fixed = SimpleNamespace(hex='b' * 32)
        temporary = self.batch / '04_Exports' / ('.diagnostics-' + fixed.hex + '.tmp')
        temporary.write_bytes(b'Existing unfinished export')
        with patch.object(export.uuid, 'uuid4', return_value=fixed):
            with self.assertRaises(FileExistsError):
                export.export_diagnostics(self.logs, 'run')
        self.assertEqual(temporary.read_bytes(), b'Existing unfinished export')

    def test_strict_json_depth_and_memory_limits_are_reported(self):
        for text in ('{"token":"one","token":"two"}', '{"value":NaN}', '{"value":1e999}',
                     '[' * 70 + '0' + ']' * 70):
            with self.subTest(text=text):
                self.write('metrics.json', text)
                _, records, _ = self.unpack(export.export_diagnostics(self.logs, 'run'))
                self.assertEqual(records['metrics.json']['status'], 'excluded')
        self.write('metrics.json', {'nested': [1, 2, 3]})
        with patch.object(export, 'MAX_JSON_NODES', 1):
            _, records, _ = self.unpack(export.export_diagnostics(self.logs, 'run'))
        self.assertEqual(records['metrics.json']['status'], 'excluded')

    def test_descriptor_swap_and_directory_replacement_abort_publication(self):
        outside = self.root / 'outside.txt'
        outside.write_text('Must never be archived')
        original_open = export.os.open
        def swapped(path, flags, *args, **kwargs):
            return original_open(outside if Path(path).name == 'state.json' else path, flags, *args, **kwargs)
        with patch.object(export.os, 'open', side_effect=swapped):
            with self.assertRaisesRegex(ValueError, 'identity changed while opening'):
                export.export_diagnostics(self.logs, 'run')
        self.no_publication()
        original_sync = export.os.fsync
        def moved(descriptor):
            original_sync(descriptor)
            self.logs.rename(self.logs.with_name('moved'))
            self.logs.mkdir()
        with patch.object(export.os, 'fsync', side_effect=moved):
            with self.assertRaisesRegex(ValueError, 'root identity changed'):
                export.export_diagnostics(self.logs, 'run')
        self.no_publication()

    def test_batch_metadata_cannot_reauthorize_replaced_export_directory(self):
        regular = export._regular
        def replaced(path):
            result = regular(path)
            if not path.name.startswith('.diagnostics-'):
                return result
            # Replace after the temporary stream closes (Windows denies moving
            # the directory while the stream is open).
            target = self.batch / '04_Exports'
            target.rename(self.batch / 'moved-exports')
            target.mkdir()
            metadata = json.loads((self.batch / 'batch.json').read_text())
            info = target.stat()
            metadata['directories']['04_Exports'] = [info.st_dev, info.st_ino]
            (self.batch / 'batch.json').write_text(json.dumps(metadata))
            return result
        with patch.object(export, '_regular', side_effect=replaced):
            with self.assertRaisesRegex(ValueError, 'metadata identity changed'):
                export.export_diagnostics(self.logs, 'run')
        self.assertFalse(list((self.batch / '04_Exports').glob('*.zip')))
        self.assertFalse(list((self.batch / 'moved-exports').glob('*.zip')))

    def test_file_count_time_output_limits_fail_without_zip(self):
        for name, limit in [('MAX_FILES', 1), ('MAX_SECONDS', -1), ('MAX_OUTPUT', 1)]:
            with self.subTest(limit=name), patch.object(export, name, limit):
                with self.assertRaises(ValueError):
                    export.export_diagnostics(self.logs, 'run')
                self.no_publication()

    def test_links_reparse_and_hardlinks_fail_closed(self):
        path = self.logs / 'state.json'
        original = export.safe_path
        def reparse(candidate):
            if Path(candidate) == path:
                raise ValueError('Links and reparse points are not permitted.')
            return original(candidate)
        with patch.object(export, 'safe_path', side_effect=reparse):
            with self.assertRaisesRegex(ValueError, 'reparse'):
                export.export_diagnostics(self.logs, 'run')
        self.no_publication()
        other = self.logs / 'one-01-test-1.txt'
        os.link(path, other)
        with self.assertRaisesRegex(ValueError, 'nonregular'):
            export.export_diagnostics(self.logs, 'run')
        other.unlink()
        self.no_publication()
        try:
            other.symlink_to(path)
        except OSError:
            return  # Reparse denial above remains deterministic on Windows.
        with self.assertRaises(ValueError):
            export.export_diagnostics(self.logs, 'run')
        self.no_publication()

    def test_changed_during_read_is_omitted_and_late_changes_abort(self):
        regular = export._regular
        calls = 0
        def changed(path):
            nonlocal calls
            result = regular(path)
            if path.name == 'state.json':
                calls += 1
                if calls == 2:
                    return (*result[:-1], result[-1] + 1)
            return result
        with patch.object(export, '_regular', side_effect=changed):
            _, records, bodies = self.unpack(export.export_diagnostics(self.logs, 'run'))
        self.assertEqual(records['state.json']['status'], 'changed')
        self.assertNotIn('evidence/state.json', bodies)
        for path in (self.batch / '04_Exports').iterdir():
            path.unlink()
        calls = 0
        def late(path):
            nonlocal calls
            result = regular(path)
            if path.name == 'state.json':
                calls += 1
                if calls >= 3:
                    return (*result[:-1], result[-1] + 1)
            return result
        with patch.object(export, '_regular', side_effect=late):
            with self.assertRaisesRegex(ValueError, 'changed before publication'):
                export.export_diagnostics(self.logs, 'run')
        self.no_publication()

    def test_identity_traversal_conflicts_and_edited_plan_fail_closed(self):
        self.write('run-manifest.json', {'run_id': 'different'})
        with self.assertRaisesRegex(ValueError, 'identities'):
            export.export_diagnostics(self.logs, 'run')
        self.no_publication()
        self.write('run-manifest.json', {'run_id': 'example'})
        self.write('events.jsonl', json.dumps({'evidence': {'output': '../outside.txt'}}))
        with self.assertRaises(ValueError):
            export.export_diagnostics(self.logs, 'run')
        self.no_publication()
        self.write('events.jsonl', '')
        digest = 'a' * 64
        self.write('state.json', {'plan_sha256': digest})
        plan = self.batch / '01_Plans' / ('Plan_' + 'a' * 32 + '_' + digest + '.txt')
        plan.write_text('edited plan')
        with self.assertRaisesRegex(ValueError, 'plan identity changed'):
            export.export_diagnostics(self.logs, 'run')
        self.no_publication()
        # An apparent batch with replaced directories must never fall back to Save As.
        (self.batch / '04_Exports').rename(self.batch / 'old-exports')
        (self.batch / '04_Exports').mkdir()
        with self.assertRaisesRegex(ValueError, 'replaced'):
            export.export_diagnostics(self.logs, 'run')

    def test_bridge_one_click_historical_origin_no_dialog_and_visible_errors(self):
        other = create_batch(self.root / 'batches', 'Future')
        controller = FakeController()
        controller.batch = SimpleNamespace(selected=other)
        controller.logs = self.logs
        bridge = Bridge(controller=controller)
        bridge._root = self.logs
        result = bridge.download_logs()
        self.assertTrue(result['ok'], result)
        self.assertEqual(Path(result['path']).parent, self.batch / '04_Exports')
        self.unpack(Path(result['path']))
        with patch.object(export.os, 'link', side_effect=PermissionError('fixture export denied')):
            result = bridge.download_logs()
        self.assertFalse(result['ok'])
        self.assertIn('denied', result['error'])
        audit = self.batch / '02_Audit' / 'Audit_failed'
        audit.mkdir()
        self.write('runner-output.txt', 'Audit child failed', audit)
        bridge._root = audit
        result = bridge.download_audit()
        self.assertTrue(result['ok'], result)
        _, records, _ = self.unpack(Path(result['path']))
        self.assertEqual(records['audit-report.json']['status'], 'missing')
        controller.start.assert_not_called()
        controller.resume.assert_not_called()

    def test_legacy_named_storage_preserves_save_as_without_relocation(self):
        from unittest.mock import Mock
        legacy = self.root / 'legacy' / '03_Runs' / 'run-cli'
        legacy.mkdir(parents=True)
        self.write('state.json', {'status': 'stopped'}, legacy)
        self.assertIsNone(export.originating_batch(legacy))
        controller = FakeController()
        controller.logs = legacy
        destination = self.root / 'legacy-export.json'
        dialogs = Mock()
        dialogs.save.return_value = str(destination)
        bridge = Bridge(controller=controller, dialogs=dialogs)
        bridge._root = legacy
        self.assertTrue(bridge.download_logs()['ok'])
        self.assertEqual(json.loads(destination.read_text())['state']['status'], 'stopped')
        dialogs.save.assert_called_once()
        self.assertFalse((legacy.parent.parent / '04_Exports').exists())
        old_audit = self.root / 'legacy-audit' / '02_Audit' / 'run-old'
        self.write('audit/audit-evidence.json', {}, old_audit)
        bridge._root = old_audit
        self.assertEqual(bridge._audit_export_root(), old_audit / 'audit')
        # Losing the metadata of a real batch never silently changes workflows.
        (self.batch / 'batch.json').unlink()
        with self.assertRaises(FileNotFoundError):
            export.originating_batch(self.logs)


if __name__ == '__main__':
    unittest.main()
