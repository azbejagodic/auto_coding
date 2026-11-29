"""GitHub checkout service. No credentials or raw subprocess diagnostics are persisted."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
import uuid
from functools import wraps
from auto_coding.process_runner import bounded_run, OutputLimitExceeded, MAX_CAPTURE_BYTES
from auto_coding.repository_activity import repository_busy
from auto_coding.test_process_safety import assert_test_process_safe
from auto_coding.repository_ownership import (managed_lock, execution_lock,
    assert_process_safe, preserve_process_uncertainty)
from auto_coding.sensitive_paths import is_sensitive_path, changed_paths, CHANGE_PATH_OPTIONS
from auto_coding.launch_preflight import validate_feature_branch, parse_protected_branches, PROTECTED_BRANCH_KEY


_uncertain_process = ContextVar("autocoding_uncertain_process", default=None)


def mark_process_uncertain():
    """Retain the current job gate when subprocess descendants may survive."""
    marker = _uncertain_process.get()
    if marker is not None:
        if callable(marker):
            marker()
        else:
            marker.touch()


def serialized_launch(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        lock = execution_lock(self.repo)
        try:
            if lock:
                with checkout_lock(lock):
                    return method(self, *args, **kwargs)
            return method(self, *args, **kwargs)
        except WorkspaceError as exc:
            return self._fail(str(exc))
    return wrapped


def reserve_job(repo):
    """Reserve under the checkout operation lock, before creating a child."""
    assert_test_process_safe(repo)
    assert_process_safe(repo)
    path = execution_lock(repo, ".job.lock")
    if path is None:
        return None
    try:
        path.mkdir()
    except FileExistsError:
        raise WorkspaceError("busy", "An Auto-Coding runner is active or uncertain for this checkout.") from None
    token = uuid.uuid4().hex
    # Failure to persist ownership deliberately leaves an uncertain reservation.
    (path / "reservation").write_text(token, encoding="ascii")
    return token


def cancel_reservation(repo, token):
    """Release an unclaimed reservation when execution is known not to have begun."""
    if token is None:
        return
    path = execution_lock(repo, ".job.lock")
    if path is None:
        return
    try:
        assert_test_process_safe(repo)
        assert_process_safe(repo)
        (path / "uncertain").lstat()
    except FileNotFoundError:
        pass
    except OSError:
        return  # Uncertainty cannot authorize releasing even a matching token.
    else:
        return
    reservation = path / "reservation"
    try:
        owner = reservation.read_text(encoding="ascii")
    except FileNotFoundError:
        return  # Already claimed or released; never remove another job's lock.
    if owner == token:
        reservation.unlink()
        path.rmdir()


def managed_job(method):
    @wraps(method)
    def wrapped(plan, repo, logs, **kwargs):
        assert_test_process_safe(repo)
        assert_process_safe(repo)
        lock = execution_lock(repo)
        if not lock:
            return method(plan, repo, logs, **kwargs)
        job_path = execution_lock(repo, ".job.lock")
        # A newly spawned desktop child can arrive before its parent finishes
        # persisting the launch PID. Wait briefly for that lock handoff.
        deadline = time.monotonic() + 10
        while True:
            operation = checkout_lock(lock)
            try:
                operation.__enter__()
                break
            except WorkspaceError:
                if (lock / "uncertain").exists() or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        try:
            assert_process_safe(repo)
            token = os.environ.get("AUTOCODING_JOB_RESERVATION")
            reservation = job_path / "reservation"
            if (token and re.fullmatch(r"[0-9a-f]{32}", token)
                    and reservation.is_file()
                    and reservation.read_text(encoding="ascii") == token):
                # Claim once, while serialized with all launches/branch changes.
                reservation.unlink()
            else:
                try:
                    job_path.mkdir()
                except FileExistsError:
                    raise WorkspaceError("busy", "An Auto-Coding runner is active or uncertain for this checkout.") from None
        finally:
            operation.__exit__(None, None, None)
        defaults = method.__kwdefaults__ or {}
        uncertain = False
        def keep_uncertain():
            nonlocal uncertain
            uncertain = True  # An I/O failure must never authorize gate release.
            try:
                preserve_process_uncertainty(repo, logs)
            finally:
                (job_path / "uncertain").touch()

        if "execute" in defaults:
            execute = kwargs.get("execute", defaults["execute"])
            # Preserve executor identity so reviewer preflight recognizes the real runner.
            @wraps(execute)
            def tracked_execute(*args, **options):
                try:
                    result = execute(*args, **options)
                except BaseException as exc:
                    cleanup = getattr(exc, "cleanup_confirmed", None)
                    if cleanup is not True and not (cleanup is None and getattr(exc, "process_started", None) is False):
                        keep_uncertain()
                    raise
                cleanup = getattr(result, "cleanup_confirmed", None)
                if (cleanup is not None and cleanup is not True) or (result[2] and cleanup is not True):
                    keep_uncertain()
                return result
            kwargs["execute"] = tracked_execute
        tracking = _uncertain_process.set(keep_uncertain)
        try:
            return method(plan, repo, logs, **kwargs)
        finally:
            _uncertain_process.reset(tracking)
            if not uncertain and not (job_path / "uncertain").exists():
                job_path.rmdir()
    return wrapped


class WorkspaceError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def storage_root(config_dir=None):
    if config_dir is not None:
        return Path(config_dir).expanduser().resolve() / "AutoCoding"
    if os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]).resolve() / "AutoCoding"
    # Portable hosts must explicitly select a per-user configuration directory.
    if os.environ.get("AUTOCODING_CONFIG_DIR"):
        return Path(os.environ["AUTOCODING_CONFIG_DIR"]).expanduser().resolve() / "AutoCoding"
    raise WorkspaceError("configuration", "Set AUTOCODING_CONFIG_DIR to a per-user configuration directory.")


def normalize_repository(value):
    if not isinstance(value, str):
        raise WorkspaceError("invalid_repository", "Use a GitHub OWNER/REPO or supported GitHub URL.")
    match = re.fullmatch(r"(?:(https://github\.com/)|(git@github\.com:))?([A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?)/([A-Za-z0-9_.-]{1,104})", value, re.ASCII)
    if not match:
        raise WorkspaceError("invalid_repository", "Use a GitHub OWNER/REPO or supported GitHub URL.")
    owner, repo = match[3], match[4]
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not repo or len(repo) > 100 or repo in {".", ".."} or "--" in owner:
        raise WorkspaceError("invalid_repository", "Invalid GitHub repository name.")
    identity = f"{owner}/{repo}".lower()
    return identity, (f"git@github.com:{identity}.git" if match[2] else f"https://github.com/{identity}.git")


@contextmanager
def checkout_lock(path):
    """Atomic across processes; abandoned locks deliberately require inspection."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.mkdir()
    except FileExistsError:
        raise WorkspaceError("busy", "Checkout operation is active or uncertain; inspect its workspace lock.") from None
    tracking = _uncertain_process.set(path / "uncertain")
    try:
        yield
    finally:
        _uncertain_process.reset(tracking)
        # A timed-out/interrupted Git process may leave hooks or filters alive.
        # Keep the same cross-process gate used by branch changes and launches;
        # neither a retry nor a new manager instance can establish quiescence.
        if not (path / "uncertain").exists():
            path.rmdir()


