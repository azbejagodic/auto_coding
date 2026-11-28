"""Configuration/capability regression checks. No CLI, network or model calls."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from auto_coding import model_catalog, simple_run
from auto_coding.desktop_control import DesktopController
from auto_coding.desktop_app import Bridge
from auto_coding.run_launcher import LaunchState, launch_runner


def catalog_fixture():
    return [dict(model=name, displayName=name, efforts=['low', 'medium', 'high'], default='medium')
            for name in ('fixture-model', 'fixture-auditor', 'fixture-a', 'fixture-b')]


def configure_fixture(controller, audit='fixture-auditor'):
    """Represent previously applied settings without IO in legacy safety fixtures."""
    controller.catalog = catalog_fixture()
    controller.catalog_error = None
    controller.configuration = dict(model_audit=audit, effort_audit='high', model_a='fixture-a', model_b='fixture-b',
                                    effort_a='medium', effort_b='high', attempts=3, goal='')
    controller._configuration_identity = controller.configuration_identity()
    return dict(controller.configuration)


class CatalogTests(unittest.TestCase):
    def item(self, name, efforts=('low', 'high'), default='high'):
        return dict(model=name, displayName='Display ' + name,
                    supportedReasoningEfforts=[{'reasoningEffort': e} for e in efforts],
                    defaultReasoningEffort=default)

    def test_authenticated_catalog_pages_preserve_real_ids_efforts_and_defaults(self):
        request = Mock(side_effect=[{'account': {'type': 'chatgpt'}},
            {'data': [self.item('real-a')], 'nextCursor': 'page2'},
            {'data': [self.item('real-b', ('minimal', 'xhigh'), 'minimal')], 'nextCursor': None}])
        models = model_catalog.collect_models(request)
        self.assertEqual([m['model'] for m in models], ['real-a', 'real-b'])
        self.assertEqual(models[1]['efforts'], ['minimal', 'xhigh'])
        self.assertEqual(models[1]['default'], 'minimal')
        self.assertEqual(request.call_args.args[0]['params']['cursor'], 'page2')

    def test_failed_unauthenticated_malformed_and_incomplete_catalogs(self):
        responses = [
            [{'account': None}],
            [{'account': {} }],
            [{'account': {'type': 'apiKey'}}, {'data': []}],
            [{'account': {'type': 'chatgpt'}}, {'data': [self.item('bad id')]}],
            [{'account': {'type': 'chatgpt'}}, {'data': [self.item('ok', default='unsupported')]}],
            [{'account': {'type': 'chatgpt'}}, {'data': [self.item('a')], 'nextCursor': 'loop'},
             {'data': [self.item('b')], 'nextCursor': 'loop'}]]
        for response in responses:
            with self.subTest(response=response), self.assertRaises(ValueError):
                model_catalog.collect_models(Mock(side_effect=response))
        with self.assertRaises(OSError):
            model_catalog.collect_models(Mock(side_effect=OSError('RPC unavailable')))

    def test_missing_cli_and_rpc_failure_never_provide_custom_fallback(self):
        with patch.object(model_catalog.shutil, 'which', return_value=None), \
                patch.object(model_catalog, 'bounded_run') as run:
            with self.assertRaisesRegex(ValueError, 'Install and authenticate'):
                model_catalog.load_catalog(Path('.'))
            run.assert_not_called()
        with patch.object(model_catalog.shutil, 'which', return_value='codex'), \
                patch.object(model_catalog, 'bounded_run', return_value=Mock(returncode=1)):
            with self.assertRaisesRegex(ValueError, 'sign-in'):
                model_catalog.load_catalog(Path('.'))

    def test_catalog_transport_is_bounded_trusted_and_does_not_request_a_model_call(self):
        models = catalog_fixture()
        with patch.object(model_catalog.shutil, 'which', return_value='codex'), \
                patch.object(model_catalog, 'bounded_run', return_value=Mock(
                    returncode=0, stdout=json.dumps(models))) as run:
            self.assertEqual(model_catalog.load_catalog(Path('target with spaces')), models)
        command = run.call_args.args[0]
        self.assertEqual(command[1:3], ['-B', '-c'])
        self.assertIn('collect_models(request)', command[3])
        self.assertNotIn('thread/start', command[3])
        self.assertEqual(json.loads(command[4])[0], ['codex', 'app-server', '--strict-config'])
        self.assertEqual(run.call_args.kwargs['timeout'], 40)
        self.assertEqual(run.call_args.kwargs['env']['PYTHONPATH'], run.call_args.kwargs['cwd'])

    def test_audit_effort_capability_and_unsupported_efforts_ids_are_rejected(self):
        profile = dict(model_audit='fixture-auditor', model_a='fixture-a', model_b='fixture-b',
                       effort_a='medium', effort_b='high', attempts=3, goal='')
        for key, value in [('effort_a', 'xhigh'), ('model_b', 'imagined'), ('model_a', []), ('attempts', True),
                           ('attempts', 11), ('audit_reasoning', 'low')]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                model_catalog.validate_profile(dict(profile, **{key: value}), catalog_fixture())
        models = catalog_fixture()
        models[1]['efforts'] = ['low']
        self.assertEqual(model_catalog.validate_profile(dict(profile, effort_audit='low'), models)['effort_audit'], 'low')
        with self.assertRaises(ValueError):
            model_catalog.validate_profile(profile, models)


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / 'target'
        self.repo.mkdir()
        self.plan = self.root / 'plan.json'
        self.plan.write_text(json.dumps({'tasks': [{'id': 'one', 'prompt': 'Implement one'}]}))
        self.controller = DesktopController(self.root / 'app' / 'runs')
        self.controller.repo, self.controller.plan = self.repo, self.plan
        self.check = {'branch': 'feature/ui', 'clean': True, 'errors': []}
        self.enterContext(patch.object(self.controller, 'preflight', side_effect=lambda: dict(self.check)))
        self.enterContext(patch.object(self.controller, 'job_status', return_value={'active': False, 'uncertain': False}))
        self.catalog = self.enterContext(patch('auto_coding.desktop_control.load_catalog', return_value=catalog_fixture()))
        self.profile = configure_fixture(self.controller)
        self.controller.configuration = None
        self.bridge = Bridge(controller=self.controller, dialogs=Mock())

    def test_implicit_high_migrates_explicitly_then_nonhigh_profile_survives_restart(self):
        legacy = {key: value for key, value in self.profile.items() if key != 'effort_audit'}
        self.assertTrue(self.controller.apply_configuration(legacy)['ok'])
        self.assertEqual(json.loads(self.controller.settings_path.read_text())['profile']['effort_audit'], 'high')
        selected = dict(self.profile, effort_audit='medium')
        self.assertTrue(self.controller.apply_configuration(selected)['ok'])
        reopened = DesktopController(self.controller.runs_dir)
        reopened.repo, reopened.plan = self.repo, self.plan
        with patch.object(reopened, 'preflight', return_value=self.check):
            reopened.refresh_models()
            reopened.load_configuration()
        self.assertEqual(reopened.configuration['effort_audit'], 'medium')
        self.assertEqual(reopened.model_preferences['effort_audit'], 'medium')

    def test_startup_discovery_is_async_without_refresh_or_live_coding(self):
        entered, release = threading.Event(), threading.Event()
        def discover(repo):
            entered.set()
            if not release.wait(3):
                raise AssertionError('Discovery was not released')
            return catalog_fixture()
        self.catalog.side_effect = discover
        self.controller.catalog = []
        self.controller.repo = None  # Fresh desktop, no selected batch, repo or plan.
        with patch('auto_coding.desktop_control.launch_runner') as launch:
            try:
                self.assertTrue(self.bridge.discover_models()['pending'])
                self.assertFalse(self.controller._discovery_thread.daemon)
                self.assertTrue(entered.wait(2))
                self.assertTrue(self.bridge.discover_models()['pending'])
                self.assertEqual(self.catalog.call_count, 1)
                self.assertEqual(self.controller.catalog, [])
            finally:
                release.set()
                self.controller._discovery_thread.join(3)
            self.assertFalse(self.controller._discovery_thread.is_alive())
            self.assertEqual(self.controller.catalog, catalog_fixture())
            launch.assert_not_called()

    def test_startup_error_and_invalid_catalog_never_restore_fallback(self):
        for response in (ValueError('Sign in'), [], [{'model': 'bad'}]):
            with self.subTest(response=response):
                self.catalog.side_effect = response if isinstance(response, Exception) else None
                self.catalog.return_value = response
                self.assertTrue(self.bridge.discover_models()['ok'])
                self.controller._discovery_thread.join(3)
                self.assertEqual(self.controller.catalog, [])
                self.assertTrue(self.controller.catalog_error)
                self.assertFalse(self.controller.configuration_status()['ready'])

    def test_separate_model_save_without_plan_batch_or_authorization(self):
        preferences = model_catalog.model_preferences(self.profile)
        self.controller.plan = None
        self.assertTrue(self.bridge.save_model_preferences(preferences)['ok'])
        self.assertFalse(self.controller.settings_path.exists())
        self.assertIsNone(self.controller.configuration)
        saved = json.loads(self.controller.preferences_path.read_text())
        self.assertEqual(saved, {'version': 1, 'preferences': preferences})
        self.assertEqual(len(saved['preferences']), 6)
        reopened = DesktopController(self.controller.runs_dir)
        self.assertTrue(reopened.discover_models()['pending'])
        reopened._discovery_thread.join(3)
        self.assertFalse(reopened._discovery_thread.is_alive())
        self.assertEqual(reopened.model_preferences, preferences)
        self.assertIsNone(reopened.configuration)
        self.assertIsNone(reopened.preferences_error)

    def test_legacy_migration_reuses_choices_across_repository_and_plan_identity(self):
        for effort in (None, 'high'):
            with self.subTest(effort=effort):
                self.controller.preferences_path.unlink(missing_ok=True)
                legacy = {key: value for key, value in self.profile.items() if key != 'effort_audit'}
                if effort is not None:
                    legacy['effort_audit'] = effort
                original = json.dumps({'identity': {'repo': 'another-checkout'}, 'profile': legacy}).encode()
                self.controller.settings_path.parent.mkdir(parents=True, exist_ok=True)
                self.controller.settings_path.write_bytes(original)
                self.controller.load_configuration()
                self.assertEqual(self.controller.model_preferences, model_catalog.model_preferences(legacy))
                self.assertEqual(self.controller.model_preferences['effort_audit'], 'high')
                self.assertTrue(self.controller.preferences_path.exists())
                self.assertEqual(self.controller.settings_path.read_bytes(), original)
                self.assertIsNone(self.controller.configuration)
                self.assertIsNone(self.controller.preferences_error)

    def test_legacy_invalid_efforts_and_models_report_error_without_migration(self):
        for changes in ({'effort_audit': 'unsupported'}, {'effort_audit': None},
                        {'model_a': 'retired'}, {'effort_b': 'future_unavailable'}):
            with self.subTest(changes=changes):
                legacy = dict(self.profile, **changes)
                original = json.dumps({'identity': {}, 'profile': legacy}).encode()
                self.controller.settings_path.parent.mkdir(parents=True, exist_ok=True)
                self.controller.settings_path.write_bytes(original)
                self.controller.load_model_preferences()
                self.assertFalse(self.controller.preferences_path.exists())
                self.assertEqual(self.controller.model_preferences, model_catalog.model_preferences(legacy))
                self.assertIn('Save models', self.controller.preferences_error)
                self.assertEqual(self.controller.settings_path.read_bytes(), original)

    def test_invalid_saved_preferences_are_visible_and_never_silently_replaced(self):
        self.controller.preferences_path.parent.mkdir(parents=True)
        for value in ({'version': 7, 'preferences': {}}, {'version': 1, 'preferences': dict(
                model_catalog.model_preferences(self.profile), effort_a='removed')}):
            original = json.dumps(value).encode()
            self.controller.preferences_path.write_bytes(original)
            self.controller.load_model_preferences()
            self.assertIn('Review selections', self.controller.preferences_error)
            self.assertEqual(self.controller.preferences_path.read_bytes(), original)

    def test_model_save_cannot_change_active_or_uncertain_run_preferences(self):
        preferences = model_catalog.model_preferences(self.profile)
        self.assertTrue(self.bridge.save_model_preferences(preferences)['ok'])
        before = self.controller.preferences_path.read_bytes()
        for status in ({'active': True}, {'active': None, 'uncertain': True}):
            self.controller.job_status.return_value = status
            self.assertFalse(self.bridge.save_model_preferences(dict(preferences, effort_a='low'))['ok'])
            self.assertEqual(self.controller.preferences_path.read_bytes(), before)
            self.assertEqual(self.controller.model_preferences, preferences)

    def test_six_preferences_are_atomic_on_failure_and_unsupported_audit_effort_is_rejected(self):
        preferences = model_catalog.model_preferences(self.profile)
        self.assertTrue(self.bridge.save_model_preferences(preferences)['ok'])
        path = self.controller.preferences_path
        original = path.read_bytes()
        self.assertFalse(self.bridge.save_model_preferences(dict(preferences, effort_audit='unsupported'))['ok'])
        self.assertFalse(self.bridge.save_model_preferences({'model_a': 'fixture-a'})['ok'])
        collision = path.with_name('model-preferences-collision.tmp')
        collision.write_text('existing evidence')
        with patch('auto_coding.desktop_settings.uuid.uuid4', return_value=Mock(hex='collision')):
            self.assertFalse(self.bridge.save_model_preferences(dict(preferences, effort_a='low'))['ok'])
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.controller.model_preferences, preferences)
        self.assertEqual(collision.read_text(), 'existing evidence')

    def test_migration_and_preference_edits_preserve_run_authorization_and_resume(self):
        logs = self.root / 'original-run'
        logs.mkdir()
        original = dict(model_a='fixture-a', model_b='fixture-b', reasoning_a='medium', reasoning_b='high')
        simple_run.save_json(logs / 'state.json', {'status': 'stopped', 'model_profile': original})
        simple_run.save_json(logs / 'run-manifest.json', {'model_profile': original})
        simple_run.save_json(logs / 'desktop-models.json', self.profile)
        self.controller.logs = logs
        self.controller.settings_path.parent.mkdir(parents=True)
        simple_run.save_json(self.controller.settings_path,
                             {'identity': self.controller.configuration_identity(), 'profile': self.profile})
        protected = [self.controller.settings_path, *logs.iterdir()]
        before = {path: path.read_bytes() for path in protected}
        self.controller.load_configuration()
        preferences = dict(self.controller.model_preferences, model_a='fixture-model', effort_a='low')
        self.assertTrue(self.bridge.save_model_preferences(preferences)['ok'])
        self.assertEqual(self.controller.configuration, self.profile)
        with patch('auto_coding.desktop_control.launch_runner', return_value={'ok': True}) as launch:
            self.assertTrue(self.controller._launch(3, True)['ok'])
            self.assertEqual(launch.call_args.kwargs['model_options'], self.profile)
        self.assertEqual({path: path.read_bytes() for path in protected}, before)

    def test_catalog_supports_future_efforts_for_exact_selected_model(self):
        models = catalog_fixture()
        models[2]['efforts'] = ['future_effort_2']
        models[2]['default'] = 'future_effort_2'
        preferences = dict(model_catalog.model_preferences(self.profile), effort_a='future_effort_2')
        self.assertEqual(model_catalog.validate_preferences(preferences, models), preferences)
        with self.assertRaises(ValueError):
            model_catalog.validate_preferences(dict(preferences, effort_b='future_effort_2'), models)
        models[1]['efforts'] = ['low']
        with self.assertRaises(ValueError):
            model_catalog.validate_preferences(preferences, models)

    def test_batch_changes_keep_model_preferences_independent_and_restorable(self):
        from auto_coding.batch_storage import create_batch
        self.assertTrue(self.bridge.apply_configuration(self.profile)['ok'])
        settings = self.controller.settings_path
        content = settings.read_bytes()
        preferences_path = self.controller.preferences_path
        preferences_content = preferences_path.read_bytes()
        parent = self.root / 'batches'
        first, second = create_batch(parent, 'first'), create_batch(parent, 'second')
        for batch in (first, second):
            self.assertTrue(self.bridge.save_batch(str(parent), str(batch))['ok'])
            self.assertEqual(self.controller.settings_path, settings)
            self.assertEqual(settings.read_bytes(), content)
            self.assertEqual(self.controller.preferences_path, preferences_path)
            self.assertEqual(preferences_path.read_bytes(), preferences_content)
            self.controller.configuration = None
            self.controller.load_configuration()
            self.assertEqual(self.controller.configuration, self.profile)
            self.assertTrue(self.controller.configuration_status()['ready'])

    def test_fresh_configuration_is_separate_from_approval_and_revalidates(self):
        self.assertFalse(self.controller.configuration_status()['ready'])
        with patch.object(self.controller, 'start_audit') as launch:
            self.assertFalse(self.bridge.start_audit('fixture-auditor')['ok'])
            launch.assert_not_called()
        self.assertTrue(self.bridge.apply_configuration(self.profile)['ok'])
        self.assertTrue(self.controller.configuration_status()['ready'])
        with patch.object(self.controller, 'audit_status', return_value={'start_approved': False}), \
                patch.object(self.controller, 'start') as launch:
            self.assertFalse(self.bridge.start()['ok'])
            launch.assert_not_called()
        self.plan.write_text(self.plan.read_text() + '\n')
        self.assertFalse(self.controller.configuration_status()['ready'])
        self.assertTrue(self.bridge.apply_configuration(self.profile)['ok'])
        self.check['branch'] = 'feature/other'
        self.assertFalse(self.controller.configuration_status()['ready'])

    def test_settings_are_non_secret_outside_checkout_and_reloaded_only_for_same_identity(self):
        self.assertTrue(self.bridge.apply_configuration(self.profile)['ok'])
        settings = self.controller.runs_dir.parent / 'desktop-settings.json'
        value = json.loads(settings.read_text())
        self.assertEqual(set(value), {'identity', 'profile'})
        self.assertFalse(settings.is_relative_to(self.repo))
        self.controller.configuration = None
        self.controller.load_configuration()
        self.assertEqual(self.controller.configuration, self.profile)
        self.assertTrue(self.controller.configuration_status()['ready'])
        self.check['branch'] = 'feature/different'
        self.controller.configuration = None
        self.controller.load_configuration()
        self.assertIsNone(self.controller.configuration)

    def test_stale_saved_model_and_catalog_errors_relock_without_substitution(self):
        self.assertTrue(self.bridge.apply_configuration(self.profile)['ok'])
        self.catalog.return_value = catalog_fixture()[:1]
        self.controller.load_configuration()
        self.controller.refresh_models()
        self.assertFalse(self.controller.configuration_status()['ready'])
        self.assertEqual(self.controller.configuration, self.profile)
        self.catalog.side_effect = ValueError('Unavailable')
        self.assertFalse(self.bridge.refresh_models()['ok'])
        self.assertEqual(self.controller.catalog, [])
        self.assertFalse(self.bridge.start_audit('fixture-auditor')['ok'])

    def test_active_uncertain_dirty_and_attempts_changes_block_apply_or_launch(self):
        for state in ({'active': True}, {'active': None, 'uncertain': True}):
            self.controller.job_status.return_value = state
            self.assertFalse(self.bridge.apply_configuration(self.profile)['ok'])
        self.controller.job_status.return_value = {'active': False, 'uncertain': False}
        self.check['clean'] = False
        self.assertFalse(self.bridge.apply_configuration(self.profile)['ok'])
        self.check['clean'] = True
        self.assertTrue(self.bridge.apply_configuration(self.profile)['ok'])
        with patch.object(self.controller, 'start') as launch:
            self.assertFalse(self.bridge.start(4)['ok'])
            launch.assert_not_called()
        with patch.object(self.controller, 'start_audit') as launch:
            self.assertFalse(self.bridge.start_audit('fixture-auditor', 'changed goal')['ok'])
            launch.assert_not_called()

    def test_launcher_passes_separate_argv_and_keeps_sandbox_permissions(self):
        logs = self.root / 'logs'
        logs.mkdir()
        spawn = Mock(return_value=Mock(pid=123))
        result = launch_runner(LaunchState(), repo=self.repo, plan=self.plan, logs=logs,
            attempts=3, model_options=self.profile, popen=spawn, reserve=Mock(return_value=None),
            persist_metadata=Mock())
        self.assertTrue(result['ok'])
        argv = spawn.call_args.args[0]
        for option, expected in [('--model-a', 'fixture-a'), ('--model-b', 'fixture-b'),
                                 ('--reasoning-a', 'medium'), ('--reasoning-b', 'high')]:
            self.assertEqual(argv[argv.index(option) + 1], expected)
        self.assertIs(spawn.call_args.kwargs['shell'], False)
        for readonly in (True, False):
            command = simple_run.codex_argv(readonly=readonly, last_message=logs / 'answer',
                                            schema=None, model='fixture-b', reasoning='high')
            self.assertEqual(command[command.index('--sandbox') + 1], 'read-only' if readonly else 'workspace-write')
            self.assertIn('model_reasoning_effort="high"', command)
        self.assertEqual(simple_run.model_request_metadata('fixture-b', 'high')['reasoning_effort'], 'high')

    def test_resume_uses_persisted_profile_and_rejects_missing_profile(self):
        logs = self.root / 'logs'
        logs.mkdir()
        self.controller.logs = logs
        requested = dict(model_a='fixture-a', model_b='fixture-b', reasoning_a='medium', reasoning_b='high')
        simple_run.save_json(logs / 'state.json', {'status':'stopped', 'model_profile':requested})
        simple_run.save_json(logs / 'run-manifest.json', {'model_profile':requested})
        simple_run.save_json(logs / 'desktop-models.json', self.profile)
        self.controller.configuration = dict(self.profile, model_a='fixture-model')
        with patch('auto_coding.desktop_control.launch_runner', return_value={'ok': True}) as launch:
            self.assertTrue(self.controller._launch(3, True)['ok'])
            self.assertEqual(launch.call_args.kwargs['model_options'], self.profile)
            tampered = dict(self.profile, effort_b='low')
            simple_run.save_json(logs / 'desktop-models.json', tampered)
            with self.assertRaisesRegex(ValueError, 'differs from original'):
                self.controller._launch(3, True)
            (logs / 'desktop-models.json').unlink()
            with self.assertRaisesRegex(ValueError, 'no authorized model profile'):
                self.controller._launch(3, True)

    def test_engine_resume_rejects_changed_model_or_disagreeing_manifest_before_execution(self):
        logs = self.root / 'engine'
        logs.mkdir()
        _, digest = simple_run.load_tasks(self.plan)
        original = dict(model_a='fixture-a', model_b='fixture-b', reasoning_a='medium', reasoning_b='high')
        state = dict(repo=str(self.repo), plan_sha256=digest, status='stopped',
                     completed=[], history=[], model_profile=original)
        manifest = dict(target_repo=str(self.repo), plan_sha256=digest, task_ids=['one'],
                        run_id='test-run', model_profile=original)
        simple_run.save_json(logs / 'state.json', state)
        simple_run.save_json(logs / 'run-manifest.json', manifest)
        execute = Mock(side_effect=AssertionError('No agent may execute'))
        with patch.object(simple_run, 'safe_repo', return_value=self.repo), \
                patch.object(simple_run, 'assert_test_process_safe'), \
                patch.object(simple_run, 'assert_process_safe'), \
                patch.object(simple_run, 'require_run_branch', return_value='feature/ui'):
            with self.assertRaisesRegex(simple_run.PilotError, 'differs from original'):
                simple_run._run(self.plan, self.repo, logs, resume=True, execute=execute,
                               **dict(original, model_a='fixture-model'))
            manifest['model_profile'] = dict(original, reasoning_b='low')
            simple_run.save_json(logs / 'run-manifest.json', manifest)
            with self.assertRaisesRegex(simple_run.PilotError, 'state and manifest'):
                simple_run._run(self.plan, self.repo, logs, resume=True, execute=execute, **original)
        execute.assert_not_called()

    def test_changed_authorized_models_during_native_confirmation_need_new_consent(self):
        self.assertTrue(self.bridge.apply_configuration(self.profile)['ok'])
        approval = {'start_approved': True, 'directory': 'verified-fixture',
                    'configuration': {'model': 'fixture-auditor', 'goal': ''}, 'identity': {'test': 'same'}}
        def change(_):
            self.controller.configuration = dict(self.profile, effort_a='low')
            return True
        self.bridge._dialogs.confirm.side_effect = change
        with patch.object(self.controller, 'audit_status', return_value=approval), \
                patch.object(self.controller, 'start') as launch:
            result = self.bridge.start()
            self.assertIn('changed during confirmation', result['error'])
            launch.assert_not_called()

    def test_catalog_uncertain_cleanup_preserves_existing_process_boundary(self):
        error = OSError('Catalog helper cleanup unavailable')
        error.cleanup_confirmed, error.process_started = False, True
        self.catalog.side_effect = error
        with patch('auto_coding.repository_ownership.preserve_process_uncertainty') as preserve:
            self.assertFalse(self.bridge.refresh_models()['ok'])
            self.assertTrue(self.controller._launch_uncertain)
            preserve.assert_called_once_with(self.repo, self.controller.runs_dir)

    def test_invalid_cli_reasoning_is_rejected_before_scratch_or_agent_execution(self):
        for model, effort in [('fixture-a', 'high";permissions'), (None, 'high'), ('invalid id', 'high')]:
            with self.subTest(model=model, effort=effort), \
                    patch.object(simple_run, 'prepare_review') as prepare, \
                    self.assertRaisesRegex(simple_run.PilotError, 'Explicit reasoning requires'):
                simple_run._run(self.plan, self.repo, self.root / 'logs', model_b=model, reasoning_b=effort)
            prepare.assert_not_called()

    def test_settings_collision_preserves_existing_file_and_applied_configuration(self):
        self.assertTrue(self.bridge.apply_configuration(self.profile)['ok'])
        temporary = self.controller.runs_dir.parent / 'desktop-settings-collision.tmp'
        temporary.write_text('Existing controller-owned evidence')
        with patch('auto_coding.desktop_control.uuid.uuid4', return_value=Mock(hex='collision')):
            self.assertFalse(self.bridge.apply_configuration(dict(self.profile, effort_a='low'))['ok'])
        self.assertEqual(temporary.read_text(), 'Existing controller-owned evidence')
        self.assertEqual(self.controller.configuration, self.profile)
