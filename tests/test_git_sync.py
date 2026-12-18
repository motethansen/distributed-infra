import subprocess
from pathlib import Path

import pytest

from shared.git_sync import GitSyncError, PushFailedError, commit_and_push, pull_rebase, push_with_retry, undo_last_commit


def _git(cwd, *args):
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    assert proc.returncode == 0, f"git {' '.join(args)} failed in {cwd}\n{proc.stdout}\n{proc.stderr}"
    return proc


def _commit(clone: Path, name: str, text: str, msg: str):
    (clone / name).write_text(text)
    _git(clone, "add", name)
    _git(clone, "commit", "-q", "-m", msg)


@pytest.fixture
def repos(tmp_path):
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    clones = {}
    for n in ("a", "b"):
        c = tmp_path / f"clone_{n}"
        _git(tmp_path, "clone", "-q", str(bare), str(c))
        _git(c, "config", "user.name", "Test")
        _git(c, "config", "user.email", "t@example.com")
        clones[n] = c
    _commit(clones["a"], "README.md", "hello\n", "initial")
    _git(clones["a"], "push", "-q", "origin", "HEAD:main")
    _git(clones["b"], "pull", "-q", "origin", "main")
    return {"bare": bare, **clones}


def test_pull_rebase_brings_in_remote_commit(repos):
    a, b = repos["a"], repos["b"]
    _commit(b, "from_b.txt", "b\n", "commit from b")
    _git(b, "push", "-q", "origin", "HEAD:main")
    assert not (a / "from_b.txt").exists()
    pull_rebase(a, branch="main")
    assert (a / "from_b.txt").read_text() == "b\n"


def test_a_rejected_push_is_retried_after_a_pull_rebase(repos):
    a, b, bare = repos["a"], repos["b"], repos["bare"]
    _commit(b, "b.txt", "b\n", "b commit")
    _git(b, "push", "-q", "origin", "HEAD:main")
    _commit(a, "a.txt", "a\n", "a commit")                          # a is stale: its first push is rejected
    assert push_with_retry(a, branch="main", max_attempts=3) == 2
    log = _git(bare, "log", "--format=%s", "main").stdout
    assert "a commit" in log and "b commit" in log


def test_a_push_that_keeps_failing_is_raised_and_the_commit_is_kept(repos):
    a = repos["a"]
    _commit(a, "local.txt", "local\n", "local only commit")
    with pytest.raises(PushFailedError) as ei:
        push_with_retry(a, remote=str(a.parent / "nope.git"), branch="main")
    assert ei.value.attempts == 1 and ei.value.last_stderr           # a bad remote is not a rejection: no retry
    assert ei.value.rejected is False
    assert "local only commit" in _git(a, "log", "--format=%s").stdout


def test_a_push_rejected_every_time_raises_after_max_attempts(repos, monkeypatch):
    a = repos["a"]
    _commit(a, "x.txt", "x\n", "x")
    real = subprocess.run
    def run(cmd, **kw):
        if "push" in cmd:                                           # the remote always says "rejected"
            return subprocess.CompletedProcess(cmd, 1, "", "! [rejected] HEAD -> main (fetch first)")
        return real(cmd, **kw)
    with pytest.raises(PushFailedError, match="still rejected") as ei:
        push_with_retry(a, branch="main", max_attempts=3, run=run)
    assert ei.value.attempts == 3 and ei.value.rejected is True


def test_commit_and_push_commits_only_the_given_paths(repos):
    a, bare = repos["a"], repos["bare"]
    (a / "mine.txt").write_text("m\n")
    (a / "other.txt").write_text("o\n")
    _git(a, "add", "other.txt")                                     # staged by someone else: must not be swept in
    assert commit_and_push(a, ["mine.txt"], "mine", branch="main") == 1
    assert _git(bare, "show", "--stat", "--format=", "main").stdout.count("|") == 1


def test_a_conflicting_pull_rebase_raises_and_aborts(repos):
    a, b = repos["a"], repos["b"]
    _commit(a, "README.md", "hello from a\n", "a edits readme")
    _commit(b, "README.md", "hello from b\n", "b edits readme")
    _git(b, "push", "-q", "origin", "HEAD:main")
    with pytest.raises(GitSyncError):
        pull_rebase(a, branch="main")
    assert not (a / ".git" / "rebase-merge").exists() and not (a / ".git" / "rebase-apply").exists()
    assert (a / "README.md").read_text() == "hello from a\n"        # local work intact


def test_a_single_rejected_push_says_it_was_rejected(repos):
    a, b = repos["a"], repos["b"]
    _commit(b, "b.txt", "b\n", "b")
    _git(b, "push", "-q", "origin", "HEAD:main")
    _commit(a, "a.txt", "a\n", "a")
    with pytest.raises(PushFailedError) as ei:
        push_with_retry(a, branch="main", max_attempts=1)
    assert ei.value.rejected is True and ei.value.attempts == 1


def test_undo_last_commit_restores_only_that_file(repos):
    a = repos["a"]
    (a / "other.txt").write_text("keep me\n")                         # unrelated uncommitted work
    _commit(a, "README.md", "changed\n", "edit readme")
    undo_last_commit(a, "README.md", existed=True)
    assert (a / "README.md").read_text() == "hello\n"
    assert (a / "other.txt").read_text() == "keep me\n"
    assert "edit readme" not in _git(a, "log", "--format=%s").stdout
    assert _git(a, "status", "--porcelain").stdout.strip() == "?? other.txt"


def test_undo_last_commit_removes_a_file_the_commit_created(repos):
    a = repos["a"]
    _commit(a, "new.txt", "n\n", "add new")
    undo_last_commit(a, "new.txt", existed=False)
    assert not (a / "new.txt").exists() and _git(a, "status", "--porcelain").stdout.strip() == ""


def test_undo_last_commit_refuses_a_commit_that_is_not_a_single_file_edit(repos):
    a = repos["a"]
    (a / "x.txt").write_text("x\n"); (a / "y.txt").write_text("y\n")
    _git(a, "add", "x.txt", "y.txt"); _git(a, "commit", "-q", "-m", "two files")
    with pytest.raises(GitSyncError):
        undo_last_commit(a, "x.txt", existed=False)
    assert "two files" in _git(a, "log", "--format=%s").stdout