class GitHubWorkspaceManager:
    def __init__(self, config_dir=None, *, active_check=None, run_command=None, local_path=None):
        self.root = storage_root(config_dir)
        self.workspaces = self.root / "workspaces"
        self.runs_dir = self.root / "runs"
        self.active_check = active_check
        self.run_command = run_command or bounded_run
        self.local_path = Path(local_path).resolve() if local_path is not None else None

    def _command(self, argv, cwd=None, allowed=(0,), *, preserve=False, input_text=None):
        env = os.environ.copy()
        env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
        try:
            # Git emits UTF-8 paths and refs even on Windows ACP locales.
            options = {'input': input_text} if input_text is not None else {}
            result = self.run_command(argv, cwd=cwd, capture_output=True, text=True,
                                      encoding="utf-8", errors="surrogateescape" if argv[0] == "git" else "replace",
                                      shell=False, timeout=120, env=env, **options)
        except FileNotFoundError:
            raise WorkspaceError("unavailable", "Required command is unavailable.") from None
        except subprocess.TimeoutExpired as exc:
            if getattr(exc, "cleanup_confirmed", False) is not True:
                mark_process_uncertain()
            raise WorkspaceError("network", "Command failed or timed out; inspect connectivity.") from None
        except OutputLimitExceeded as exc:
            if getattr(exc, "cleanup_confirmed", False) is not True:
                mark_process_uncertain()
            raise WorkspaceError("output_limit", "Command output exceeded the safe capture limit; inspect the checkout.") from None
        except OSError as exc:
            if getattr(exc, "cleanup_confirmed", None) is False:
                mark_process_uncertain()
            raise WorkspaceError("network", "Command failed or timed out; inspect connectivity.") from None
        except BaseException as exc:
            if getattr(exc, "cleanup_confirmed", False) is not True:
                mark_process_uncertain()
            raise
        # Injected command runners retain their existing interface, but their
        # results must obey the same completeness rule as the production runner.
        if (len((result.stdout or "").encode("utf-8", errors="surrogateescape"))
                + len((result.stderr or "").encode("utf-8", errors="surrogateescape")) > MAX_CAPTURE_BYTES):
            mark_process_uncertain()
            raise WorkspaceError("output_limit", "Command output exceeded the safe capture limit; inspect the checkout.")
        if result.returncode not in allowed:
            # Never return command arguments, URLs or raw diagnostics (which may contain tokens).
            diagnostic = (result.stderr or "").lower()
            code = "authentication" if any(s in diagnostic for s in ("authentication", "permission denied", "could not read username", "repository not found", "403", "401")) else "git"
            if any(s in diagnostic for s in ("resolve host", "connect to", "network", "timed out")):
                code = "network"
            if any(s in diagnostic for s in ("non-fast-forward", "fetch first", "[rejected]")):
                raise WorkspaceError("non_fast_forward", "Remote branch changed. Fetch and review it before retrying; automatic merge and force push are disabled.")
            messages = {"authentication": "GitHub access failed. Authenticate Git and check repository permissions, then retry.",
                        "network": "Cannot reach GitHub. Check your network connection, then retry."}
            raise WorkspaceError(code, messages.get(code, "Git operation failed. Check authentication, connectivity and repository access."))
        return result.stdout if preserve else result.stdout.strip()

    def _git(self, repo, *args):
        return self._command(["git", *args], repo)

    def _paths(self, value):
        identity, url = normalize_repository(value)
        if self.local_path is not None:
            return identity, url, self.local_path, None, execution_lock(self.local_path)
        key = hashlib.sha256(identity.encode()).hexdigest()
        self.workspaces.mkdir(parents=True, exist_ok=True)
        path = self.workspaces / key
        if path.is_symlink() or path.resolve() != self.workspaces.resolve() / key:
            raise WorkspaceError("collision", "Managed checkout path is redirected.")
        return identity, url, path, self.workspaces / (key + ".json"), self.workspaces / (key + ".lock")

    def _verify_metadata(self, identity, metadata):
        if metadata.is_symlink():
            raise ValueError()
        value = json.loads(metadata.read_text(encoding="utf-8"))
        if value != {"repository": identity, "schema": 1}:
            raise ValueError()

    def _verify(self, identity, repo, metadata):
        try:
            from auto_coding.batch_storage import SOURCE
            if repo.resolve() == SOURCE.resolve():
                raise ValueError()
            if metadata is not None:
                self._verify_metadata(identity, metadata)
            if (repo / ".git").is_symlink() or not (repo / ".git").is_dir():
                raise ValueError()
            if Path(self._git(repo, "rev-parse", "--show-toplevel")).resolve() != repo.resolve():
                raise ValueError()
            origin, _ = normalize_repository(self._git(repo, "remote", "get-url", "--all", "origin"))
            if origin != identity:
                raise ValueError()
        except (OSError, ValueError):
            raise WorkspaceError("origin_mismatch", "Checkout metadata or origin does not match; directory left untouched.") from None

    def connect(self, repository):
        identity, url, repo, metadata, lock = self._paths(repository)
        with checkout_lock(lock):
            if repo.exists() or repo.is_symlink():
                self._verify(identity, repo, metadata)
            else:
                # Persist only identity before cloning. A failed attempt never
                # occupies the final checkout path, so ordinary retries work.
                if metadata.exists() or metadata.is_symlink():
                    try:
                        self._verify_metadata(identity, metadata)
                    except (OSError, ValueError):
                        raise WorkspaceError("origin_mismatch", "Checkout metadata does not match; directory left untouched.") from None
                else:
                    with metadata.open("x", encoding="utf-8") as stream:
                        json.dump({"repository": identity, "schema": 1}, stream)
                attempt = self.workspaces / (repo.name + ".clone-" + uuid.uuid4().hex)
                attempt.mkdir()
                checkout = attempt / "checkout"
                self._command(["git", "clone", "--origin", "origin", "--", url, str(checkout)])
                self._verify(identity, checkout, metadata)
                # Never replace/adopt an unrelated destination, even an empty
                # directory. Windows rename also refuses an existing target.
                if repo.exists() or repo.is_symlink():
                    raise WorkspaceError("collision", "Managed checkout directory already exists; left untouched.")
                checkout.rename(repo)
                attempt.rmdir()
            return {"repository": identity, "path": str(repo), **self._status(repo)}

    reopen = connect

    def _status(self, repo):
        return {"branch": self._git(repo, "branch", "--show-current") or None,
                "clean": not bool(self._git(repo, "status", "--porcelain", "--untracked-files=all"))}

    def branches(self, repository):
        identity, _, repo, metadata, lock = self._paths(repository)
        with checkout_lock(lock):
            self._verify(identity, repo, metadata)
            return {**self._status(repo), "refs": self._exact_refs(repo),
                    "local": self._git(repo, "for-each-ref", "--format=%(refname:strip=2)", "refs/heads/").splitlines(),
                    "remote": self._git(repo, "for-each-ref", "--format=%(refname:strip=2)", "refs/remotes/origin/").splitlines()}

    def fetch(self, repository):
        identity, _, repo, metadata, lock = self._paths(repository)
        with checkout_lock(lock):
            self._verify(identity, repo, metadata)
            self._idle(repo)
            self._git(repo, "fetch", "--no-tags", "origin", "+refs/heads/*:refs/remotes/origin/*")
            return self._status(repo)

    def _idle(self, repo):
        if execution_lock(repo, ".job.lock").exists():
            raise WorkspaceError("active_job", "An Auto-Coding runner is active or uncertain for this checkout.")
        if self.active_check is not None and self.active_check(repo) is not False:
            raise WorkspaceError("active_job", "An Auto-Coding job is active or uncertain for this checkout.")
        # Include legacy desktop storage and any externally selected run via callback.
        for root in (self.runs_dir, Path.home() / "AutoCoding-Runs"):
            if repository_busy(repo, root):
                raise WorkspaceError("active_job", "An Auto-Coding job is active or uncertain for this checkout.")
        self._publication_tree(repo)

    def _exact_refs(self, repo):
        raw = self._git(repo, "for-each-ref", "--format=%(refname) %(objectname) %(symref)",
                        "refs/heads/", "refs/remotes/")
        result = []
        for line in raw.splitlines():
            fields = line.split()
            if len(fields) == 2 and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", fields[1]):
                # Tags, symbolic remote HEAD and abbreviated names are never selections.
                result.append({"ref": fields[0], "sha": fields[1]})
        return result

    def select_ref(self, repository, name, source_ref, source_sha, *, create=True, confirm=None):
        """Confirm a literal ref under the checkout gate, then revalidate before switching.

        Only the native bridge supplies the callable. Browser confirmation flags
        are deliberately not part of this API. No network operation chooses a base.
        """
        identity, _, repo, metadata, lock = self._paths(repository)
        with checkout_lock(lock):
            self._verify(identity, repo, metadata)
            self._idle(repo)
            self._branch(repo, name)
            selected = {"ref": source_ref, "sha": source_sha}
            if selected not in self._exact_refs(repo):
                raise WorkspaceError("stale_ref", "Choose an available fully qualified ref and its exact current commit.")
            self._git(repo, "cat-file", "-e", source_sha + "^{commit}")
            refs = self._exact_refs(repo)
            destination = "refs/heads/" + name
            remote_selection = (not create and source_ref.startswith('refs/remotes/') and source_ref.split('/', 3)[-1] == name
                                and not any(item['ref'] == destination for item in refs))
            if create or remote_selection:
                # Windows ref files and directory prefixes collide case-insensitively.
                target = name.casefold()
                for item in refs:
                    if remote_selection and item['ref'] == source_ref:
                        continue
                    existing = item["ref"].split("/", 2)[2]
                    if item["ref"].startswith("refs/remotes/"):
                        existing = item["ref"].split("/", 3)[-1]
                    existing = existing.casefold()
                    if target == existing or target.startswith(existing + "/") or existing.startswith(target + "/"):
                        raise WorkspaceError("branch_exists", "Branch name collides with an existing local or remote branch.")
            elif source_ref != destination and not remote_selection:
                raise WorkspaceError("ambiguous_ref", "Select the exact local destination ref for an existing branch.")
            before = {"head": self._git(repo, "rev-parse", "HEAD"), **self._status(repo)}
            choice = {"repository": identity, "path": str(repo), "source_ref": source_ref,
                      "base_sha": source_sha, "branch": name, "destination": destination,
                      "create": create, "starting_head": before["head"]}
            if not callable(confirm):
                raise WorkspaceError("confirmation", "A trusted native confirmation is required.")
            if confirm(dict(choice)) is not True:
                return {"cancelled": True}
            self._verify(identity, repo, metadata)
            self._idle(repo)
            if (selected not in self._exact_refs(repo)
                    or before != {"head": self._git(repo, "rev-parse", "HEAD"), **self._status(repo)}
                    or refs != self._exact_refs(repo)):
                raise WorkspaceError("stale_ref", "Refs or checkout changed during confirmation; select and confirm again.")
            self._branch(repo, name)
            if create or remote_selection:
                # Verify source and create destination in one Git transaction.
                # An intervening source change or destination creation fails
                # without overwriting any ref, including Windows collisions.
                self._command(['git', '-c', 'core.hooksPath=' + os.devnull, 'update-ref', '--stdin', '-z'], repo,
                    input_text=f'start\0verify {source_ref}\0{source_sha}\0create {destination}\0{source_sha}\0prepare\0commit\0')
                self._git(repo, 'switch', '--no-guess', name)
            else:
                self._git(repo, "switch", "--no-guess", name)
            if self._git(repo, "rev-parse", "HEAD") != source_sha:
                raise WorkspaceError("stale_ref", "Selected commit changed; launch is blocked.")
            if selected not in self._exact_refs(repo):
                raise WorkspaceError('stale_ref', 'Source ref changed while switching; selection was not saved.')
            return {**self._status(repo), "selection": choice}

    def _publication_tree(self, repo):
        assert_test_process_safe(repo)
        assert_process_safe(repo)
        if not self._status(repo)["clean"]:
            raise WorkspaceError("dirty", "Commit or discard uncommitted changes before changing branches or publishing.")
        for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "REBASE_HEAD", "rebase-merge", "rebase-apply", "sequencer", "BISECT_START", "index.lock", "HEAD.lock"):
            path = Path(self._git(repo, "rev-parse", "--git-path", marker))
            if not path.is_absolute():
                path = repo / path
            if path.exists():
                raise WorkspaceError("git_operation", "An unresolved Git operation blocks branch changes.")

    def _branch(self, repo, name):
        if not isinstance(name, str) or not name or name.startswith("-") or name.lower() in {"main", "master"}:
            raise WorkspaceError("invalid_branch", "Choose a safe feature branch name; main/master are protected.")
        try:
            protected = parse_protected_branches(self._command(
                ["git", "config", "--local", "--null", "--get-all", PROTECTED_BRANCH_KEY], repo,
                allowed=(0, 1), preserve=True))
            for protected_name in protected:
                if protected_name.startswith("-"):
                    raise ValueError("Configured protected branch name is not a valid literal Git branch")
                self._git(repo, "check-ref-format", "refs/heads/" + protected_name)
            validate_feature_branch(name, protected_branches=protected)
        except ValueError as exc:
            raise WorkspaceError("invalid_branch", str(exc)) from exc
        self._git(repo, "check-ref-format", "refs/heads/" + name)
        if any(re.fullmatch(r'(?i)(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?', part)
               or part.endswith(('.', ' ')) or any(c in part for c in '<>:"\\|?*') for part in name.split('/')):
            raise WorkspaceError('invalid_branch', 'Branch name is not safe for a Windows checkout.')
        default = self._command(['git', 'symbolic-ref', '--quiet', 'refs/remotes/origin/HEAD'],
                                repo, allowed=(0, 1))
        if default.casefold() == ('refs/remotes/origin/' + name).casefold():
            raise WorkspaceError('invalid_branch', 'The remote default branch is protected as a destination.')

    def create_branch(self, repository, name, *, base="main", confirmed_base=False):
        identity, _, repo, metadata, lock = self._paths(repository)
        with checkout_lock(lock):
            self._verify(identity, repo, metadata)
            self._idle(repo)
            self._branch(repo, name)
            if base != "main" and confirmed_base is not True:
                raise WorkspaceError("confirmation", "An alternate base requires explicit user confirmation.")
            if not isinstance(base, str) or base.startswith("-"):
                raise WorkspaceError("invalid_branch", "Invalid base branch.")
            self._git(repo, "check-ref-format", "refs/heads/" + base)
            self._git(repo, "fetch", "--no-tags", "origin", "+refs/heads/*:refs/remotes/origin/*")
            # An explicit refspec must succeed: wildcard fetch alone could leave
            # a stale origin/main behind when upstream has deleted that branch.
            self._git(repo, "fetch", "--no-tags", "origin", f"+refs/heads/{base}:refs/remotes/origin/{base}")
            self._idle(repo)
            refs = self._git(repo, "for-each-ref", "--format=%(refname)", "refs/heads/", "refs/remotes/origin/").splitlines()
            if "refs/heads/" + name in refs or "refs/remotes/origin/" + name in refs:
                raise WorkspaceError("branch_exists", "Branch already exists; select it or choose a new feature name.")
            commit = self._git(repo, "rev-parse", "--verify", f"refs/remotes/origin/{base}^{{commit}}")
            self._git(repo, "switch", "--no-track", "-c", name, commit)
            return self._status(repo)

    def checkout_branch(self, repository, name):
        identity, _, repo, metadata, lock = self._paths(repository)
        with checkout_lock(lock):
            self._verify(identity, repo, metadata)
            self._idle(repo)
            self._branch(repo, name)
            refs = self._git(repo, "for-each-ref", "--format=%(refname)", "refs/heads/", "refs/remotes/origin/").splitlines()
            if "refs/heads/" + name in refs:
                self._git(repo, "switch", "--no-guess", name)
            elif "refs/remotes/origin/" + name in refs:
                self._git(repo, "switch", "-c", name, "--track", "origin/" + name)
            else:
                raise WorkspaceError("missing_branch", "Branch is not available; fetch or create a feature branch.")
            return self._status(repo)

    def list_repositories(self):
        try:
            self._command(["gh", "auth", "status"])
            raw = self._command(["gh", "repo", "list", "--limit", "100", "--json", "nameWithOwner"])
            return {"available": True, "repositories": [normalize_repository(item["nameWithOwner"])[0] for item in json.loads(raw)]}
        except (WorkspaceError, ValueError, TypeError, KeyError):
            return {"available": False, "repositories": [], "message": "GitHub discovery unavailable or disconnected. Authenticate with gh auth login or your Git credential manager and retry; local checkout remains usable."}

    def _push_check(self, identity, repo, approved, *, runner_owned=False, allow_published=False,
                    reconcile_only=False, starting_head=None):
        if not runner_owned:
            self._idle(repo)
        elif not reconcile_only:
            self._publication_tree(repo)
        branch = self._status(repo)["branch"]
        self._branch(repo, branch)
        push_origin, _ = normalize_repository(self._git(repo, "remote", "get-url", "--push", "--all", "origin"))
        if push_origin != identity:
            raise WorkspaceError("origin_mismatch", "Push origin does not match the selected GitHub repository.")
        refs = self._git(repo, "for-each-ref", "--format=%(refname)", "refs/remotes/origin/").splitlines()
        target = "refs/remotes/origin/" + branch
        if starting_head:
            target = starting_head
        elif target not in refs:
            target = next((ref for ref in ("refs/remotes/origin/main", "refs/remotes/origin/master") if ref in refs), None)
            if target is None:
                raise WorkspaceError("approval", "No reviewed remote base is available. Fetch the repository before publishing.")
            target = self._git(repo, "merge-base", "HEAD", target)
        if self._git(repo, "merge-base", "HEAD", target) != self._git(repo, "rev-parse", target):
            raise WorkspaceError("non_fast_forward", "Remote branch diverged. Fetch and review before publishing; no automatic merge.")
        commits = self._git(repo, "rev-list", "--reverse", target + "..HEAD").splitlines()
        if not commits and allow_published:
            commits = [self._git(repo, "rev-parse", "HEAD")]
        if not commits:
            raise WorkspaceError("approval", "No unpublished approved checkpoints on this branch.")
        from auto_coding.simple_run import is_generated_path
        for commit in commits:
            record = approved.get(commit, {})
            review = record.get("review")
            if (not isinstance(review, dict) or review.get("decision") != "APPROVED" or review.get("issues") != []
                    or not record.get("diff_sha256")):
                raise WorkspaceError("approval", "Every unpublished commit needs a recorded approved checkpoint. Older or manual commits require review.")
            if record.get("branch") not in (None, branch):
                raise WorkspaceError("approval", "Checkpoint approval belongs to a different feature branch.")
            parents = self._git(repo, "rev-list", "--parents", "-n", "1", commit).split()
            if parents != [commit, record.get("base_head")]:
                raise WorkspaceError("approval", "Checkpoint parent differs from its approval; inspect before publishing.")
            try:
                names = changed_paths(self._git(repo, "diff-tree", "--root", "--no-commit-id", "-r", *CHANGE_PATH_OPTIONS, commit))
            except ValueError as exc:
                raise WorkspaceError("approval", "Could not safely enumerate checkpoint change paths.") from exc
            for name in names:
                if is_generated_path(name) or is_sensitive_path(name):
                    raise WorkspaceError("sensitive", f"Generated or sensitive file blocks publication: {name}; inspect locally.")
            patch = self._command(["git", "show", "--format=", "--binary", "--no-ext-diff", commit], repo, preserve=True)
            if hashlib.sha256(patch.encode("utf-8", errors="surrogateescape")).hexdigest() != record["diff_sha256"]:
                raise WorkspaceError("approval", "Checkpoint bytes differ from the approved patch; inspect before publishing.")
        return {"eligible": True, "branch": branch, "commits": len(commits), "reason": "Approved local checkpoints can be published. Remote state is rechecked on push."}

    def remote_head(self, repo, branch):
        self._branch(repo, branch)
        default = self._git(repo, 'ls-remote', '--symref', 'origin', 'HEAD')
        defaults = [line.split()[1] for line in default.splitlines() if line.startswith('ref: ')]
        if len(defaults) != 1:
            raise WorkspaceError('unconfirmed', 'Remote default branch could not be verified; publication blocked.')
        if defaults[0].casefold() == ('refs/heads/' + branch).casefold():
            raise WorkspaceError('invalid_branch', 'Remote default branch is protected as a publication destination.')
        raw = self._git(repo, 'ls-remote', '--heads', 'origin', 'refs/heads/' + branch)
        if not raw:
            return None
        fields = raw.split()
        if (len(fields) != 2 or fields[1] != 'refs/heads/' + branch
                or not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', fields[0])):
            raise WorkspaceError('unconfirmed', 'Remote ref response is ambiguous; publication blocked.')
        return fields[0]

    def _inspect_outgoing(self, repo, sha, remote_sha):
        """Inspect complete outgoing history and objects, including deleted content.

        Known credential signatures are conservative detection, not a promise
        that arbitrary secrets can be identified. Missing objects fail closed.
        """
        from auto_coding.simple_run import is_generated_path
        from auto_coding.batch_storage import FOLDERS
        from auto_coding.diagnostic_export import STANDARD, ATTEMPT, RECEIPTS, RESULT, SANDBOX
        evidence_names = set(STANDARD) | set(RECEIPTS) | {
            'batch.json', 'desktop-settings.json', 'batch-settings.json', 'model-preferences.json',
            'workspace-selection.json', 'publication-authorization.json', 'publication-preference.json'}
        evidence_dirs = {name.casefold() for name in FOLDERS}
        def prohibited(name):
            parts = name.replace('\\', '/').casefold().split('/')
            filename = parts[-1]
            return (is_sensitive_path(name) or is_generated_path(name)
                    or any(part in evidence_dirs or SANDBOX.fullmatch(part) for part in parts)
                    or filename in evidence_names or ATTEMPT.fullmatch(filename) or RESULT.fullmatch(filename)
                    or filename.endswith(('.log', '.jsonl'))
                    or (filename.endswith('.zip') and 'diagnostic' in filename)
                    or re.fullmatch(r'plan_[0-9a-f]{32}_[0-9a-f]{64}.*', filename))
        grafts = Path(self._git(repo, 'rev-parse', '--git-path', 'info/grafts'))
        if not grafts.is_absolute():
            grafts = repo / grafts
        if (self._git(repo, 'rev-parse', '--is-shallow-repository') != 'false'
                or self._git(repo, 'for-each-ref', '--format=%(refname)', 'refs/replace/')
                or grafts.exists() or os.environ.get('GIT_REPLACE_REF_BASE')):
            raise WorkspaceError('history', 'Shallow or replaced history is ambiguous; publication blocked.')
        raw = self._git(repo, 'ls-remote', '--heads', 'origin')
        exclusions = []
        for line in raw.splitlines():
            fields = line.split()
            if (len(fields) != 2 or not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', fields[0])
                    or not fields[1].startswith('refs/heads/')):
                raise WorkspaceError('history', 'Remote history is ambiguous; inspect before publication.')
            self._git(repo, 'cat-file', '-e', fields[0] + '^{commit}')
            exclusions.append('^' + fields[0])
        if remote_sha and '^' + remote_sha not in exclusions:
            raise WorkspaceError('remote_race', 'Remote changed while checking outgoing history.')
        commits = self._git(repo, 'rev-list', '--reverse', sha, *exclusions).splitlines()
        secret = re.compile(r'(?i)(?:\bgh[pousr]_[\w]+|\bgithub_pat_[\w]+'
                            r'|\bsk-[\w-]+|\bAKIA[A-Z0-9]{16}\b'
                            r'|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'
                            r'|https?://[^/\s@]+@|\bBearer\s+[^\s\"\x27]+'
                            r'|(?:password|api[_-]?key|access[_-]?token|secret)\s*[=:]\s*[\"\x27]?[^\s\"\x27]{8,})')
        for commit in commits:
            parents = self._git(repo, 'rev-list', '--parents', '-n', '1', commit).split()
            if len(parents) > 2:
                raise WorkspaceError('history', 'Outgoing merge history requires inspection; automatic publication blocked.')
            try:
                names = changed_paths(self._git(repo, 'diff-tree', '--root', '--no-commit-id', '-r',
                                                *CHANGE_PATH_OPTIONS, commit))
            except ValueError:
                raise WorkspaceError('history', 'Outgoing history paths are incomplete.') from None
            if any(prohibited(name) for name in names):
                raise WorkspaceError('sensitive', 'Outgoing history contains prohibited evidence or sensitive paths; inspect locally.')
        objects = self._git(repo, 'rev-list', '--objects', '--no-object-names', sha, *exclusions).splitlines()
        for oid in objects:
            if not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', oid):
                raise WorkspaceError('history', 'Outgoing object enumeration is ambiguous.')
            kind = self._git(repo, 'cat-file', '-t', oid)
            if kind in {'blob', 'commit'}:
                body = self._command(['git', 'cat-file', kind, oid], repo, preserve=True)
                if secret.search(body):
                    raise WorkspaceError('sensitive', 'Known credential signature in outgoing history; inspect locally.')

    def publish_checkpoint(self, repo, identity, branch, sha, approved, *, authorization=None, reconcile_only=False):
        """Synchronous publication by the coordinator owning the checkout job gate."""
        assert_test_process_safe(repo)
        assert_process_safe(repo)
        self._branch(repo, branch)
        if self._status(repo)["branch"] != branch or self._git(repo, "rev-parse", "HEAD") != sha:
            raise WorkspaceError("checkpoint", "Selected branch or checkpoint changed; inspect before Retry Push.")
        # Verify origin before making any network request. Never persist URLs or diagnostics.
        for args in (("remote", "get-url", "--all", "origin"),
                     ("remote", "get-url", "--push", "--all", "origin")):
            if normalize_repository(self._git(repo, *args))[0] != identity:
                raise WorkspaceError("origin_mismatch", "Origin differs from the selected repository.")
        if authorization:
            if (authorization.get('repository') != identity or authorization.get('branch') != branch
                    or authorization.get('path') != str(Path(repo).resolve())):
                raise WorkspaceError('authorization', 'Publication differs from native run authorization.')
            remote_sha = self.remote_head(repo, branch)
            if remote_sha not in (authorization.get('expected_remote'), sha):
                raise WorkspaceError('remote_race', 'Destination changed since authorization; local commits preserved.')
            self._publication_tree(repo)
            if remote_sha and remote_sha != sha:
                self._git(repo, 'merge-base', '--is-ancestor', remote_sha, sha)
            self._git(repo, 'merge-base', '--is-ancestor', authorization['starting_head'], sha)
            self._git(repo, 'merge-base', '--is-ancestor', authorization['base_sha'], authorization['starting_head'])
            self._inspect_outgoing(repo, sha, remote_sha)
        else:
            self._git(repo, "fetch", "--prune", "--no-tags", "origin", "+refs/heads/*:refs/remotes/origin/*")
            remote_sha = self.remote_head(repo, branch)
            self._inspect_outgoing(repo, sha, remote_sha)
        # A later unfinished task may have legitimate staged/unstaged changes.
        # Observing an already published checkpoint must preserve those changes;
        # approval/origin/lineage checks still apply, and any actual push below
        # requires the normal clean-tree and Git-operation validation.
        self._push_check(identity, repo, approved, runner_owned=True, allow_published=True,
                         reconcile_only=remote_sha == sha,
                         starting_head=authorization.get('starting_head') if authorization else None)
        if remote_sha != sha:
            if reconcile_only:
                raise WorkspaceError('retry_limit', 'Publication push retry limit reached; local commits preserved.')
            # Repeat the clean HEAD, identity and destination checks immediately
            # before the one literal refspec. Git also enforces fast-forward at
            # the server; force options are never used.
            self._publication_tree(repo)
            if self._git(repo, 'rev-parse', 'HEAD') != sha or self._status(repo)['branch'] != branch:
                raise WorkspaceError('checkpoint', 'Checkout changed before publication.')
            if normalize_repository(self._git(repo, 'remote', 'get-url', '--push', '--all', 'origin'))[0] != identity:
                raise WorkspaceError('origin_mismatch', 'Push identity changed before publication.')
            if self.remote_head(repo, branch) != remote_sha:
                raise WorkspaceError('remote_race', 'Remote changed before publication; local commits preserved.')
            self._git(repo, "-c", "core.hooksPath=" + os.devnull,
                      "-c", "push.followTags=false", "-c", "push.recurseSubmodules=no",
                      "-c", "remote.origin.mirror=false", "-c", "push.gpgSign=false",
                      "push", "origin", sha + ":refs/heads/" + branch)
            remote_sha = self.remote_head(repo, branch)
        if remote_sha != sha:
            raise WorkspaceError("unconfirmed", "Remote checkpoint could not be confirmed. Retry Push.")

    def push_eligibility(self, repository, approved):
        identity, _, repo, metadata, lock = self._paths(repository)
        with checkout_lock(lock):
            self._verify(identity, repo, metadata)
            return self._push_check(identity, repo, approved)

    def push_approved(self, repository, approved):
        identity, _, repo, metadata, lock = self._paths(repository)
        with checkout_lock(lock):
            self._verify(identity, repo, metadata)
            check = self._push_check(identity, repo, approved)
            sha = self._git(repo, 'rev-parse', 'HEAD')
            self.publish_checkpoint(repo, identity, check['branch'], sha, approved)
            return {"published": True, "branch": check["branch"], "message": "Approved checkpoints published to the feature branch. No merge to main."}
