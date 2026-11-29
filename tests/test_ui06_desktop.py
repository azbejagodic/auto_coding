"""Behavioral repository UI and preference checks, using no external services."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from auto_coding.desktop_app import HTML, Bridge
from auto_coding.desktop_control import DesktopController
from test_desktop_ui import RUN_COMMONJS


class RepositoryDOMTests(unittest.TestCase):
    def run_scenario(self, scenario):
        node = shutil.which('node')
        self.assertIsNotNone(node, 'Node.js is required for behavioral UI tests')
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / 'dashboard.js'
            markup = Path(directory) / 'dashboard.html'
            script.write_text(HTML.split('<script>', 1)[1].split('</script>', 1)[0], encoding='utf-8')
            markup.write_text(HTML, encoding='utf-8')
            result = subprocess.run([node, '-e', RUN_COMMONJS,
                str(Path(__file__).with_name('desktop_ui_harness.cjs')), str(script), str(markup), scenario],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('scenario passed: ' + scenario, result.stdout)

    def test_authenticated_repository_discovery_and_exact_refs(self):
        self.run_scenario('discovery')

    def test_unpublished_local_base_and_custom_branch(self):
        self.run_scenario('local-base')

    def test_remote_base_and_custom_branch(self):
        self.run_scenario('remote-base')

    def test_existing_remote_branch_and_approval_invalidation(self):
        self.run_scenario('existing')

    def test_cancel_collision_offline_and_local_only(self):
        self.run_scenario('cancel-collision-offline')

    def test_all_repository_controls_lock_and_reject_actions(self):
        self.run_scenario('locked')

    def test_optional_publication_saves_preference_without_push(self):
        self.run_scenario('opt-in')

    def test_readable_catalog_labels_preserve_exact_ids(self):
        self.run_scenario('desktop-model-labels')

    def test_audit_reasoning_save_and_reopen(self):
        self.run_scenario('desktop-reasoning-reopen')

    def test_incompatible_and_future_efforts_need_explicit_selection(self):
        self.run_scenario('desktop-incompatible-effort')

    def test_stale_models_and_discovery_failure_never_substitute(self):
        self.run_scenario('desktop-missing-models')

    def test_duplicate_names_are_actionable_and_rendered_as_text(self):
        self.run_scenario('desktop-duplicate-safe-text')

    def test_batch_create_save_poll_tabs_and_reopen(self):
        self.run_scenario('desktop-batch-lifecycle')

    def test_batch_operation_errors_and_drafts_are_independent_of_models(self):
        self.run_scenario('desktop-batch-errors')

    def test_blockers_persist_and_success_expires_without_duplicates(self):
        self.run_scenario('desktop-warning-lifetime')

    def test_repair_stage_transitions_keep_original_counter_and_clock(self):
        self.run_scenario('desktop-stages-counters')


class PublicationPreferenceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.runs = Path(self.directory.name) / 'runs'
        self.controller = DesktopController(self.runs)
        self.bridge = Bridge(controller=self.controller)

    def test_saved_preference_survives_reopen_but_never_grants_consent(self):
        self.assertFalse(self.controller.publication_preference())
        self.assertTrue(self.bridge.save_publication_preference(True)['ok'])
        reopened = DesktopController(self.runs)
        self.assertTrue(reopened.publication_preference())
        self.assertIsNone(reopened._publication_consent)
        self.assertTrue(self.bridge.save_publication_preference(False)['ok'])
        self.assertFalse(DesktopController(self.runs).publication_preference())

    def test_locked_invalid_and_in_checkout_settings_are_rejected(self):
        for status in ({'active': True}, {'active': None, 'uncertain': True}):
            with patch.object(self.controller, 'job_status', return_value=status):
                self.assertFalse(self.bridge.save_publication_preference(True)['ok'])
        self.assertFalse(self.bridge.save_publication_preference('true')['ok'])
        self.controller.repo = Path(self.directory.name)
        self.assertFalse(self.bridge.save_publication_preference(True)['ok'])
        self.assertFalse(self.controller.publication_preference())
        self.assertFalse(self.controller.settings_path.with_name('publication-preference.json').exists())
