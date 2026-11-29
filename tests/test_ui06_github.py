"""Local bare transports and fake native dialogs; no external GitHub/model calls."""
import copy
import json
import subprocess
import unittest
from unittest.mock import Mock, patch

from auto_coding import simple_run as runner
from auto_coding.desktop_app import Bridge, HTML
from auto_coding.desktop_control import DesktopController
from auto_coding.github_workspace import GitHubWorkspaceManager, WorkspaceError
import test_github_workspace as fixtures
import test_ui06_sandbox_repair as sandbox
import test_final_verification as final


class ExactRefTests(unittest.TestCase):
    git = fixtures.WorkspaceTests.git
    command = fixtures.WorkspaceTests.command
    checkpoint = fixtures.WorkspaceTests.checkpoint
    json_plan = fixtures.WorkspaceTests.json_plan
    approve_plan = fixtures.WorkspaceTests.approve_plan
    native_branch = fixtures.WorkspaceTests.native_branch

    def setUp(self):
        fixtures.WorkspaceTests.setUp(self)
        self.addCleanup(self.temp.cleanup)
        self.controller = DesktopController(self.root / 'runs')
        self.manager.runs_dir = self.controller.runs_dir
        self.manager.active_check = self.controller.checkout_busy
        self.controller._workspace_manager = lambda: self.manager
        self.dialogs = Mock()
        self.dialogs.confirm.return_value = True
        self.bridge = Bridge(controller=self.controller, dialogs=self.dialogs)
        self.assertTrue(self.bridge.connect_github('owner/repo')['ok'])
        self.repo = self.controller.repo
        self.initial = self.git(self.repo, 'rev-parse', 'HEAD')
        self.git(self.repo, 'config', 'user.name', 'Test')
        self.git(self.repo, 'config', 'user.email', 'test@example.invalid')
        self.calls.clear()

    def select(self, source, destination='work/custom', create=True):
        return self.native_branch(self.bridge, destination, source, create=create)

    def commit(self, path, text):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        self.git(self.repo, 'add', '-A')
        self.git(self.repo, 'commit', '-m', 'local fixture')
        return self.git(self.repo, 'rev-parse', 'HEAD')

    def test_arbitrary_local_bases_main_master_feature_and_local_only(self):
        for name in ('master', 'topic/base', 'unpublished'):
            self.git(self.repo, 'branch', name)
        for index, ref in enumerate(('refs/heads/main', 'refs/heads/master',
                                      'refs/heads/topic/base', 'refs/heads/unpublished')):
            with self.subTest(ref=ref):
                result = self.select(ref, 'work/base-' + str(index))
                self.assertTrue(result['ok'], result)
                self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), self.initial)
                self.assertEqual(self.git(self.repo, 'rev-parse', ref), self.initial)
                message = self.dialogs.confirm.call_args.args[0]
                for text in ('owner/repo', str(self.repo), ref, self.initial, 'refs/heads/work/base-' + str(index)):
                    self.assertIn(text, message)
        self.assertFalse(any('fetch' in cmd or 'push' in cmd for cmd in self.calls))

    def test_non_origin_remote_base_is_discovered_and_confirmation_names_head(self):
        current_head = self.commit('current.txt', 'Current checkout differs from base')
        self.git(self.repo, 'update-ref', 'refs/remotes/upstream/unpublished-base', self.initial)
        refs = self.bridge.github_branches('owner/repo')['refs']
        self.assertIn({'ref': 'refs/remotes/upstream/unpublished-base', 'sha': self.initial}, refs)
        self.assertTrue(self.select('refs/remotes/upstream/unpublished-base', 'work/upstream')['ok'])
        message = self.dialogs.confirm.call_args.args[0]
        self.assertIn('Current checkout HEAD: ' + current_head, message)
        self.assertIn('Commit SHA: ' + self.initial, message)
        self.assertIn('refs/remotes/upstream/unpublished-base', message)
        self.assertFalse(any('fetch' in cmd or 'push' in cmd for cmd in self.calls))

    def test_divergent_same_name_refs_are_visible_and_require_exact_choice(self):
        self.git(self.repo, 'branch', 'same')
        self.git(self.repo, 'update-ref', 'refs/remotes/origin/same', self.initial)
        self.git(self.repo, 'switch', 'same')
        local = self.commit('local.txt', 'local only')
        refs = self.bridge.github_branches('owner/repo')['refs']
        self.assertIn({'ref': 'refs/heads/same', 'sha': local}, refs)
        self.assertIn({'ref': 'refs/remotes/origin/same', 'sha': self.initial}, refs)
        self.assertFalse(self.bridge.select_github_ref('owner/repo', 'work/bad', 'same', local)['ok'])
        self.assertTrue(self.select('refs/remotes/origin/same', 'work/remote')['ok'])
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), self.initial)
        self.assertTrue(self.select('refs/heads/same', 'work/local')['ok'])
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), local)

    def test_cancel_preserves_checkout_and_durable_settings(self):
        self.assertTrue(self.select('refs/heads/main')['ok'])
        settings = self.controller.settings_path.with_name('workspace-selection.json')
        original = settings.read_bytes()
        selected = copy.deepcopy(self.controller.workspace_selection)
        self.dialogs.confirm.return_value = False
        result = self.select('refs/heads/main', 'work/cancelled')
        self.assertTrue(result['cancelled'])
        self.assertEqual(settings.read_bytes(), original)
        self.assertEqual(self.controller.workspace_selection, selected)
        self.assertEqual(self.git(self.repo, 'branch', '--show-current'), 'work/custom')
        self.assertNotIn('work/cancelled', self.git(self.repo, 'branch', '--list'))

    def test_ref_changed_during_native_confirmation_is_rejected(self):
        other = self.commit('new.txt', 'new commit')
        self.git(self.repo, 'update-ref', 'refs/remotes/origin/base', self.initial)
        def race(message):
            self.git(self.repo, 'update-ref', 'refs/remotes/origin/base', other)
            return True
        self.dialogs.confirm.side_effect = race
        result = self.select('refs/remotes/origin/base')
        self.assertFalse(result['ok'], result)
        self.assertIn('changed', result['error'])
        self.assertNotIn('work/custom', self.git(self.repo, 'branch', '--list'))
        self.assertIsNone(self.controller.workspace_selection)

    def test_source_ref_race_at_creation_is_atomic(self):
        other = self.commit('new.txt', 'another commit')
        self.git(self.repo, 'update-ref', 'refs/remotes/origin/base', self.initial)
        original = self.manager.run_command
        def race(argv, **options):
            if 'update-ref' in argv and '--stdin' in argv:
                self.git(self.repo, 'update-ref', 'refs/remotes/origin/base', other)
            return original(argv, **options)
        with patch.object(self.manager, 'run_command', side_effect=race):
            result = self.select('refs/remotes/origin/base')
        self.assertFalse(result['ok'])
        self.assertNotIn('work/custom', self.git(self.repo, 'branch', '--list'))
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), other)
        self.assertIsNone(self.controller.workspace_selection)

    def test_destination_creation_race_never_overwrites_existing_branch(self):
        original = self.manager.run_command
        def race(argv, **options):
            if 'update-ref' in argv and '--stdin' in argv:
                self.git(self.repo, 'branch', 'work/custom', self.initial)
            return original(argv, **options)
        with patch.object(self.manager, 'run_command', side_effect=race):
            self.assertFalse(self.select('refs/heads/main')['ok'])
        self.assertEqual(self.git(self.repo, 'rev-parse', 'work/custom'), self.initial)
        self.assertEqual(self.git(self.repo, 'branch', '--show-current'), 'main')
        self.assertIsNone(self.controller.workspace_selection)

    def test_untrusted_boolean_and_missing_native_dialog_cannot_confirm(self):
        for confirmed in (True, False):
            result = self.bridge.create_github_branch('owner/repo', 'work/bypass', 'main', confirmed)
            self.assertFalse(result['ok'])
        with self.assertRaises(WorkspaceError):
            self.manager.select_ref('owner/repo', 'work/bypass', 'refs/heads/main', self.initial, confirm=True)
        self.bridge._dialogs = None
        self.assertFalse(self.select('refs/heads/main')['ok'])
        self.assertEqual(self.git(self.repo, 'branch', '--show-current'), 'main')

    def test_existing_local_and_explicit_remote_development_branches(self):
        self.assertTrue(self.select('refs/remotes/origin/feature/existing', 'feature/existing', False)['ok'])
        self.assertTrue(self.select('refs/heads/feature/existing', 'feature/existing', False)['ok'])
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), self.initial)
        self.assertFalse(self.select('refs/remotes/origin/feature/existing', 'feature/existing', False)['ok'])

    def test_collision_dirty_protected_and_windows_names_fail_without_confirmation(self):
        self.git(self.repo, 'branch', 'work/Existing')
        self.git(self.repo, 'config', '--add', 'autocoding.protectedBranch', 'stable')
        for name in ('work/existing', 'work/Existing/child', 'main', 'MASTER', 'stable', 'work/CON', 'bad..name'):
            with self.subTest(name=name):
                self.assertFalse(self.select('refs/heads/main', name)['ok'])
        self.dialogs.confirm.assert_not_called()
        (self.repo / 'dirty').write_text('uncommitted')
        self.assertFalse(self.select('refs/heads/main')['ok'])
        self.dialogs.confirm.assert_not_called()

    def test_selection_locked_for_active_or_uncertain_execution(self):
        for active in (True, None):
            with patch.object(self.controller, 'job_status', return_value={'active': active, 'uncertain': active is None}):
                self.assertFalse(self.select('refs/heads/main')['ok'])
        self.dialogs.confirm.assert_not_called()

    def test_selected_existing_local_checkout_needs_no_network(self):
        local = self.root / 'local'
        self.git(self.root, 'clone', str(self.remote), str(local))
        manager = GitHubWorkspaceManager(self.root / 'config', local_path=local, run_command=self.command)
        self.controller.repo = local
        self.controller._workspace_manager = lambda: manager
        # Associate uses the same real identity verifier, with only transport identity faked.
        with patch('auto_coding.desktop_control.GitHubWorkspaceManager', return_value=manager):
            self.assertTrue(self.bridge.use_local_github('owner/repo')['ok'])
        self.git(local, 'branch', 'only-here')
        self.calls.clear()
        self.assertTrue(self.native_branch(self.bridge, 'work/local', 'refs/heads/only-here')['ok'])
        self.assertFalse(any(cmd[1] in ('fetch', 'clone', 'push', 'ls-remote') for cmd in self.calls))
        saved = json.loads(self.controller.settings_path.with_name('workspace-selection.json').read_text())
        self.assertEqual(saved['path'], str(local.resolve()))
        self.assertEqual(saved['source_ref'], 'refs/heads/only-here')

    def test_saved_base_identity_and_checkout_restore_after_local_head_advances(self):
        self.assertTrue(self.select('refs/heads/main')['ok'])
        self.commit('later.txt', 'local progress')
        restored = DesktopController(self.controller.runs_dir)
        with patch('auto_coding.desktop_control.GitHubWorkspaceManager', return_value=self.manager):
            result = restored.select_repo(self.repo)
        self.assertTrue(result['ok'], result)
        self.assertEqual(restored.repository, 'owner/repo')
        self.assertEqual(restored.workspace_selection['base_sha'], self.initial)
        self.assertEqual(restored.workspace_selection['source_ref'], 'refs/heads/main')
        self.assertEqual(restored.workspace_selection['path'], str(self.repo))

    def test_authenticated_discovery_uses_real_protocol_not_fabricated_list(self):
        calls = []
        def discover(argv, **options):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, '' if argv[1] == 'auth' else '[{"nameWithOwner":"Owner/Repo"}]', '')
        with patch.object(self.manager, 'run_command', side_effect=discover):
            self.assertEqual(self.bridge.github_repositories()['repositories'], ['owner/repo'])
        self.assertEqual(calls[0], ['gh', 'auth', 'status'])
        self.assertEqual(calls[1][:3], ['gh', 'repo', 'list'])

    def configured(self):
        from test_dashboard_configuration import catalog_fixture
        self.enterContext(patch('auto_coding.desktop_control.load_catalog', return_value=catalog_fixture()))
        self.assertTrue(self.select('refs/heads/main')['ok'])
        self.controller.plan = self.json_plan('plan.json')
        result = self.controller.apply_configuration(dict(model_audit='fixture-auditor', model_a='fixture-a',
            model_b='fixture-b', effort_a='medium', effort_b='high', attempts=3, goal=''))
        self.assertTrue(result['ok'], result)
        self.approve_plan(self.controller)

    def test_publication_native_consent_binds_exact_launch_and_cancel_has_no_authorization(self):
        from test_desktop_control import FakeProcess
        self.configured()
        self.dialogs.confirm.return_value = False
        with patch('auto_coding.desktop_control.Popen', side_effect=FakeProcess) as spawn:
            self.assertTrue(self.bridge.start(auto_push=True)['cancelled'])
            spawn.assert_not_called()
            self.assertIsNone(self.controller._publication_consent)
            self.dialogs.confirm.return_value = True
            result = self.bridge.start(auto_push=True)
            self.assertTrue(result['ok'], result)
        consent = json.loads((self.controller.logs / 'publication-authorization.json').read_text())
        for key, value in {'repository': 'owner/repo', 'branch': 'work/custom', 'starting_head': self.initial,
                           'base_sha': self.initial, 'source_ref': 'refs/heads/main', 'path': str(self.repo)}.items():
            self.assertEqual(consent[key], value)
            self.assertIn(value, self.dialogs.confirm.call_args.args[0])
        self.assertEqual(consent['launch_id'], self.controller.logs.name)

    def test_changed_destination_invalidates_configuration_audit_and_consent(self):
        self.configured()
        self.controller._publication_consent = self.controller.publication_choice()
        self.assertTrue(self.select('refs/heads/main', 'work/other')['ok'])
        self.assertFalse(self.controller.configuration_status()['ready'])
        self.assertFalse(self.controller.audit_status()['start_approved'])
        self.assertIsNone(self.controller._publication_consent)
        self.assertFalse(self.controller.start(auto_push=True)['ok'])

    def test_publication_starting_head_changed_during_native_consent_blocks_spawn(self):
        self.configured()
        def change_head(message):
            self.git(self.repo, 'commit', '--allow-empty', '-m', 'intervening fixture change')
            return True
        self.dialogs.confirm.side_effect = change_head
        with patch('auto_coding.desktop_control.Popen') as spawn:
            result = self.bridge.start(auto_push=True)
        self.assertFalse(result['ok'])
        self.assertIn('changed', result['error'])
        self.assertIsNone(self.controller._publication_consent)
        spawn.assert_not_called()

    def test_changed_remote_default_is_protected_before_publication(self):
        self.git(self.remote, 'symbolic-ref', 'HEAD', 'refs/heads/feature/existing')
        self.assertTrue(self.select('refs/remotes/origin/feature/existing', 'feature/existing', False)['ok'])
        with self.assertRaises(WorkspaceError) as caught:
            self.controller.publication_choice()
        self.assertEqual(caught.exception.code, 'invalid_branch')
        self.assertFalse(any('push' in cmd for cmd in self.calls))

    def authorization(self):
        return self.controller.publication_choice()

    def publish(self, approved, config):
        sha = self.git(self.repo, 'rev-parse', 'HEAD')
        return self.manager.publish_checkpoint(self.repo, 'owner/repo', 'work/custom', sha, approved, authorization=config)

    def test_outgoing_local_base_deleted_log_is_rejected(self):
        self.git(self.repo, 'switch', '-c', 'unpublished-base')
        self.commit('private-run.log', 'local diagnostics')
        self.git(self.repo, 'rm', 'private-run.log')
        self.git(self.repo, 'commit', '-m', 'remove diagnostics')
        self.assertTrue(self.select('refs/heads/unpublished-base')['ok'])
        config = self.authorization()
        approved = self.checkpoint(self.repo)
        with self.assertRaises(WorkspaceError) as caught:
            self.publish(approved, config)
        self.assertEqual(caught.exception.code, 'sensitive')
        self.assertFalse(any('push' in cmd for cmd in self.calls))

    def test_outgoing_removed_secret_blob_is_rejected(self):
        self.git(self.repo, 'switch', '-c', 'unpublished-base')
        self.commit('ordinary.txt', 'ghp_' + 'x' * 10)
        self.commit('ordinary.txt', 'removed credential fixture')
        self.assertTrue(self.select('refs/heads/unpublished-base')['ok'])
        config = self.authorization()
        approved = self.checkpoint(self.repo)
        with self.assertRaises(WorkspaceError) as caught:
            self.publish(approved, config)
        self.assertEqual(caught.exception.code, 'sensitive')
        self.assertNotIn('x' * 10, str(caught.exception))
        self.assertFalse(any('push' in cmd for cmd in self.calls))

    def test_outgoing_commit_message_secret_is_rejected(self):
        self.assertTrue(self.select('refs/heads/main')['ok'])
        self.git(self.repo, 'commit', '--allow-empty', '-m', 'ghp_' + 'x' * 24)
        config = self.authorization()
        approved = self.checkpoint(self.repo)
        with self.assertRaises(WorkspaceError) as caught:
            self.publish(approved, config)
        self.assertEqual(caught.exception.code, 'sensitive')
        self.assertNotIn('x' * 24, str(caught.exception))

    def test_ambiguous_shallow_history_is_rejected(self):
        self.assertTrue(self.select('refs/heads/main')['ok'])
        config = self.authorization()
        approved = self.checkpoint(self.repo)
        (self.repo / '.git' / 'shallow').write_text(self.initial + '\n')
        with self.assertRaises(WorkspaceError) as caught:
            self.publish(approved, config)
        self.assertEqual(caught.exception.code, 'history')
        self.assertFalse(any('push' in cmd for cmd in self.calls))

    def test_uncertain_push_queries_exact_remote_before_retry_and_never_pushes_twice(self):
        self.assertTrue(self.select('refs/heads/main')['ok'])
        config = self.authorization()
        approved = self.checkpoint(self.repo)
        original = self.manager.run_command
        def uncertain(argv, **options):
            result = original(argv, **options)
            if 'push' in argv:
                return subprocess.CompletedProcess(argv, 1, '', 'network response lost')
            return result
        with patch.object(self.manager, 'run_command', side_effect=uncertain):
            with self.assertRaises(WorkspaceError):
                self.publish(approved, config)
        self.publish(approved, config)
        self.assertEqual(len([cmd for cmd in self.calls if 'push' in cmd]), 1)
        self.assertEqual(self.git(self.remote, 'rev-parse', 'work/custom'), self.git(self.repo, 'rev-parse', 'HEAD'))
        def malformed(argv, **options):
            if argv[1:3] == ['ls-remote', '--heads'] and argv[-1] == 'refs/heads/work/custom':
                return subprocess.CompletedProcess(argv, 0, 'a' * 41 + '\trefs/heads/work/custom\n', '')
            return original(argv, **options)
        with patch.object(self.manager, 'run_command', side_effect=malformed):
            with self.assertRaises(WorkspaceError) as caught:
                self.publish(approved, config)
        self.assertEqual(caught.exception.code, 'unconfirmed')
        self.assertEqual(len([cmd for cmd in self.calls if 'push' in cmd]), 1)

    def test_publication_attempt_limit_can_reconcile_but_cannot_send_another_push(self):
        self.assertTrue(self.select('refs/heads/main')['ok'])
        config = self.authorization()
        approved = self.checkpoint(self.repo)
        sha = self.git(self.repo, 'rev-parse', 'HEAD')
        with self.assertRaises(WorkspaceError) as caught:
            self.manager.publish_checkpoint(self.repo, 'owner/repo', 'work/custom', sha, approved,
                                            authorization=config, reconcile_only=True)
        self.assertEqual(caught.exception.code, 'retry_limit')
        self.assertFalse(any('push' in cmd for cmd in self.calls))
        self.publish(approved, config)
        self.manager.publish_checkpoint(self.repo, 'owner/repo', 'work/custom', sha, approved,
                                        authorization=config, reconcile_only=True)
        self.assertEqual(len([cmd for cmd in self.calls if 'push' in cmd]), 1)

    def test_local_only_base_history_safe_publication_and_exact_remote_verification(self):
        self.git(self.repo, 'switch', '-c', 'unpublished-base')
        local = self.commit('base.txt', 'safe local base')
        self.assertTrue(self.select('refs/heads/unpublished-base')['ok'])
        config = self.authorization()
        self.assertEqual(config['starting_head'], local)
        approved = self.checkpoint(self.repo)
        self.publish(approved, config)
        sha = self.git(self.repo, 'rev-parse', 'HEAD')
        self.assertEqual(self.git(self.remote, 'rev-parse', 'refs/heads/work/custom'), sha)
        pushes = [cmd for cmd in self.calls if 'push' in cmd]
        self.assertEqual(len(pushes), 1)
        self.assertEqual(pushes[0][-2:], ['origin', sha + ':refs/heads/work/custom'])
        self.assertFalse(any(arg.startswith('--force') for arg in pushes[0]))
        self.publish(approved, config)
        self.assertEqual(len([cmd for cmd in self.calls if 'push' in cmd]), 1)

    def test_remote_race_and_failure_preserve_local_commit_and_retry_exact_destination(self):
        self.assertTrue(self.select('refs/heads/main')['ok'])
        config = self.authorization()
        approved = self.checkpoint(self.repo)
        sha = self.git(self.repo, 'rev-parse', 'HEAD')
        self.git(self.remote, 'update-ref', 'refs/heads/work/custom', self.initial)
        with self.assertRaises(WorkspaceError) as caught:
            self.publish(approved, config)
        self.assertEqual(caught.exception.code, 'remote_race')
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), sha)
        self.assertFalse(any('push' in cmd for cmd in self.calls))
        # A separate explicit authorization can accept the reviewed remote value.
        config = dict(config, expected_remote=self.initial)
        original = self.manager.run_command
        def failure(argv, **kwargs):
            if 'push' in argv:
                return subprocess.CompletedProcess(argv, 1, '', 'network unavailable')
            return original(argv, **kwargs)
        with patch.object(self.manager, 'run_command', side_effect=failure):
            with self.assertRaises(WorkspaceError):
                self.publish(approved, config)
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), sha)
        self.publish(approved, config)
        self.assertEqual(self.git(self.remote, 'rev-parse', 'work/custom'), sha)

    def test_controls_expose_literal_refs_and_native_selection(self):
        for control in ('github-source', 'github-destination', 'github-create', 'github-select', 'github-publish', 'github-retry'):
            self.assertIn('id="' + control + '"', HTML)
        self.assertIn("ref.ref + ' @ ' + ref.sha", HTML)
        self.assertIn("githubAction('select_github_ref'", HTML)


