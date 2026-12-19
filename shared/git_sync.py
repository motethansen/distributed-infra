"""Small stdlib-only helpers to pull/commit/push a git repo safely.

Never force pushes and never drops a local commit it did not just make: undo_last_commit takes back only the commit its
caller made a moment ago, so the edit can be redone on fresher text. A conflicted rebase is aborted so the working tree
is left as it was, and every failure is raised (never merely logged) so the caller can tell the human.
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

    def __init__(self, message: str, attempts: int, last_stderr: str = "", rejected: bool = False) -> None:
        super().__init__(message, stderr=last_stderr)
        self.attempts = attempts
        self.last_stderr = last_stderr
        self.rejected = rejected          # True: the remote refused because it moved on (worth redoing), not a bad remote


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


def _dirty_tracked_paths(repo_dir, run=subprocess.run) -> set:
    """Tracked files with uncommitted changes (a rename lists both names)."""
    proc = _git(repo_dir, "status", "--porcelain", "-z", "--untracked-files=no", run=run)
    entries = (proc.stdout or "").split("\0")
    paths, i = set(), 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        paths.add(entry[3:])
        if entry[0] in "RC" and i < len(entries):
            paths.add(entries[i])
            i += 1
    return paths


def _incoming_paths(repo_dir, remote: str, branch: str | None, run=subprocess.run) -> set:
    """Files the remote changed since our last common commit, after fetching it."""
    fetch = _git(repo_dir, "fetch", "-q", remote, *([branch] if branch else []), run=run)
    if fetch.returncode != 0:
        raise GitSyncError(f"git fetch {remote} failed", _stderr_of(fetch))
    diff = _git(repo_dir, "diff", "--name-only", "-z", f"HEAD...{'FETCH_HEAD' if branch else '@{u}'}", run=run)
    return {p for p in (diff.stdout or "").split("\0") if p} if diff.returncode == 0 else set()


def pull_rebase(repo_dir, remote: str = "origin", branch: str | None = None, run=subprocess.run) -> None:
    """`git pull --rebase --autostash <remote> [<branch>]` (no branch: the checkout's upstream); a conflicted rebase
    is aborted and raised. --autostash because the caller only guarantees ITS file is clean, not the whole tree, but
    git reports success when the stash cannot be put back and leaves conflict markers in the file. So when an
    uncommitted file is one the remote also changed, nothing is pulled and GitSyncError names the files."""
    dirty = _dirty_tracked_paths(repo_dir, run=run)
    if dirty:
        clash = sorted(dirty & _incoming_paths(repo_dir, remote, branch, run=run))
        if clash:
            raise GitSyncError("uncommitted changes in file(s) the remote also changed: " + ", ".join(clash)
                               + "; commit or stash them first, nothing was pulled")
    proc = _git(repo_dir, "pull", "--rebase", "--autostash", "-q", remote, *([branch] if branch else []), run=run)
    if proc.returncode == 0:
        return
    stderr = _stderr_of(proc)
    if _rebase_in_progress(repo_dir, run=run):
        abort = _git(repo_dir, "rebase", "--abort", run=run)
        if abort.returncode != 0:
            stderr = (stderr + "\n[git_sync] 'git rebase --abort' also failed: " + _stderr_of(abort)).strip()
    raise GitSyncError(f"git pull --rebase {remote} {branch or 'HEAD'} failed", stderr)


def undo_last_commit(repo_dir, rel: str, existed: bool, run=subprocess.run) -> None:
    """Take back the commit the caller just made for the single file `rel` (its push was rejected) so the edit can be
    redone on newer text. Only that file is restored; other uncommitted work is left alone. `existed` says whether the
    file was already tracked before that commit."""
    parent = _git(repo_dir, "rev-parse", "--verify", "-q", "HEAD~1", run=run)
    if parent.returncode != 0:
        raise GitSyncError("cannot undo: the commit has no parent")
    changed = _git(repo_dir, "diff", "--name-only", "HEAD~1", "HEAD", run=run)
    if changed.returncode != 0 or (changed.stdout or "").split() != [rel]:
        raise GitSyncError(f"cannot undo: the last commit is not a single-file edit of {rel}")
    reset = _git(repo_dir, "reset", "-q", "--soft", "HEAD~1", run=run)
    if reset.returncode != 0:
        raise GitSyncError("git reset --soft failed", _stderr_of(reset))
    restore = (_git(repo_dir, "checkout", "-q", "HEAD", "--", rel, run=run) if existed
               else _git(repo_dir, "rm", "-q", "-f", "--", rel, run=run))
    if restore.returncode != 0:
        raise GitSyncError(f"could not restore {rel}", _stderr_of(restore))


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
                                  (last_stderr + "\n" + exc.stderr).strip(), rejected=True) from exc
    raise PushFailedError(f"git push {remote} {branch or 'HEAD'} still rejected after {max_attempts} attempts",
                          max_attempts, last_stderr, rejected=True)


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
