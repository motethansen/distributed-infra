"""DI-125: the local CI watcher runs only trusted branches, once per commit, and keeps tokens away from the tests."""
import datetime as dt
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("ci_watch", ROOT / "scripts" / "ci_watch.py")
w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)

NOW = dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.timezone.utc)
SLUG = "owner/repo"


def pr(repo=SLUG, assoc="OWNER", number=7):
    return {"number": number, "author_association": assoc, "updated_at": "2026-12-21T11:00:00Z",
            "head": {"sha": "a" * 40, "repo": {"full_name": repo} if repo else None}, "base": {"ref": "main"}}


def status(state, at="2026-12-21T11:59:00Z", context="local-ci"):
    return {"context": context, "state": state, "updated_at": at}


@pytest.mark.parametrize("item,trusted", [
    (pr(), True), (pr(assoc="COLLABORATOR"), True), (pr(assoc="MEMBER"), True),
    (pr(repo="stranger/repo"), False), (pr(repo=None), False), (pr(assoc="CONTRIBUTOR"), False), (pr(assoc="NONE"), False),
])
def test_only_own_branches_by_trusted_authors(item, trusted):
    assert w.is_trusted(item, SLUG) is trusted


def test_runs_once_per_commit():
    assert w.needs_run([], "2026-12-21T11:59:00Z", 0, NOW)
    for state in ("success", "failure", "error"):
        assert not w.needs_run([status(state)], "2026-12-21T11:00:00Z", 0, NOW)
    assert not w.needs_run([status("pending")], "2026-12-21T11:00:00Z", 0, NOW)
    assert w.needs_run([status("pending", "2026-12-21T09:00:00Z")], "2026-12-21T09:00:00Z", 0, NOW)
    assert w.needs_run([status("success", context="other")], "2026-12-21T11:00:00Z", 0, NOW)


def test_second_machine_waits_for_the_first():
    assert not w.needs_run([], "2026-12-21T11:55:00Z", 15, NOW)
    assert w.needs_run([], "2026-12-21T11:40:00Z", 15, NOW)


def test_status_text_names_stages_only():
    out = "secret value in a log\nci: PASS tests py3.11\nci: FAIL tests py3.12: tests failed\nci: RESULT FAIL\n"
    assert w.description(out, 1) == "failed: tests py3.12: tests failed"
    assert w.description(out, 0) == "tests and secret scan passed"
    assert w.description("boom", 1) == "failed before finishing"


def test_tests_get_no_tokens_and_an_empty_home(tmp_path):
    env = w.test_env(tmp_path, {"PATH": "/bin", "HOME": "/home/me", "GH_TOKEN": "x", "SECRET_KEY": "y", "GITHUB_TOKEN": "z"})
    assert env["HOME"] == str(tmp_path / "home") and not any((tmp_path / "home").iterdir())
    assert not {"GH_TOKEN", "SECRET_KEY", "GITHUB_TOKEN"} & env.keys()


def test_only_its_own_clone_is_ever_cleaned(tmp_path):
    (tmp_path / "checkout" / ".git").mkdir(parents=True)
    with pytest.raises(SystemExit):
        w.ci_clone(tmp_path)


def _fake(monkeypatch, tmp_path, prs, statuses=()):
    posted, ran = [], []
    monkeypatch.setattr(w, "repo_slug", lambda: SLUG)
    monkeypatch.setattr(w, "gh_json", lambda path: prs if "pulls?" in path else list(statuses))
    monkeypatch.setattr(w, "post", lambda *a: posted.append(a))
    monkeypatch.setattr(w, "ci_clone", lambda cache: cache)
    monkeypatch.setattr(w, "checkout", lambda *a: None)
    monkeypatch.setattr(w, "history_due", lambda *a: False)

    def run_ci(cache, work, args):
        ran.append(args)
        return 1, "ci: FAIL tests py3.11: tests failed"

    monkeypatch.setattr(w, "run_ci", run_ci)
    return posted, ran


def test_a_failing_run_is_reported_red(monkeypatch, tmp_path):
    posted, ran = _fake(monkeypatch, tmp_path, [pr()])
    assert w.main(["--cache", str(tmp_path)]) == 1
    assert [p[3] for p in posted] == ["pending", "failure"]
    assert ran == [["--base", "origin/main"]]


def test_a_fork_is_not_run_and_gets_no_status(monkeypatch, tmp_path):
    posted, ran = _fake(monkeypatch, tmp_path, [pr(repo="stranger/repo")])
    assert w.main(["--cache", str(tmp_path)]) == 0
    assert posted == [] and ran == []