class FinalPublicationTests(unittest.TestCase):
    """Reuse the trusted adapter double, retaining actual receipt validation."""
    git = sandbox.SandboxCorrectionTests.git
    write_plan = sandbox.SandboxCorrectionTests.write_plan
    state = sandbox.SandboxCorrectionTests.state
    events = sandbox.SandboxCorrectionTests.events
    advance = sandbox.SandboxCorrectionTests.advance
    verify = sandbox.SandboxCorrectionTests.verify
    saved = sandbox.SandboxCorrectionTests.saved
    run_fake = sandbox.SandboxCorrectionTests.run_fake

    def setUp(self):
        sandbox.SandboxCorrectionTests.setUp(self)
        self.git('remote', 'add', 'origin', 'https://github.com/owner/repo.git')
        self.config = {'repository': 'owner/repo', 'branch': self.git('branch', '--show-current'),
            'path': str(self.repo), 'starting_head': self.git('rev-parse', 'HEAD'),
            'base_sha': self.git('rev-parse', 'HEAD'), 'source_ref': 'refs/heads/feature/test',
            'expected_remote': None, 'final_only': True, 'launch_id': self.logs.name}
        self.logs.mkdir(exist_ok=True)
        runner.save_json(self.logs / 'publication-authorization.json', self.config)
        self.published = []
        self.fail_publish = True
        def publish(manager, repo, identity, branch, sha, approved, **options):
            state = self.state()
            self.assertTrue(runner.final_evidence_valid(repo, self.logs, state))
            self.assertEqual(sha, self.git('rev-parse', 'HEAD'))
            self.assertEqual(options['authorization'], self.config)
            self.assertEqual(state['final_verification_result']['head'], sha)
            self.assertEqual(len(self.observed), 2)  # failed pass, correction, latest full pass
            self.published.append(sha)
            if self.fail_publish:
                raise WorkspaceError('network', 'Fixture disconnected')
        self.enterContext(patch.object(GitHubWorkspaceManager, 'publish_checkpoint', new=publish))

    def test_publish_only_after_latest_retest_and_retry_does_not_replay_agents_or_tests(self):
        fake = final.Executor()
        self.assertEqual(self.run_fake(fake, auto_push={k: self.config[k] for k in ('repository', 'branch')}), 1)
        self.assertEqual(fake.calls, ['A', 'B', 'A', 'B'])
        self.assertEqual(len(self.published), 1)
        self.assertEqual(self.state()['publication']['outcome'], 'pending')
        self.fail_publish = False
        before = list(fake.calls)
        self.assertEqual(self.run_fake(fake, resume=True, auto_push={k: self.config[k] for k in ('repository', 'branch')}), 0)
        self.assertEqual(fake.calls, before)
        self.assertEqual(len(self.observed), 2)
        self.assertEqual(self.published, [self.git('rev-parse', 'HEAD')] * 2)
        self.assertEqual(self.state()['publication']['outcome'], 'published')

    def test_failed_final_never_publishes(self):
        self.outputs = [runner._CallResult(127, 'fixture infrastructure failure', False, True, False)]
        self.assertEqual(self.run_fake(final.Executor(), auto_push={k: self.config[k] for k in ('repository', 'branch')}), 1)
        self.assertEqual(self.published, [])

    def test_native_bridge_publication_only_retry_records_completed_without_replay(self):
        fake = final.Executor()
        self.assertEqual(self.run_fake(fake, auto_push={k: self.config[k] for k in ('repository', 'branch')}), 1)
        self.fail_publish = False
        before = list(fake.calls)
        controller = DesktopController(self.logs.parent / 'desktop-runs')
        controller.repo, controller.logs, controller.plan = self.repo, self.logs, self.plan
        with patch.object(controller, 'job_status', return_value={'active': False, 'uncertain': False}):
            result = Bridge(controller=controller).push_approved_commits()
        self.assertTrue(result['published'], result)
        self.assertEqual(self.state()['status'], 'completed')
        self.assertEqual(self.events()[-1]['event'], 'run_completed')
        self.assertEqual(fake.calls, before)
        self.assertEqual(len(self.observed), 2)
        self.assertEqual(self.published, [self.git('rev-parse', 'HEAD')] * 2)

    def test_tampered_receipt_blocks_publication_only_retry(self):
        self.assertEqual(self.run_fake(final.Executor(), auto_push={k: self.config[k] for k in ('repository', 'branch')}), 1)
        before = len(self.published)
        state = self.state()
        output = self.logs / state['final_verification_result']['tests'][0]['output']
        controller = DesktopController(self.logs.parent / 'desktop-runs')
        controller.repo, controller.logs = self.repo, self.logs
        publish = runner.publish_approved
        def race(*args, **options):
            output.write_text('changed receipt output')
            return publish(*args, **options)
        with patch.object(controller, 'job_status', return_value={'active': False, 'uncertain': False}):
            with patch.object(runner, 'publish_approved', side_effect=race):
                result = controller.retry_publication()
            self.assertFalse(result['ok'])
            result = controller.retry_publication()
        self.assertFalse(result['ok'])
        self.assertEqual(len(self.published), before)


if __name__ == '__main__':
    unittest.main()
