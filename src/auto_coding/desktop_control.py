"""Small process controller for the existing local-only simple_run CLI.

New desktop runs use an explicitly saved local batch. Closing the desktop window leaves
the child process running; it is never silently terminated. Reopen a run by
selecting its directory and use poll()/snapshot() to observe it.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from subprocess import Popen
import sys
import threading
import uuid

from auto_coding.desktop_reader import read_run
from auto_coding.simple_run import PilotError, load_tasks
from auto_coding.github_workspace import (GitHubWorkspaceManager, serialized_launch,
    managed_lock, reserve_job, cancel_reservation)
from auto_coding.process_runner import bounded_run
from auto_coding.repository_activity import repository_busy
from auto_coding.launch_preflight import launch_preflight, validate_repository_root
from auto_coding import run_lifecycle, stop_control
from auto_coding.run_launcher import launch_runner
from auto_coding import plan_audit, simple_run
from auto_coding.reviewer_permissions import check_audit_model
from auto_coding.model_catalog import (load_catalog, validate_profile, model_preferences,
    validate_preferences, validate_catalog)
from auto_coding.batch_storage import (BatchStorage, SOURCE, create_batch, import_plan,
    verify_imported_plan, RunLocations, run_directories, validate_batch)
from auto_coding.desktop_settings import settings_root, safe_path, read_settings, write_settings

MAX_SETTINGS_BYTES = 64 * 1024


class DesktopController:
    def __init__(self, runs_dir: str | Path | None = None):
        self.runs_dir = Path(runs_dir or (settings_root() / "runs")).expanduser().resolve()
        # Explicit storage remains supported for headless/legacy consumers.
        self.settings_path = (self.runs_dir.parent if runs_dir is not None else settings_root()) / 'desktop-settings.json'
        self.batch = BatchStorage(self.settings_path.with_name('batch-settings.json'))
        self._legacy_runs_dir = self.runs_dir
        self.locations = RunLocations(self.settings_path.with_name('run-locations.json'))
        self._batch_required = runs_dir is None
        if self._batch_required and self.batch.status()['ready']:
            self.runs_dir = self.batch.selected / '03_Runs'
        self.repo: Path | None = None
        self.repository = None
        self.plan: Path | None = None
        self.logs: Path | None = None
        self.process = None
        self._detached_pid: int | None = None
        self.exit_code: int | None = None
        self.error: str | None = None
        self._launch_uncertain = False
        self._metadata_error = None
        self.process_history = []
        self._lock = threading.Lock()
        self.configuration = None
        self.catalog = []
        self.catalog_error = 'Start desktop_app with --repo PATH, then refresh Codex models.'
        self._configuration_identity = None
        self.preferences_path = self.settings_path.with_name('model-preferences.json')
        self.model_preferences = None
        self.preferences_error = None
        self._catalog_lock = threading.Lock()
        self._preferences_lock = threading.RLock()
        self._discovery_thread = None
        self.workspace_selection = None
        self._publication_consent = None

    def batch_status(self):
        return self.batch.status((self.repo,) if self.repo else ())

    def batch_draft_status(self, parent, name):
        from auto_coding.batch_storage import validate_name, destination
        try:
            validate_name(name)
            forbidden = (self.repo,) if self.repo else ()
            path = destination(Path(parent) / name, forbidden)
            validate_batch(path, forbidden)
            return {'ready': True, 'path': str(path)}
        except (OSError, ValueError, TypeError, KeyError) as exc:
            return {'ready': False, 'error': str(exc) + ' Choose or create a valid batch, then Save.'}

    def configure_batch(self, action, parent=None, name=None, selected=None):
        try:
            status = self.job_status()
            if status['active'] is not False or status.get('uncertain'):
                raise ValueError('Batch selection is locked while execution is active or uncertain.')
            forbidden = (self.repo,) if self.repo else ()
            if action == 'create':
                path = create_batch(parent, name, forbidden)
                return {'ok': True, 'path': str(path), 'message': 'Batch created. Save to use it.'}
            if action != 'save':
                raise ValueError('Unsupported batch action.')
            metadata = self.batch.require(forbidden) if self.batch.selected else None
            if metadata:
                self.locations.remember(self.batch.selected, metadata['id'], forbidden)
            candidate = validate_batch(selected, forbidden)
            self.locations.remember(Path(selected), candidate['id'], forbidden)
            self.batch.save(parent, selected, forbidden)
            self.runs_dir = self.batch.selected / '03_Runs'
            self._batch_required = True
            return {'ok': True, 'message': 'Batch selection saved.'}
        except (OSError, ValueError, TypeError, KeyError) as exc:
            return {'ok': False, 'error': str(exc)}

    def _require_batch(self):
        if self._batch_required:
            self.batch.require((self.repo,) if self.repo else ())
            if self.runs_dir != self.batch.selected / '03_Runs':
                raise ValueError('Batch storage selection changed. Save again.')

    def discover_models(self):
        """Start a single bounded discovery worker; never block the native UI."""
        if self._discovery_thread is not None and self._discovery_thread.is_alive():
            return {'ok': True, 'pending': True}
        self.catalog_error = 'Discovering authenticated Codex models...'
        # Let the bounded transport finish ownership/cleanup even if the window closes.
        self._discovery_thread = threading.Thread(target=self._discover_models, daemon=False)
        self._discovery_thread.start()
        return {'ok': True, 'pending': True}

    def _discover_models(self):
        for _ in range(2):
            repo = self.repo
            self.refresh_models()
            if self.repo == repo:
                self.load_model_preferences()
                break

    def load_model_preferences(self):
        with self._preferences_lock:
            self._load_model_preferences()

    def _load_model_preferences(self):
        """Migrate only reusable choices. Authorization and run files stay untouched."""
        preferences = None
        try:
            forbidden = (SOURCE,) + ((self.repo,) if self.repo else ())
            path = self.preferences_path
            if any(path.resolve().is_relative_to(root) for root in forbidden):
                raise ValueError('Model preferences must be outside source and target checkouts.')
            if path.exists():
                saved = read_settings(path)
                if set(saved) != {'version', 'preferences'} or saved['version'] != 1:
                    raise ValueError('Unsupported model preferences format. Review and save preferences.')
                preferences = saved['preferences']
            elif self.settings_path.exists():
                legacy = read_settings(self.settings_path)['profile']
                # Legacy profiles have implicit High, or an explicit High from newer clients.
                if not isinstance(legacy, dict):
                    raise ValueError('Invalid legacy model profile.')
                preferences = model_preferences(legacy)
                validate_profile(legacy, self.catalog)
            else:
                self.model_preferences, self.preferences_error = None, None
                return
            self.model_preferences = preferences
            validate_preferences(preferences, self.catalog)
            if not path.exists():
                write_settings(path, {'version': 1, 'preferences': preferences}, forbidden=forbidden)
            self.preferences_error = None
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.model_preferences = preferences if isinstance(preferences, dict) else {}
            self.preferences_error = 'Model preferences: ' + str(exc) + ' Review selections and Save models.'

    def save_model_preferences(self, preferences):
        with self._preferences_lock:
            return self._save_model_preferences(preferences)

    def _save_model_preferences(self, preferences):
        try:
            status = self.job_status()
            if status['active'] is not False or status.get('uncertain'):
                raise ValueError('Model preferences are locked while execution is active or uncertain.')
            if not self.refresh_models()['ok']:
                raise ValueError(self.catalog_error)
            preferences = validate_preferences(preferences, self.catalog)
            write_settings(self.preferences_path, {'version': 1, 'preferences': preferences},
                           forbidden=(SOURCE,) + ((self.repo,) if self.repo else ()))
            self.model_preferences = preferences
            self.preferences_error = None
            return {'ok': True, 'message': 'Model preferences saved. Apply configuration to authorize these choices for the selected plan.'}
        except (OSError, ValueError, TypeError) as exc:
            return self._fail(str(exc))

    def refresh_models(self):
        with self._catalog_lock:
            return self._refresh_models()

    def _refresh_models(self):
        repo = self.repo
        try:
            models = validate_catalog(load_catalog(repo or SOURCE))
            if self.repo != repo:
                raise ValueError('Checkout changed during discovery. Refresh Codex models.')
            self.catalog = models
            self.catalog_error = None
            return {'ok': True, 'models': self.catalog}
        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
            if (getattr(exc, 'cleanup_confirmed', None) is False
                    or (getattr(exc, 'process_started', None) is True
                        and getattr(exc, 'cleanup_confirmed', None) is not True)):
                from auto_coding.repository_ownership import preserve_process_uncertainty
                if repo is not None:
                    preserve_process_uncertainty(repo, self.logs or self.runs_dir)
                self._launch_uncertain = True
            self.catalog = []
            self.catalog_error = (str(exc) if self.repo is None else 'Codex catalog unavailable. Check CLI installation, sign-in and configuration; refresh models.')
            return {'ok': False, 'error': self.catalog_error, 'models': []}

    def configuration_identity(self):
        check = self.preflight()
        if self.repo is None or self.plan is None:
            raise ValueError('Choose a checkout and JSON plan.')
        verify_imported_plan(self.plan)
        _, digest = load_tasks(self.plan)
        if self.plan.suffix.lower() != '.json' or check.get('errors'):
            raise ValueError('Choose a valid JSON plan and verified feature branch. ' + ' '.join(check.get('errors', [])))
        identity = {'repo': str(self.repo), 'plan': str(self.plan), 'plan_sha256': digest,
                    'branch': check['branch']}
        if self.workspace_selection is not None:
            identity['workspace'] = self.workspace_selection
        return identity

    def configuration_status(self):
        try:
            self._require_batch()
            identity = self.configuration_identity()
            validate_profile(self.configuration, self.catalog)
            if identity != self._configuration_identity:
                raise ValueError('Selection changed. Review and apply configuration.')
            check = self.preflight()
            if check.get('start_error'):
                raise ValueError(check['start_error'])
            if check.get('clean') is not True:
                raise ValueError('New launches require a clean checkout. Resume preserves saved task work.')
            return {'ready': True, 'reason': 'Configuration ready; audit approval is checked separately.'}
        except (OSError, ValueError, PilotError) as exc:
            return {'ready': False, 'reason': self.catalog_error or str(exc)}

    def apply_configuration(self, profile):
        with self._preferences_lock:
            return self._apply_configuration(profile)

    def _apply_configuration(self, profile):
        try:
            status = self.job_status()
            if status['active'] is not False or status.get('uncertain'):
                raise ValueError('Configuration is locked while execution is active or uncertain.')
            self._validate()
            identity = self.configuration_identity()
            if not self.refresh_models()['ok']:
                raise ValueError(self.catalog_error)
            profile = validate_profile(profile, self.catalog)
            self._validate()
            if self.configuration_identity() != identity:
                raise ValueError('Selection changed while checking models. Review and apply again.')
            # Controller-owned, non-secret storage; never write into the target.
            path = self.settings_path
            safe_path(path)
            if path.resolve().is_relative_to(self.repo) or path.resolve().is_relative_to(SOURCE):
                raise ValueError('Settings storage must be outside the target checkout.')
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_symlink():
                raise ValueError('Settings path must be a regular controller-owned file.')
            content = json.dumps({'identity': identity, 'profile': profile}, ensure_ascii=False)
            if len(content.encode('utf-8')) > MAX_SETTINGS_BYTES:
                raise ValueError('Configuration paths and goal exceed the 64 KiB settings limit.')
            temporary = path.with_name('desktop-settings-' + uuid.uuid4().hex + '.tmp')
            created = False
            try:
                with temporary.open('x', encoding='utf-8') as stream:
                    created = True
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                preferences = validate_preferences(model_preferences(profile), self.catalog)
                write_settings(self.preferences_path, {'version': 1, 'preferences': preferences},
                               forbidden=(SOURCE, self.repo))
                temporary.replace(path)
            finally:
                if created:
                    temporary.unlink(missing_ok=True)
            self.configuration, self._configuration_identity = profile, identity
            self.model_preferences, self.preferences_error = preferences, None
            return {'ok': True, 'message': 'Configuration ready. Return to Dashboard to audit.'}
        except (OSError, ValueError, PilotError) as exc:
            return self._fail(str(exc))

    def load_configuration(self):
        """Read authorization without a CLI probe; startup discovery is asynchronous."""
        try:
            path = self.settings_path
            if (path.resolve().is_relative_to(SOURCE)
                    or (self.repo is not None and path.resolve().is_relative_to(self.repo))):
                raise ValueError('Settings must be outside source and target checkouts.')
            saved = read_settings(path)
            if saved['identity'] == self.configuration_identity():
                self.configuration = dict(saved['profile'], effort_audit=saved['profile'].get('effort_audit', 'high'))
                if self.configuration != saved['profile']:
                    write_settings(path, dict(saved, profile=self.configuration), forbidden=(SOURCE, self.repo))
                self._configuration_identity = saved['identity']
        except (OSError, ValueError, KeyError, TypeError, PilotError):
            pass
        self.load_model_preferences()

    def checkout_busy(self, repo) -> bool:
        """Fail closed for a matching checkout's active or ambiguous run records."""
        try:
            if repository_busy(repo, self._legacy_runs_dir, selected_repo=self.repo,
                               selected_logs=self.logs, selected_activity=self._selected_checkout_busy):
                return True
            return any(self._stored_run_busy(repo, logs) for logs in self._run_directories())
        except (OSError, ValueError, TypeError, KeyError):
            return True

    def _selected_checkout_busy(self, repo) -> bool:
        """Adapt this controller's live state to the headless activity checker."""
        if self._launch_uncertain or self._selected_run_unknown() or self._selected_run_active():
            return True
        if self.process is not None and self.process.poll() is None:
            return True
        if self.logs:
            state = read_run(self.logs).get("state")
            if state and state.get("repo") == str(repo) and state.get("status") not in {"stopped", "completed"}:
                return True
        return False

    def _workspace_manager(self):
        manager = GitHubWorkspaceManager(active_check=self.checkout_busy,
            local_path=self.repo if self.repository and not managed_lock(self.repo) else None)
        manager.runs_dir = self.runs_dir
        return manager

    def _restore_workspace_selection(self):
        path = self.settings_path.with_name('workspace-selection.json')
        if not path.exists():
            return
        choice = read_settings(path)
        if choice.get('path') != str(self.repo):
            return
        manager = GitHubWorkspaceManager(local_path=self.repo)
        manager._verify(choice['repository'], self.repo, None)
        if (manager._status(self.repo)['branch'] == choice['branch']
                and choice.get('destination') == 'refs/heads/' + choice['branch']):
            manager._git(self.repo, 'merge-base', '--is-ancestor', choice['base_sha'], 'HEAD')
            self.repository, self.workspace_selection = choice['repository'], choice

    def select_github_ref(self, repository, name, source_ref, source_sha, *, create, confirm):
        status = self.job_status()
        if status['active'] is not False or status.get('uncertain'):
            raise ValueError('Repository selection is locked while active or uncertain.')
        if repository != self.repository:
            raise ValueError('Connect the selected repository first.')
        result = self._workspace_manager().select_ref(repository, name, source_ref, source_sha,
                                                     create=create, confirm=confirm)
        if not result.get('cancelled'):
            choice = result['selection']
            write_settings(self.settings_path.with_name('workspace-selection.json'), choice,
                           forbidden=(SOURCE, self.repo))
            self.workspace_selection = choice
            self._publication_consent = None
            self._configuration_identity = None
            self.logs = None  # An earlier audit cannot authorize this new selection.
        return {'ok': True, **result}

    def use_local_github(self, repository):
        """Associate the already selected local checkout without cloning or fetching."""
        from auto_coding.github_workspace import normalize_repository
        status = self.job_status()
        if status['active'] is not False or status.get('uncertain') or self.repo is None:
            raise ValueError('Select an idle local checkout first.')
        identity = normalize_repository(repository)[0]
        manager = GitHubWorkspaceManager(local_path=self.repo, active_check=self.checkout_busy)
        manager._verify(identity, self.repo, None)
        self.repository = identity
        self.workspace_selection = None
        self._publication_consent = None
        self._configuration_identity = None
        return {'ok': True, 'repository': identity, 'path': str(self.repo)}

    def publication_preference(self):
        path = self.settings_path.with_name('publication-preference.json')
        try:
            path = safe_path(path)
            if path.is_relative_to(SOURCE) or (self.repo and path.is_relative_to(self.repo)):
                return False
            saved = read_settings(path)
            return saved == {'version': 1, 'enabled': True}
        except (OSError, ValueError, TypeError):
            return False

    def save_publication_preference(self, enabled):
        try:
            status = self.job_status()
            if status['active'] is not False or status.get('uncertain'):
                raise ValueError('Publication preference is locked while active or uncertain.')
            if type(enabled) is not bool:
                raise ValueError('Publication preference must be a boolean.')
            write_settings(self.settings_path.with_name('publication-preference.json'),
                           {'version': 1, 'enabled': enabled},
                           forbidden=(SOURCE, *([self.repo] if self.repo else [])))
            self._publication_consent = None
            return {'ok': True, 'message': 'Preference saved. Exact native run authorization is still required.'}
        except (OSError, ValueError, TypeError) as exc:
            return {'ok': False, 'error': str(exc)}

    def publication_choice(self):
        if not self.repository or not self.repo:
            raise ValueError('Select a verified GitHub checkout before authorizing publication.')
        manager = self._workspace_manager()
        identity, _, repo, metadata, _ = manager._paths(self.repository)
        manager._verify(identity, repo, metadata)
        manager._publication_tree(repo)
        branch = manager._status(repo)['branch']
        manager._branch(repo, branch)
        sha = manager._git(repo, 'rev-parse', 'HEAD')
        for args in (('remote', 'get-url', '--all', 'origin'),
                     ('remote', 'get-url', '--push', '--all', 'origin')):
            from auto_coding.github_workspace import normalize_repository
            if normalize_repository(manager._git(repo, *args))[0] != identity:
                raise ValueError('Selected remote identity changed.')
        remote = manager.remote_head(repo, branch)
        return {'repository': identity, 'path': str(repo), 'branch': branch,
                'starting_head': sha, 'base_sha': (self.workspace_selection or {}).get('base_sha', sha),
                'source_ref': (self.workspace_selection or {}).get('source_ref', 'refs/heads/' + branch),
                'expected_remote': remote, 'final_only': True}

    @serialized_launch
    def retry_publication(self):
        """Retry only the saved publication; never launch A/B or a test process."""
        try:
            status = self.job_status()
            if status['active'] is not False or status.get('uncertain') or self.logs is None:
                raise ValueError('Publication retry requires an idle verified run.')
            self._workspace_manager()._idle(self.repo)
            state = plan_audit.read_json(self.logs / 'state.json', limit=16 * 1024 * 1024)
            config = state.get('auto_push') or {}
            if (not config.get('final_only') or state.get('repo') != str(self.repo)
                    or state.get('status') not in {'stopped', 'completed'}
                    or state.get('pending_checkpoint') or state.get('pending_review')
                    or not simple_run.final_evidence_valid(self.repo, self.logs, state)):
                raise ValueError('Publication retry requires the unchanged HEAD and valid full final receipt.')
            events = simple_run.EventLog(self.logs / 'events.jsonl', state['run_id'])
            if not simple_run.publish_approved(self.repo, state, self.logs / 'state.json', events, require_receipt=True):
                return self._fail('Not published. Local verified commits preserved; inspect publication diagnostics.')
            state['status'] = 'completed'
            state['current_task'] = None
            simple_run.save_json(self.logs / 'state.json', state)
            events.emit('controller', 'run_completed', 'success', evidence={'state': 'state.json'})
            return {'ok': True, 'published': True, 'message': 'Exact verified HEAD confirmed on the authorized remote branch.'}
        except (OSError, ValueError, KeyError, TypeError, PilotError) as exc:
            return self._fail(str(exc))

    def github(self, action, repository=None, **kwargs):
        try:
            if action not in {"list_repositories", "connect", "branches", "fetch", "create_branch", "checkout_branch", "push_eligibility", "push_approved"}:
                raise ValueError("Unsupported workspace operation.")
            manager = self._workspace_manager()
            if action == 'connect':
                manager.local_path = None
            if action == "list_repositories":
                return {"ok": True, **manager.list_repositories()}
            if action not in {"branches", "push_eligibility"}:
                status = self.job_status()
                if status["active"] is not False or status["uncertain"]:
                    raise ValueError("Cannot change projects while a job is active or uncertain.")
            if action != "connect" and repository != self.repository:
                raise ValueError("Connect this repository before changing its branches or publishing.")
            if action.startswith("push_"):
                kwargs["approved"] = self._approved_checkpoints()
            result = getattr(manager, action)(repository, **kwargs)
            if action == "connect":
                self.repo = Path(result["path"])
                self.repository = result["repository"]
                self.workspace_selection = None
                self._publication_consent = None
                self._restore_workspace_selection()
                self.load_configuration()
            return {"ok": True, **result}
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc), "code": getattr(exc, "code", "workspace")}

    def _approved_checkpoints(self):
        approved = {}
        paths = [logs / "state.json" for logs in self._run_directories()]
        if self.logs and self.logs / "state.json" not in paths:
            paths.append(self.logs / "state.json")
        for path in paths:
            try:
                if path.is_symlink():
                    continue
                state = json.loads(path.read_text(encoding="utf-8"))
                if state.get("repo") == str(self.repo) and state.get("status") in {"completed", "stopped"} and not state.get("pending_checkpoint"):
                    records = list(state.get('history', []))
                    if 'sandbox_correction' in state.get('final_verification', {}):
                        from auto_coding import sandbox_repair
                        if (not sandbox_repair.enabled(state)
                                or not simple_run.final_evidence_valid(self.repo, path.parent, state)):
                            continue
                        records += [item['record'] for item in state.get('sandbox_correction_checkpoints', [])]
                    for record in records:
                        if isinstance(record, dict) and isinstance(record.get("commit"), str):
                            approved[record["commit"]] = record
            except (OSError, ValueError, TypeError, AttributeError):
                continue
        return approved

    def select_repo(self, path: str | Path) -> dict:
        status = self.job_status()
        if status['active'] is not False or status.get('uncertain'):
            return self._fail('Cannot change selections while a job is active or uncertain.')
        try:
            repo = validate_repository_root(path, run_command=bounded_run)
            self.repo = repo
            self.repository = None
            self.workspace_selection = None
            self._publication_consent = None
            self._restore_workspace_selection()
            if self._configuration_identity and self._configuration_identity['repo'] != str(repo):
                self.catalog = []
                self.catalog_error = 'Checkout changed. Refresh Codex models and apply configuration.'
            self.load_configuration()
            self.error = None
            return {"ok": True, "path": str(repo), "error": None}
        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
            self.repo = None
            self.repository = None
            self.error = f"Repository validation failed: {exc}"
            return {"ok": False, "path": None, "error": self.error}

    def select_plan(self, path: str | Path) -> dict:
        status = self.job_status()
        if status['active'] is not False or status.get('uncertain'):
            return self._fail('Cannot change selections while a job is active or uncertain.')
        try:
            plan = Path(path).expanduser().resolve(strict=True)
            if not plan.is_file() or plan.suffix.lower() not in {".json", ".txt", ".md"}:
                raise ValueError("Select an existing .json, .txt, or .md plan file.")
            load_tasks(plan)
            if self._batch_required:
                plan = import_plan(self.batch, plan, (self.repo,) if self.repo else ())
            self.plan = plan
            self.load_configuration()
            self.error = None
            return {"ok": True, "path": str(plan), "error": None}
        except (OSError, UnicodeError, ValueError, PilotError, json.JSONDecodeError) as exc:
            self.plan = None
            self.error = f"Plan validation failed: {exc}"
            return {"ok": False, "path": None, "error": self.error}

    def select_logs(self, path: str | Path) -> dict:
        status = self.job_status()
        same_logs = self.logs is not None and Path(path).expanduser().resolve() == self.logs
        if (status['active'] is not False or status.get('uncertain')) and not (same_logs and self.process is None):
            return self._fail('Cannot change selections while a job is active or uncertain.')
        try:
            logs = Path(path).expanduser().resolve(strict=True)
            if not logs.is_dir(): raise ValueError("Select an existing run logs directory.")
            self.logs = logs
            return {"ok": True, "path": str(logs), "error": None}
        except (OSError, ValueError) as exc:
            self.logs = None
            self.error = f"Run logs selection failed: {exc}"
            return {"ok": False, "path": None, "error": self.error}

    def preflight(self) -> dict:
        """Read-only Git checks for display and launch confirmation."""
        metadata = self._read_metadata()
        result = launch_preflight(self.repo, self.runs_dir, run_command=bounded_run,
                                  other_active_run=self._other_active_run)
        if metadata and (metadata.get("repo") != str(self.repo) or metadata.get("plan") != str(self.plan)):
            result["resume_error"] = "Resume requires the original exact repository and plan paths saved in desktop-run.json."
        return result

    def _validate(self):
        self._require_batch()
        if self.repo is None or self.plan is None:
            raise ValueError("Select and validate a repository and plan first.")
        if self._batch_required and self.plan.parent != self.batch.selected / '01_Plans':
            raise ValueError('Select and import a plan into the saved batch before a new launch.')
        # Revalidate plan on launch; never trust stale UI validation.
        verify_imported_plan(self.plan)
        load_tasks(self.plan)
        check = self.preflight()
        if check["errors"]: raise ValueError(" ".join(check["errors"]))
        if check["clean"] is not True: raise ValueError("Working tree has staged or unstaged changes. Commit or discard them, then use a feature branch.")

    @serialized_launch
    def start_audit(self, model: str, goal: str = "", timeout: int = 300, *, correction=False) -> dict:
        """Launch the CLI audit only. Its ledger remains the sole verdict authority."""
        with self._lock:
            try:
                status = self.poll()
                if status["active"] is not False or status["uncertain"]:
                    raise ValueError("A job is active or uncertain; inspect its logs before launching an audit.")
                self._validate()
                if self.configuration is not None and (model != self.configuration['model_audit'] or goal != self.configuration['goal']):
                    raise ValueError('Audit must use the saved model and goal')
                authorized_context = self.automatic_audit_context() if correction else None
                tasks, _, identity, config = plan_audit.audit_inputs(
                    simple_run, self.plan, self.repo, model=model, effort=(self.configuration or {}).get("effort_audit", "high"), goal=goal, timeout=timeout,
                    controller_tests=False)
                ledger = plan_audit.ledger_path(self.repo, identity)
                if correction:
                    from auto_coding.plan_repair import session_ledger
                    self._require_batch()
                    if not self._batch_required:
                        raise ValueError("Correction requires a saved batch")
                    if session_ledger(self.repo, identity).exists():
                        raise ValueError("Correction session already reserved; no replay or automatic recovery")
                if ledger.exists():
                    prior = plan_audit.read_json(ledger)
                    if prior.get("status") != "completed":
                        raise ValueError("This one-shot audit is consumed or uncertain; inspect saved diagnostics. It cannot be repeated.")
                    directory = Path(prior["directory"])
                    evidence, _ = plan_audit.load_evidence(simple_run, directory, self.repo,
                        identity["plan_sha256"], [task["id"] for task in tasks])
                    if evidence["identity"] != identity:
                        raise ValueError("Existing audit identity differs from the selected inputs.")
                    self.logs = directory
                    return {"ok": True, "reused": True, "audit": self.audit_status()}
                if self.runs_dir == self.repo or self.runs_dir.is_relative_to(self.repo):
                    raise ValueError("Application run storage must be outside the target repository.")
                if self.repo == Path(simple_run.__file__).resolve().parents[2]:
                    raise ValueError("Select a separate target checkout; the live controller checkout cannot be audited.")
                check_audit_model(model, self.repo, effort=config["reasoning"])
                if correction and self.automatic_audit_context() != authorized_context:
                    raise ValueError("Correction configuration changed during preflight")
                self.runs_dir.mkdir(parents=True, exist_ok=True)
                # Stable launch intent prevents a second child even if the parent
                # crashes before the CLI reserves its authoritative audit ledger.
                logs = self._audit_launch_path(identity)
                try:
                    logs.mkdir(exist_ok=False)
                except FileExistsError:
                    raise ValueError(f"Audit launch already recorded; reopen {logs}. No automatic retry is allowed.") from None
                self.logs = logs
                simple_run.save_json(logs / "desktop-audit.json", {"identity": identity,
                    "configuration": config, "directory": str(logs / ("correction" if correction else "audit")),
                    "model_profile": dict(self.configuration) if self.configuration else None,
                    **({"correction": True, "settings_path": str(self.settings_path),
                        "saved_settings": authorized_context["saved"],
                        "batch_settings_path": str(self.batch.settings),
                        "saved_batch_settings": read_settings(self.batch.settings)} if correction else {})})
                self.process_history = []
                self.exit_code = None
                return launch_runner(self, repo=self.repo, plan=self.plan, logs=logs, attempts=1,
                    audit_options=dict(config, directory=logs / ("correction" if correction else "audit"),
                        **({"correction": True, "batch": self.batch.selected} if correction else {})), popen=Popen,
                    persist_metadata=self._metadata, reserve=reserve_job,
                    cancel=cancel_reservation, fail=self._fail)
            except (OSError, ValueError, KeyError, TypeError, PilotError) as exc:
                if (getattr(exc, "cleanup_confirmed", None) is False
                        or (getattr(exc, "process_started", None) is True
                            and getattr(exc, "cleanup_confirmed", None) is not True)):
                    from auto_coding.repository_ownership import preserve_process_uncertainty
                    preserve_process_uncertainty(self.repo, self.logs or self.runs_dir)
                    self._launch_uncertain = True
                return self._fail(str(exc))

    def start_correcting_audit(self, model: str, goal: str = "", timeout: int = 300):
        """Explicit bounded correction API; legacy start_audit remains one-shot."""
        return self.start_audit(model, goal, timeout, correction=True)

    def accept_corrected_plan(self):
        """Select only the exact validated revision, through ordinary Start gates.

        This explicit action never launches on recovery or from a historical result.
        """
        with self._lock:
            return self._accept_corrected_plan()

    def _accept_corrected_plan(self):
        try:
            plan, directory, _ = self._validated_corrected_plan()
            # Preserve the frozen profile while rebinding only the exact approved plan.
            self.plan = plan
            identity = self.configuration_identity()
            write_settings(self.settings_path, {'identity': identity, 'profile': self.configuration},
                           forbidden=(SOURCE, self.repo))
            self._configuration_identity = identity
            self.logs = directory
            return {'ok': True, 'plan': str(plan), 'audit': self.audit_status()}
        except (OSError, ValueError, KeyError, TypeError, PilotError) as exc:
            return self._fail(str(exc))

    def _validated_corrected_plan(self):
        """Read-only recovery validation, shared by presentation and acceptance."""
        status = self.poll()
        if status['active'] is not False or status['uncertain']:
            raise ValueError('Correction process is active or uncertain')
        intent = plan_audit.read_json(self.logs / 'desktop-audit.json')
        if intent.get('correction') is not True or intent['model_profile'] != self.configuration:
            raise ValueError('Correction configuration changed')
        if read_settings(self.settings_path) != intent['saved_settings']:
            raise ValueError('Saved correction configuration changed')
        session = plan_audit.read_json(self.logs / 'correction' / 'session.json', limit=512 * 1024)
        if (self.logs / 'correction-stop.json').exists() or (self.logs / 'correction' / 'STOP').exists():
            raise ValueError('Correction Stop revoked approval')
        if session['status'] != 'approved':
            raise ValueError('Correction has no approved revision')
        plan = safe_path(session['approved_plan'])
        directory = safe_path(session['approved_audit'])
        if (plan.parent != self.batch.selected / '01_Plans' or directory.parent != self.logs / 'correction'
                or plan != Path(session['revisions'][-1]['path'])):
            raise ValueError('Approved revision destination changed')
        tasks, fingerprint = load_tasks(plan)
        plan_audit.authorize(simple_run, directory, self.repo, fingerprint, tasks,
            session['identity']['verification_policy'], controller_tests=False)
        evidence, _ = plan_audit.load_evidence(simple_run, directory, self.repo, fingerprint,
            [task['id'] for task in tasks])
        return plan, directory, evidence

    def automatic_audit_context(self):
        """Snapshot saved inputs for a session-only automatic Start ticket.

        This grants no launch permission. Both the bridge and normal Start must
        still validate the completed audit and all ordinary launch gates.
        """
        if not self._batch_required:
            raise ValueError('Automatic Start requires a saved batch selection.')
        self._require_batch()
        batch = self.batch.require((self.repo,) if self.repo else ())
        if read_settings(self.batch.settings) != dict(
                parent=str(self.batch.parent), selected=str(self.batch.selected), id=batch['id']):
            raise ValueError('Saved batch selection changed. Review and Save the batch.')
        if (self.plan is None or self.plan.parent != self.batch.selected / '01_Plans'
                or not self.plan.name.startswith('Plan_')):
            raise ValueError('Automatic Start requires the immutable plan imported into the saved batch.')
        verify_imported_plan(self.plan)
        saved = read_settings(self.settings_path)
        if saved != {'identity': self._configuration_identity, 'profile': self.configuration}:
            raise ValueError('Saved configuration changed; review and apply configuration.')
        _, _, identity, config = plan_audit.audit_inputs(
            simple_run, self.plan, self.repo, model=self.configuration['model_audit'],
            effort=self.configuration.get('effort_audit', 'high'), goal=self.configuration['goal'], controller_tests=False)
        return {'identity': identity, 'configuration': config,
                'saved': saved, 'batch': str(self.batch.selected), 'batch_id': batch['id'],
                'plan': str(self.plan), 'runs': str(self.runs_dir)}

    def audit_status(self) -> dict:
        """Revalidate durable evidence independently of another run's availability.

        No verdict is cached: changed bytes/checkout/policy revoke permission on
        the next snapshot and again on launch. A busy run never deletes evidence.
        """
        result = {"status": "Idle", "identity": None, "report": None,
                  "verified": False, "start_approved": False, "audit_ready": False}
        try:
            if self.repo is None or self.plan is None:
                return result
            verify_imported_plan(self.plan)
            tasks, fingerprint = load_tasks(self.plan)
            if self.repo == Path(simple_run.__file__).resolve().parents[2]:
                raise ValueError("Select a separate target checkout; the live controller checkout cannot be audited.")
            directory = None
            intent = self.logs / "desktop-audit.json" if self.logs else None
            # An implementation run has its own saved approval binding. Never
            # turn that binding into permission to start a different new run.
            state = read_run(self.logs).get("state") if self.logs else None
            if state and "plan_audit" in state:
                manifest = plan_audit.read_json(self.logs / "run-manifest.json")
                plan_audit.verify_resume(simple_run, state, manifest, self.repo, fingerprint, tasks)
                simple_run.verify_resume_git(self.repo, state, manifest, tasks)
                if (state["repo"] != str(self.repo)
                        or simple_run.require_run_branch(self.repo) != manifest["branch"]
                        or simple_run.requested_verification(self.plan, fingerprint, None) != state["final_verification"]):
                    raise ValueError("Saved run repository, branch or verification policy changed")
                evidence, report = plan_audit.load_evidence(simple_run, state["plan_audit"]["directory"],
                    self.repo, fingerprint, [t["id"] for t in tasks])
                return dict(result, status="APPROVE", verified=True, identity=evidence["identity"],
                            configuration=evidence["configuration"], report=report,
                            directory=state["plan_audit"]["directory"], scope="resume")
            if self.logs and (self.logs / "audit-evidence.json").exists():
                directory = self.logs
                result["identity"] = plan_audit.read_json(directory / "audit-evidence.json", limit=512 * 1024)["identity"]
            elif intent and intent.exists():
                saved = plan_audit.read_json(intent)
                if saved.get('correction') is True:
                    session_path = self.logs / 'correction' / 'session.json'
                    session = plan_audit.read_json(session_path, limit=512 * 1024) if session_path.exists() else {'status': 'reserved'}
                    if session['status'] == 'approved':
                        _, directory, evidence = self._validated_corrected_plan()
                        return dict(result, status='APPROVE', verified=True, correction_ready=True,
                                    correction=session, directory=str(directory),
                                    identity=evidence['identity'], configuration=evidence['configuration'])
                    return dict(result, status='Correction ' + session['status'], correction=session,
                                audit_ready=False, directory=saved['directory'])
                directory = Path(saved["directory"]).resolve()
                if directory != self.logs / "audit":
                    raise ValueError("Audit directory differs from saved launch location")
                result.update(identity=saved["identity"], configuration=saved["configuration"])
            elif self.logs:
                return result

            # Uses exactly the CLI's identity and input checks, without a model
            # capability probe or any call to Codex. Model/goal cannot buy retries.
            _, _, identity, _ = plan_audit.audit_inputs(simple_run, self.plan, self.repo,
                model="identity-check", controller_tests=False)
            ledger = plan_audit.ledger_path(self.repo, identity)
            launch_logs = self._audit_launch_path(identity)
            consumed = ledger.exists() or launch_logs.exists()
            result["audit_ready"] = not consumed
            if ledger.exists():
                prior = plan_audit.read_json(ledger)
                directory = Path(prior["directory"]).resolve()
            elif directory is None and launch_logs.exists():
                directory = launch_logs / "audit"
            if directory is None:
                return result
            result["directory"] = str(directory)
            if not (directory / "audit-evidence.json").exists():
                result["status"] = "Unknown"
                if intent and intent.exists() and (self.process is not None and self.process.poll() is None
                                                   or self._selected_run_active()):
                    result["status"] = "Running"
                elif intent and intent.exists() and self.exit_code is not None:
                    result["status"] = "Infrastructure error"
                result["error"] = "No completed controller-owned audit evidence. Saved one-shot calls cannot be repeated."
                return result
            evidence, report = plan_audit.load_evidence(simple_run, directory, self.repo,
                fingerprint, [task["id"] for task in tasks])
            result.update(identity=evidence["identity"], configuration=evidence["configuration"], report=report)
            if self.configuration is not None:
                if (evidence['configuration']['model'] != self.configuration['model_audit']
                        or evidence['configuration']['reasoning'] != self.configuration.get('effort_audit', 'high')):
                    raise ValueError('Approved audit model/reasoning differs from selected profile')
                if 'correction_context' in evidence['configuration']:
                    session = plan_audit.read_json(Path(evidence['configuration']['correction_context']['session']) / 'session.json', limit=512 * 1024)
                    frozen = (session.get('authorization') or {}).get('model_profile')
                    if frozen is not None and frozen != self.configuration:
                        raise ValueError('Approved correction profile changed')
            if evidence["identity"] != identity or evidence["configuration"]["controller_tests"] is not False:
                raise ValueError("Audit target or verification configuration changed; audit the revised inputs")
            audit_intent = launch_logs / 'desktop-audit.json'
            if audit_intent.exists():
                snapshot = plan_audit.read_json(audit_intent).get('model_profile')
                if snapshot is not None and snapshot != self.configuration:
                    raise ValueError('Model configuration changed since audit. Restore the audited configuration or revise the plan for a new audit.')
            result["status"] = report["decision"]
            if report["decision"] == "APPROVE":
                plan_audit.authorize(simple_run, directory, self.repo, fingerprint, tasks,
                    identity["verification_policy"], controller_tests=False)
                result.update(verified=True, start_approved=True)
            else:
                result["error"] = "Revise the plan, then audit the exact revised bytes before starting."
            return result
        except (OSError, ValueError, KeyError, TypeError, PilotError) as exc:
            result.update(status="Unknown", verified=False, start_approved=False, error=str(exc))
            return result

    @staticmethod
    def _valid_pid(pid) -> bool:
        return run_lifecycle.valid_pid(pid)

    @staticmethod
    def _pid_active(pid) -> bool:
        if not DesktopController._valid_pid(pid): return False
        return run_lifecycle.pid_active(pid)

    def _run_directories(self):
        roots = [self._legacy_runs_dir, self.runs_dir, *self.locations.roots()]
        if self._batch_required and self.batch.selected:
            roots.append(self.batch.selected / '02_Audit')
        return run_directories(roots)

    def _audit_launch_path(self, identity):
        digest = plan_audit.digest(identity)
        # A parent crash can consume the desktop intent before the CLI ledger
        # exists. Saving another batch must never buy a second one-shot call.
        for logs in self._run_directories():
            if logs.name in {'Audit_' + digest, 'run-audit-' + digest}:
                return logs
        if self._batch_required:
            return self.batch.selected / '02_Audit' / ('Audit_' + digest)
        return self.runs_dir / ('run-audit-' + digest)

    def _stored_run_busy(self, repo, logs):
        def activity(target):
            recorded = read_run(logs)
            state = recorded.get('state')
            if state is None:
                return (logs / 'state.json').exists()
            if state.get('repo') != str(target):
                return False
            result = state.get('final_verification_result')
            return (state.get('status') not in {'stopped', 'completed', 'failed'}
                    or bool(recorded.get('summary', {}).get('execution_open'))
                    or isinstance(result, dict) and result.get('status') in {'prepared', 'running'})
        return repository_busy(repo, logs / '__no_runs__', selected_repo=repo,
                               selected_logs=logs, selected_activity=activity)

    def _other_active_run(self) -> bool:
        try:
            for logs in self._run_directories():
                if logs == self.logs:
                    continue  # Selected activity is checked independently.
                if self.repo is not None and self._stored_run_busy(self.repo, logs):
                    return True
            return False
        except (OSError, ValueError, TypeError, KeyError):
            return True

    def _selected_run_active(self) -> bool:
        """Check the selected run's own persisted child PID, wherever its logs live."""
        if self.logs is None:
            return False
        metadata = self.logs / "desktop-run.json"
        try:
            item = json.loads(metadata.read_text(encoding="utf-8"))
            if not isinstance(item, dict):
                return False
            if item.get("status") not in {"launching", "running"}:
                return False
            pid = item.get("pid")
        except (OSError, ValueError, TypeError):
            return False
        # A process handle is authoritative for jobs launched by this controller;
        # persisted PIDs cover runs reopened by another controller instance.
        own_pid = getattr(self.process, "pid", None)
        return pid != own_pid and self._pid_active(pid)

    def _selected_run_unknown(self) -> bool:
        """An active launch record without a valid PID must not be treated as idle."""
        item = self._read_metadata()
        return bool(self._metadata_error or (item and item.get("status") in {"launching", "running"}
                    and not self._valid_pid(item.get("pid"))))

    @serialized_launch
    def start(self, attempts: int = 3, auto_push: bool = False, *, start_guard=None) -> dict:
        with self._lock:
            if self.process is not None and self.process.poll() is None:
                return self._fail("A desktop run is already active.")
            try:
                if self._launch_uncertain or self._selected_run_unknown():
                    raise ValueError("The selected run has unresolved launch status and may still be active. Inspect its process and logs before starting another run.")
                if self._selected_run_active():
                    raise ValueError("The selected run's child process is still active. Wait for it to stop before resuming.")
                if self._other_active_run(): raise ValueError("An earlier desktop run is still active. Reopen its logs and wait for it to stop.")
                self._validate()
                if auto_push and self._publication_consent != self.publication_choice():
                    raise ValueError('Publication requires native consent for this exact repository, destination and starting commit.')
                if type(auto_push) is not bool or (auto_push and not self.repository):
                    raise ValueError("Auto-push requires an explicitly selected managed GitHub repository.")
                if not 1 <= attempts <= 10: raise ValueError("Attempts must be between 1 and 10.")
                # Reject containment before creation so failed START cannot dirty
                # the target checkout.
                runs_dir = self.runs_dir.resolve(strict=False)
                if runs_dir == self.repo or runs_dir.is_relative_to(self.repo):
                    raise ValueError("Application run storage must be outside the target repository.")
                approval = self.audit_status()
                if not approval.get("start_approved"):
                    raise ValueError(approval.get("error") or "Start requires a verified APPROVE audit for these exact inputs.")
                approved_audit = approval["directory"]
                runs_dir.mkdir(parents=True, exist_ok=True)
                logs = runs_dir / (("Run_" if self._batch_required else "run-") + uuid.uuid4().hex)
                logs.mkdir(exist_ok=False)
                self.logs = logs
                self.process_history = []
                self.exit_code = None
                self._metadata(logs)
                return self._launch(attempts, False, auto_push=auto_push,
                                    approved_audit=approved_audit, start_guard=start_guard)
            except (OSError, ValueError, PilotError) as exc:
                return self._fail(str(exc))

    @serialized_launch
    def resume(self, attempts: int = 3) -> dict:
        with self._lock:
            if self.logs and (self.logs / "desktop-audit.json").exists():
                return self._fail("One-shot audits cannot be resumed or repeated. Inspect the audit report and diagnostics.")
            if self.process is not None and self.process.poll() is None:
                return self._fail("A desktop run is already active.")
            try:
                if self._selected_run_active():
                    raise ValueError("The selected run's child process is still active. Wait for it to stop before resuming.")
                if self._selected_run_unknown() and not self._launch_uncertain:
                    raise ValueError("Run launch status is unknown or desktop-run.json is corrupt. Inspect the process and logs before resuming.")
                if self._other_active_run(): raise ValueError("An earlier desktop run is still active. Reopen its logs and wait for it to stop.")
                if self.repo is None or self.plan is None or self.logs is None:
                    raise ValueError("Select the original repository, plan, and existing run logs first.")
                if not 1 <= attempts <= 10:
                    raise ValueError("Attempts must be between 1 and 10.")
                verify_imported_plan(self.plan)
                _, plan_sha = load_tasks(self.plan)
                # Resume permits dirty/staged work for runner reconciliation, but keeps branch gate.
                check = self.preflight()
                if check["errors"]: raise ValueError(" ".join(check["errors"]))
                snapshot = read_run(self.logs)
                state = snapshot.get("state")
                if self._launch_uncertain:
                    raise ValueError("The previous launch could not persist its child PID. Check whether the runner is still active before retrying; automatic resume is blocked.")
                metadata = self._read_metadata()
                if check["resume_error"]: raise ValueError(check["resume_error"])
                if metadata and metadata.get("status") in {"launching", "running"} and not self._pid_active(metadata.get("pid")):
                    raise ValueError("Run metadata indicates a launch whose child status is unknown. Inspect the run before resuming.")
                if not state or (state.get("status") != "stopped" and not (
                        state.get("auto_push") and state.get("status") == "checkpointing")):
                    raise ValueError("Resume requires a stopped run or an interrupted auto-push checkpoint.")
                if state.get("plan_sha256") != plan_sha or state.get("repo") != str(self.repo):
                    raise ValueError("Resume plan or repository mismatch; select the original plan and repository.")
                return self._launch(attempts, True)
            except (OSError, ValueError, KeyError, TypeError, PilotError) as exc:
                return self._fail(str(exc))

    def _launch(self, attempts: int, resume: bool, auto_push: bool = False, approved_audit=None,
                start_guard=None) -> dict:
        config = None
        if resume:
            config = read_run(self.logs).get("state", {}).get("auto_push")
        elif auto_push:
            config = {"repository": self.repository, "branch": self.preflight()["branch"]}
            if self._publication_consent:
                config = dict(self._publication_consent, launch_id=self.logs.name)
                self._publication_consent = None
        profile = self.saved_model_profile() if resume else self.configuration
        if profile:
            if not self.refresh_models()['ok']:
                raise ValueError(self.catalog_error)
            validate_profile(profile, self.catalog)
            if not resume:
                simple_run.save_json(self.logs / 'desktop-models.json', profile)
        spawn = Popen
        if start_guard is not None:
            def spawn(*args, **kwargs):
                # Keep the existing launcher's reservation/metadata cleanup on
                # cancellation, including Stop during controller preflight.
                try:
                    with start_guard():
                        return Popen(*args, **kwargs)
                except Exception as exc:
                    raise OSError(str(exc)) from exc
        return launch_runner(self, repo=self.repo, plan=self.plan, logs=self.logs, attempts=attempts,
                             model_options=profile,
                             resume=resume, publication=config, approved_audit=approved_audit, popen=spawn, persist_metadata=self._metadata,
                             reserve=reserve_job, cancel=cancel_reservation, fail=self._fail)

    def saved_model_profile(self):
        """Compare the launch profile with both durable engine identity records."""
        profile_path = self.logs / 'desktop-models.json'
        if not profile_path.exists():
            original = (read_run(self.logs).get('state') or {}).get('model_profile')
            if self.configuration or (isinstance(original, dict) and any(original.values())):
                raise ValueError('Saved run has no authorized model profile; cannot adopt new selections.')
            return None
        if profile_path.is_symlink():
            raise ValueError('Saved model profile must be a regular file.')
        profile = plan_audit.read_json(profile_path)
        requested = {key: profile[source] for key, source in
                     [('model_a', 'model_a'), ('model_b', 'model_b'),
                      ('reasoning_a', 'effort_a'), ('reasoning_b', 'effort_b')]}
        state = read_run(self.logs).get('state') or {}
        manifest = plan_audit.read_json(self.logs / 'run-manifest.json')
        if state.get('model_profile') != requested or manifest.get('model_profile') != requested:
            raise ValueError('Saved model profile differs from original run state/manifest authorization.')
        binding = state.get('plan_audit')
        if binding:
            evidence = plan_audit.read_json(Path(binding['directory']) / 'audit-evidence.json', limit=512 * 1024)
            if (plan_audit.digest(evidence) != binding['evidence_sha256']
                    or evidence['configuration']['model'] != profile['model_audit']
                    or evidence['configuration']['reasoning'] != profile.get('effort_audit', 'high')):
                raise ValueError('Saved audit model/reasoning differs from original authorization')
        return profile

    def _read_metadata(self):
        value, self._metadata_error = run_lifecycle.read_launch_metadata(self.logs)
        return value

    def _metadata(self, logs: Path, pid: int | None = None, status: str = "stopped"):
        run_lifecycle.write_launch_metadata(logs, repo=self.repo, plan=self.plan, pid=pid,
                                           status=status, process_history=self.process_history)

    def _fail(self, message: str) -> dict:
        self.error = message
        return {"ok": False, "error": message}

    def poll(self) -> dict:
        if self.process is not None:
            code = self.process.poll()
            if code is not None:
                self.exit_code = code
                self.process = None
                self.process_history.append({"exit_code": code, "launch_warning": self.error,
                    "message": (f"Runner stopped with exit code {code}; inspect state.json and events.jsonl."
                                if code != 0 else "Runner process exited with code 0; durable state determines the run outcome.")})
                if self.logs:
                    try:
                        self._metadata(self.logs, status="stopped")
                        self._launch_uncertain = False
                    except OSError as exc:
                        self.error = f"Runner exited with code {code}, but desktop metadata could not be updated: {exc}. Inspect state.json and events.jsonl."
                if code != 0:
                    self.error = f"Runner stopped with exit code {code}; inspect state.json and events.jsonl."
        elif self._detached_pid is not None and not self._pid_active(self._detached_pid):
            self.error = "The previously launched child is no longer running; durable run state was left unchanged. Inspect state.json and events.jsonl."
            self._detached_pid = None
            if self.logs:
                try:
                    self._metadata(self.logs, status="stopped")
                except OSError as exc:
                    self.error += f" Desktop metadata could not be updated: {exc}."
        # A reopened launch with no valid persisted PID is neither confirmed
        # running nor confirmed stopped. Do not tell the dashboard it is idle:
        # use JSON null for active and surface an explicit actionable warning.
        recorded = read_run(self.logs) if self.logs else {}
        state = recorded.get("state") or {}
        metadata = self._read_metadata()
        cli_unknown = (self.process is None and self._detached_pid is None and metadata is None
                       and bool(state) and (state.get("status") not in ("stopped", "completed", "failed")
                       or recorded.get("summary", {}).get("execution_open")
                       or (isinstance(state.get("final_verification_result"), dict)
                           and state["final_verification_result"].get("status") in ("prepared", "running"))))
        uncertain = self._launch_uncertain or self._selected_run_unknown() or cli_unknown
        if uncertain and self.process is None and self._detached_pid is None:
            active = None
            if not self.error:
                self.error = self._metadata_error or ("Run process status is unknown: no confirmed child activity is available. "
                              "The runner may still be active. "
                              "Inspect the process and logs before starting or resuming.")
        else:
            active = self.process is not None or (self._detached_pid is not None and self._pid_active(self._detached_pid))
        # A durable result cannot prove that an active/unknown child is idle.
        outcome = ("unknown" if uncertain or active is None else "active" if active else
                   (state or {}).get("status", "unavailable"))
        stop = {"stop_identity": None, "stop_requested": False}
        if self.logs and state:
            try:
                stop["stop_identity"] = stop_control.identity(self.logs)
                stop["stop_requested"] = stop_control.pending(self.logs) is not None
            except (OSError, ValueError, KeyError, TypeError) as exc:
                stop["stop_error"] = str(exc)
        if self.logs and not state and (self.logs / 'desktop-audit.json').exists():
            try:
                intent = plan_audit.read_json(self.logs / 'desktop-audit.json')
                if intent.get('correction') is True:
                    stop['stop_identity'] = self._correction_stop_identity(intent)
                    marker = self.logs / 'correction-stop.json'
                    stop['stop_requested'] = marker.exists()
                    if marker.exists() and plan_audit.read_json(marker) != stop['stop_identity']:
                        raise ValueError('Correction Stop identity changed')
            except (OSError, ValueError, KeyError, TypeError) as exc:
                stop['stop_error'] = str(exc)
        return {**stop, "active": active, "uncertain": uncertain, "outcome": outcome,
                "process_history": list(self.process_history),
                "exit_code": self.exit_code, "error": self.error}

    def _correction_stop_identity(self, intent):
        return {'run_id': 'correction-' + plan_audit.digest(intent), 'generation': 0,
                'logs': str(self.logs), 'repo': str(self.repo),
                'plan_sha256': intent['identity']['plan_sha256']}

    def stop_after_task(self, expected) -> dict:
        with self._lock:
            try:
                status = self.poll()
                intent = self.logs / 'desktop-audit.json' if self.logs else None
                if intent is not None and intent.exists() and plan_audit.read_json(intent).get('correction') is True:
                    if status['active'] is False and not status['uncertain']:
                        raise ValueError('No active correction to stop')
                    binding = self._correction_stop_identity(plan_audit.read_json(intent))
                    if expected != binding:
                        raise ValueError('Selected correction changed; refresh before requesting Stop')
                    marker = safe_path(self.logs / 'correction-stop.json')
                    try:
                        with marker.open('x', encoding='utf-8') as stream:
                            json.dump(binding, stream)
                            stream.flush()
                            os.fsync(stream.fileno())
                    except FileExistsError:
                        pass
                    if plan_audit.read_json(marker) != binding:
                        raise ValueError('Correction Stop record changed')
                    return {'ok': True, 'stop_requested': True, 'identity': binding}
                # Unknown CLI activity may receive a cooperative request, but it
                # never authorizes process cleanup, lock removal or resume.
                if status["active"] is False and not status["uncertain"]:
                    if not self.logs or not stop_control.pending(self.logs):
                        raise ValueError("No active run to stop.")
                record = stop_control.request(self.logs, expected)
                return {"ok": True, "stop_requested": True, "identity": record}
            except (OSError, ValueError, KeyError, TypeError) as exc:
                return self._fail(str(exc))

    def snapshot(self) -> dict:
        self.poll()
        data = read_run(self.logs) if self.logs else read_run(Path("." ) / "__missing_run_logs__")
        data["controller"] = {"repo": str(self.repo) if self.repo else None, "plan": str(self.plan) if self.plan else None,
                               "logs": str(self.logs) if self.logs else None, **self.poll()}
        return data

    def selected_paths(self) -> dict:
        """Return the paths currently selected by the desktop UI."""
        return {"repo": str(self.repo) if self.repo else None,
                "plan": str(self.plan) if self.plan else None,
                "logs": str(self.logs) if self.logs else None}

    def job_status(self) -> dict:
        """Return current process activity, exit code, and readable controller error."""
        return self.poll()

    def reopen(self, logs: str | Path) -> dict:
        result = self.select_logs(logs)
        if not result["ok"]: return result
        self.repository = None
        self.error = None
        self._launch_uncertain = False
        self._detached_pid = None
        self.process_history = []
        self.exit_code = None
        # CLI logs use the same state and manifest, without desktop metadata.
        # Recover the target for display; selecting the original plan remains
        # necessary for resume authorization when its path was never persisted.
        recorded = read_run(self.logs).get("state") or {}
        self.repo = Path(recorded["repo"]) if isinstance(recorded.get("repo"), str) and recorded["repo"] else None
        self.plan = None
        # CLI-produced audit directories have no desktop launch metadata. Their
        # identity supplies only the target; select the exact plan for validation.
        if (self.logs / "audit-evidence.json").is_file():
            try:
                evidence = plan_audit.read_json(self.logs / "audit-evidence.json", limit=512 * 1024)
                self.repo = Path(evidence["identity"]["target"]["repo"])
            except (OSError, ValueError, KeyError, TypeError) as exc:
                return self._fail(f"Cannot load audit evidence: {exc}")
        try:
            value = self._read_metadata()
            if self._metadata_error:
                self._launch_uncertain = True
                self.error = self._metadata_error + ". Child status is unknown; inspect before retrying."
            if value is None: raise ValueError("No usable desktop metadata")
            self.process_history = [item for item in value.get("process_history", [])
                                    if isinstance(item, dict)] if isinstance(value.get("process_history", []), list) else []
            self.exit_code = next((item["exit_code"] for item in reversed(self.process_history)
                                   if type(item.get("exit_code")) is int), None)
            self.repo, self.plan = Path(value["repo"]), Path(value["plan"])
            if managed_lock(self.repo):
                try:
                    identity = json.loads(self.repo.with_suffix(".json").read_text(encoding="utf-8"))["repository"]
                    manager = self._workspace_manager()
                    _, _, managed_repo, metadata, _ = manager._paths(identity)
                    if managed_repo == self.repo:
                        manager._verify(identity, self.repo, metadata)
                        self.repository = identity
                except (OSError, ValueError, KeyError, TypeError):
                    self.repository = None
            in_flight = value.get("status") in {"launching", "running"}
            pid = value.get("pid")
            # Never monitor a historical PID from a stopped run: it may have
            # been recycled for an unrelated application.
            self._detached_pid = pid if in_flight and self._valid_pid(pid) else None
            self._launch_uncertain = in_flight and self._detached_pid is None
            self.error = None
            if self._launch_uncertain:
                self.error = ("Run launch status is unknown: no valid child PID was saved. "
                              "The runner may still be active; inspect it before retrying.")
        except (OSError, ValueError, KeyError, TypeError):
            pass
        self.load_configuration()
        return {"ok": True, "path": str(self.logs), "error": None,
                "warning": self.error if self._launch_uncertain else None}
