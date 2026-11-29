"""Local storage checks; no CLI, GUI, network, or model execution."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from auto_coding import batch_storage as storage
from auto_coding import desktop_settings
from auto_coding.desktop_app import Bridge
from auto_coding.desktop_control import DesktopController


class BatchStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.settings = self.root / 'preferences' / 'batch-settings.json'
        self.parent = self.root / 'batches'
        self.batch = storage.BatchStorage(self.settings)

    def create(self, name='Example'):
        return storage.create_batch(self.parent, name)

    def test_startup_does_not_create_and_default_uses_current_user(self):
        self.assertFalse(self.parent.exists())
        self.assertFalse(self.settings.exists())
        self.assertFalse(self.batch.status()['ready'])
        self.assertIn('Save', self.batch.status()['error'])
        self.assertEqual(self.batch.parent.name, 'AutoCoding')
        self.assertTrue(self.batch.parent.is_absolute())
        self.assertEqual(self.batch.status()['status'], 'unselected')
        self.assertNotIn('unavailable', self.batch.status()['error'].lower())

    def test_draft_validation_and_deleted_saved_batch_remain_fail_closed(self):
        controller = DesktopController(self.root / 'controller' / 'runs')
        controller.batch = self.batch
        bridge = Bridge(controller=controller)
        with patch.object(controller, 'job_status', return_value={'active': False, 'uncertain': False}):
            first = bridge.create_batch(str(self.parent), 'first')
            self.assertTrue(first['ok'], first)
            self.assertIsNone(self.batch.selected)
            self.assertTrue(bridge.batch_draft_status(str(self.parent), 'first')['ready'])
            self.assertFalse(bridge.batch_draft_status(str(self.parent), '../invalid')['ready'])
            self.assertTrue(bridge.save_batch(str(self.parent), first['path'])['ok'])
            metadata_path = Path(first['path']) / 'batch.json'
            original = metadata_path.read_bytes()
            metadata_path.unlink()
            self.assertEqual(self.batch.status()['status'], 'unavailable')
            second = bridge.create_batch(str(self.parent), 'second')
            self.assertTrue(second['ok'], second)
            result = bridge.save_batch(str(self.parent), second['path'])
            self.assertFalse(result['ok'], result)
            self.assertEqual(self.batch.selected, Path(first['path']))
            self.assertFalse(self.batch.status()['ready'])
            metadata_path.write_bytes(original)
            self.assertTrue(bridge.save_batch(str(self.parent), second['path'])['ok'])
            self.assertTrue(self.batch.status()['ready'])
            self.assertEqual(storage.BatchStorage(self.settings).selected, Path(second['path']))

    def test_create_save_restart_and_parent_draft_does_not_redirect(self):
        path = self.create()
        self.assertEqual({p.name for p in path.iterdir()}, {*storage.FOLDERS, 'batch.json'})
        self.assertIsNone(self.batch.selected)
        self.batch.save(self.parent, path)
        saved = self.settings.read_bytes()
        restored = storage.BatchStorage(self.settings)
        self.assertTrue(restored.status()['ready'])
        self.assertEqual(restored.selected, path)
        other = self.root / 'other'
        other.mkdir()
        with self.assertRaises(ValueError):
            self.batch.save(other, path)
        self.assertEqual(self.settings.read_bytes(), saved)
        self.assertEqual(self.batch.selected, path)

    def test_collision_preserves_every_existing_file(self):
        path = self.create()
        evidence = path / 'unrelated.log'
        evidence.write_text('keep')
        before = (path / 'batch.json').read_bytes()
        with self.assertRaises(FileExistsError):
            self.create()
        self.assertEqual(evidence.read_text(), 'keep')
        self.assertEqual((path / 'batch.json').read_bytes(), before)

    def test_invalid_windows_names_traversal_and_unsafe_roots(self):
        for name in ('', '.', '..', '../escape', 'x/y', 'x\\y', 'NUL', 'con.txt', 'COM1',
                     'LPT².log', 'CON .txt', 'trailing.', ' trailing', 'trailing ', 'x:y', 'x\x00'):
            with self.subTest(name=repr(name)), self.assertRaises(ValueError):
                self.create(name)
        self.assertFalse(self.parent.exists())
        for path in (Path(self.root.anchor), storage.SOURCE, storage.SOURCE.parent,
                     self.root / '..' / 'escape', Path('relative')):
            with self.subTest(path=path), self.assertRaises(ValueError):
                storage.destination(path)
        target = self.root / 'target'
        target.mkdir()
        for path in (target, target / 'child', self.root):
            with self.assertRaises(ValueError):
                storage.destination(path, (target,))
        (target / '.git').mkdir()
        with self.assertRaises(ValueError):
            storage.destination(target / 'child')

    def test_missing_tampered_and_replaced_folders_relock_restart(self):
        path = self.create()
        self.batch.save(self.parent, path)
        original = (path / 'batch.json').read_text()
        (path / 'batch.json').write_text('{}')
        self.assertFalse(storage.BatchStorage(self.settings).status()['ready'])
        (path / 'batch.json').write_text(original)
        folder = path / '03_Runs'
        folder.rename(path / 'old-runs')
        self.assertFalse(storage.BatchStorage(self.settings).status()['ready'])
        folder.mkdir()
        self.assertFalse(self.batch.status()['ready'])
        with self.assertRaises(ValueError):
            self.batch.save(self.parent, path)

    def test_saved_identity_mismatch_and_missing_selection_are_actionable(self):
        path = self.create()
        self.batch.save(self.parent, path)
        metadata = json.loads((path / 'batch.json').read_text())
        metadata['id'] = '0' * 32
        (path / 'batch.json').write_text(json.dumps(metadata))
        self.assertFalse(storage.BatchStorage(self.settings).status()['ready'])
        path.rename(self.parent / 'moved')
        restored = storage.BatchStorage(self.settings)
        self.assertFalse(restored.status()['ready'])
        self.assertEqual(restored.selected, path)

    def test_tampered_preferences_and_metadata_are_rejected(self):
        path = self.create()
        self.batch.save(self.parent, path)
        original = self.settings.read_text()
        saved = json.loads(original)
        saved['parent'] = str(self.root / 'different-parent')
        self.settings.write_text(json.dumps(saved))
        self.assertFalse(storage.BatchStorage(self.settings).status()['ready'])
        self.settings.write_text('[]')
        self.assertFalse(storage.BatchStorage(self.settings).status()['ready'])
        self.settings.write_text('x' * (desktop_settings.LIMIT + 1))
        self.assertFalse(storage.BatchStorage(self.settings).status()['ready'])
        self.settings.write_text(original)
        metadata = json.loads((path / 'batch.json').read_text())
        metadata['path'] = str(self.root / 'different-batch')
        (path / 'batch.json').write_text(json.dumps(metadata))
        self.assertFalse(storage.BatchStorage(self.settings).status()['ready'])

    def test_incomplete_creation_permission_failure_preserves_partial_evidence(self):
        original = Path.mkdir
        def fail(path, *args, **kwargs):
            if path.name == '02_Audit':
                raise PermissionError('fixture denied')
            return original(path, *args, **kwargs)
        with patch.object(Path, 'mkdir', fail), self.assertRaises(PermissionError):
            self.create()
        path = self.parent / 'Example'
        self.assertTrue((path / '01_Plans').is_dir())
        self.assertFalse((path / 'batch.json').exists())
        with self.assertRaises(OSError):
            storage.validate_batch(path)
        self.assertFalse(self.settings.exists())

    def test_atomic_save_failure_keeps_old_selection_and_no_temp_files(self):
        first, second = self.create('first'), self.create('second')
        self.batch.save(self.parent, first)
        before = self.settings.read_bytes()
        with patch.object(Path, 'replace', side_effect=PermissionError('fixture denied')):
            with self.assertRaises(PermissionError):
                self.batch.save(self.parent, second)
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertEqual(self.batch.selected, first)
        self.assertEqual(list(self.settings.parent.glob('*.tmp')), [])

    def test_settings_collision_does_not_delete_existing_evidence(self):
        path = self.create()
        self.settings.parent.mkdir()
        temporary = self.settings.with_name('batch-settings-collision.tmp')
        temporary.write_text('keep')
        with patch.object(desktop_settings.uuid, 'uuid4', return_value=Mock(hex='collision')):
            with self.assertRaises(FileExistsError):
                self.batch.save(self.parent, path)
        self.assertEqual(temporary.read_text(), 'keep')
        self.assertIsNone(self.batch.selected)

    def test_links_and_reparse_ancestors_are_rejected(self):
        path = self.create()
        alias = self.root / 'alias'
        try:
            alias.symlink_to(self.parent, target_is_directory=True)
        except OSError:
            # Junction/reparse detection is also exercised without OS privileges below.
            pass
        else:
            with self.assertRaises(ValueError):
                storage.validate_batch(alias / path.name)
        original = Path.lstat
        def reparse(part):
            result = original(part)
            if part == self.parent:
                return Mock(st_mode=result.st_mode, st_file_attributes=0x400)
            return result
        with patch.object(Path, 'lstat', reparse), self.assertRaises(ValueError):
            storage.validate_batch(path)

    def test_independent_settings_override_and_controller_restart(self):
        with patch.dict(os.environ, {'AUTOCODING_CONFIG_DIR': str(self.root / 'config')}):
            controller = DesktopController()
            profile_path = controller.settings_path
            self.assertEqual(profile_path.parent, self.root / 'config' / 'AutoCoding')
            self.assertFalse(profile_path.parent.exists())
            first = self.create('first')
            second = self.create('second')
            self.assertTrue(controller.configure_batch('save', parent=self.parent, selected=first)['ok'])
            profile_path.write_text('independent profile evidence')
            self.assertTrue(controller.configure_batch('save', parent=self.parent, selected=second)['ok'])
            self.assertEqual(controller.settings_path, profile_path)
            self.assertEqual(profile_path.read_text(), 'independent profile evidence')
            restored = DesktopController()
            self.assertEqual(restored.runs_dir, second / '03_Runs')
            self.assertTrue(restored.batch_status()['ready'])
            restored.repo = second / 'nested-checkout'
            self.assertFalse(restored.batch_status()['ready'])
            with self.assertRaises(ValueError):
                restored._require_batch()

    def test_dialog_cancellation_failure_and_active_lock_do_not_write(self):
        controller = DesktopController(self.root / 'app' / 'runs')
        dialogs = Mock()
        dialogs.choose.return_value = None
        bridge = Bridge(controller=controller, dialogs=dialogs)
        with patch.object(controller, 'job_status', return_value={'active': False, 'uncertain': False}):
            self.assertTrue(bridge.choose_batch_parent()['cancelled'])
            self.assertTrue(bridge.choose_batch()['cancelled'])
            dialogs.choose.side_effect = OSError('fixture dialog failure')
            self.assertFalse(bridge.choose_batch()['ok'])
        with patch.object(controller, 'job_status', return_value={'active': None, 'uncertain': True}):
            self.assertFalse(bridge.create_batch(str(self.parent), 'blocked')['ok'])
            self.assertFalse(bridge.save_batch(str(self.parent), str(self.parent / 'blocked'))['ok'])
        self.assertFalse(self.parent.exists())
        self.assertFalse(controller.batch.settings.exists())

    def test_import_preserves_bytes_unique_hash_and_rejects_modified_copy(self):
        import hashlib
        path = self.create()
        self.batch.save(self.parent, path)
        source = self.root / 'source.json'
        raw = b'{"tasks": [{"id": "one", "prompt": "Do the task"}]}\r\n'
        source.write_bytes(raw)
        first = storage.import_plan(self.batch, source)
        second = storage.import_plan(self.batch, source)
        self.assertNotEqual(first, second)
        self.assertEqual(first.parent, path / '01_Plans')
        self.assertIn(hashlib.sha256(raw).hexdigest(), first.name)
        source.write_text('{}')
        self.assertEqual(first.read_bytes(), raw)
        storage.verify_imported_plan(first)
        first.write_bytes(raw + b' ')
        with self.assertRaisesRegex(ValueError, 'bytes changed'):
            storage.verify_imported_plan(first)

    def test_default_controller_restart_discovers_prior_batches_and_fails_closed(self):
        with patch.dict(os.environ, {'AUTOCODING_CONFIG_DIR': str(self.root / 'config')}):
            controller = DesktopController()
            first, second = self.create('first'), self.create('second')
            for batch in (first, second):
                self.assertTrue(controller.configure_batch('save', parent=self.parent, selected=batch)['ok'])
            old = first / '03_Runs' / 'Run_prior'
            old.mkdir()
            repo = self.root / 'repo'
            repo.mkdir()
            (old / 'desktop-run.json').write_text(json.dumps({'repo': str(repo), 'status': 'running'}))
            restarted = DesktopController()
            restarted.repo = repo
            self.assertEqual(restarted.runs_dir, second / '03_Runs')
            self.assertIn(old, restarted._run_directories())
            self.assertTrue(restarted.checkout_busy(repo))
            self.assertTrue(restarted._other_active_run())
            restarted.locations.settings.write_text('{}')
            self.assertTrue(restarted.checkout_busy(repo))
            self.assertTrue(restarted._other_active_run())

if __name__ == '__main__':
    unittest.main()
