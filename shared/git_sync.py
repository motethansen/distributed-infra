"""Small stdlib-only helpers to pull/commit/push a git repo safely.

Never force pushes, never resets, never drops a local commit. A conflicted rebase is aborted so the working tree is
left as it was, and every failure is raised (never merely logged) so the caller can tell the human.
`run` is injectable (default subprocess.run) like the other git helpers in shared/scrum_flow.py.
"""
from __future__ import annotations

import os
import subprocess
from typing import Iterable


class GitSyncError(RuntimeError):
    """Raised when a git operation fails."""

    def __init__(self, message: str, stderr: str = "") -> None:
        super().__init__(message)
        self.stderr = stderr


class PushFailedError(GitSyncError):
    """Raised when a push still fails after all retry attempts."""

    def __init__(self, message: str, attempts: int, last_stderr: str = "") -> None:
        super().__init__(message, stderr=last_stderr)
        self.attempts = attempts
        self.last_stderr = last_stderr


def _git(repo_dir, *args: str, run=subprocess.run) -> subprocess.CompletedProcess:
    return run(["git", "-C", str(repo_dir), *args], capture_output=True, text=True, timeout=60)


def _stderr_of(proc) -> str:
    return (proc.stderr or "").strip()


def has_remote(repo_dir, remote: str = "origin", run=subprocess.run) -> bool:
    return _git(repo_dir, "remote", "get-url", remote, run=run).returncode == 0


def current_branch(repo_dir, run=subprocess.run) -> str:
    proc = _git(repo_dir, "rev-parse", "--abbrev-ref", "HEAD", run=run)
    branch = (proc.stdout or "").strip()
    if proc.returncode != 0 or not branch or branch == "HEAD":
        raise GitSyncError("Could not determine current branch (detached HEAD?)", _stderr_of(proc))
    return branch


def _rebase_in_progress(repo_dir, run=subprocess.run) -> bool:
    for name in ("rebase-merge", "rebase-apply"):
        proc = _git(repo_dir, "rev-parse", "--git-path", name, run=run)
        if proc.returncode == 0:
            path = proc.stdout.strip()
            if path and os.path.exists(path if os.path.isabs(path) else os.path.join(str(repo_dir), path)):
                return True
    return False


def pull_rebase(repo_dir, remote: str = "origin", branch: str | None = None, run=subprocess.run) -> None:
    """`git pull --rebase --autostash <remote> [<branch>]` (no branch: the checkout's upstream); a conflicted rebase
    is aborted and raised. --autostash because the caller only guarantees ITS file is clean, not the whole tree."""
    proc = _git(repo_dir, "pull", "--rebase", "--autostash", "-q", remote, *([branch] if branch else []), run=run)
    if proc.returncode == 0:
        return
    stderr = _stderr_of(proc)
    if _rebase_in_progress(repo_dir, run=run):
        abort = _git(repo_dir, "rebase", "--abort", run=run)
        if abort.returncode != 0:
            stderr = (stderr + "\n[git_sync] 'git rebase --abort' also failed: " + _stderr_of(abort)).strip()
    raise GitSyncError(f"git pull --rebase {remote} {branch or 'HEAD'} failed", stderr)


_REJECTED = ("rejected", "non-fast-forward", "fetch first", "failed to push some refs", "updates were rejected")


def _push_rejected(proc) -> bool:
    if proc.returncode == 0:
        return False
    combined = f"{proc.stdout or ''}\n{proc.stderr or ''}".lower()
    return any(m in combined for m in _REJECTED)


def push_with_retry(repo_dir, remote: str = "origin", branch: str | None = None, max_attempts: int = 3,
                    run=subprocess.run) -> int:
    """Push HEAD to <remote>/<branch> (no branch: the same-named one); after a rejected push, pull --rebase and push again. Returns the number of
    push attempts used. Raises PushFailedError when it still fails (a non-rejection failure, e.g. a bad remote,
    is not retried)."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    last_stderr = ""
    for attempt in range(1, max_attempts + 1):
        proc = _git(repo_dir, "push", "-q", remote, f"HEAD:{branch}" if branch else "HEAD", run=run)
        if proc.returncode == 0:
            return attempt
        last_stderr = _stderr_of(proc)
        if not _push_rejected(proc):
            raise PushFailedError(f"git push {remote} {branch or 'HEAD'} failed (attempt {attempt})", attempt, last_stderr)
        if attempt == max_attempts:
            break
        try:
            pull_rebase(repo_dir, remote=remote, branch=branch, run=run)
        except GitSyncError as exc:
            raise PushFailedError(f"git push {remote} {branch or 'HEAD'} rejected; pull --rebase failed", attempt,
                                  (last_stderr + "\n" + exc.stderr).strip()) from exc
    raise PushFailedError(f"git push {remote} {branch or 'HEAD'} still rejected after {max_attempts} attempts",
                          max_attempts, last_stderr)


def commit_and_push(repo_dir, paths: Iterable[str], message: str, remote: str = "origin", branch: str | None = None,
                    max_attempts: int = 3, run=subprocess.run) -> int:
    """Stage `paths`, commit only them, then push with retry. Returns the push attempts used."""
    path_list = list(paths)
    if not path_list:
        raise ValueError("paths must be non-empty")
    add = _git(repo_dir, "add", "--", *path_list, run=run)
    if add.returncode != 0:
        raise GitSyncError("git add failed", _stderr_of(add))
    commit = _git(repo_dir, "commit", "-q", "-m", message, "--", *path_list, run=run)
    if commit.returncode != 0:
        raise GitSyncError("git commit failed", _stderr_of(commit) or (commit.stdout or "").strip())
    return push_with_retry(repo_dir, remote=remote, branch=branch, max_attempts=max_attempts, run=run)
