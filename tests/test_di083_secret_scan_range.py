"""DI-083, carried over to the local CI (DI-125): a pull request is judged on its own commits (ci.sh, check-secrets.sh, docs)."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CI = (ROOT / "scripts" / "ci.sh").read_text()
needs_gitleaks = pytest.mark.skipif(shutil.which("gitleaks") is None, reason="gitleaks not installed")

# Built at run time so this file itself is never a finding.
TAILNET = ".".join(["100", "101", "102", "103"])


def test_there_is_no_github_actions_workflow():
    workflows = ROOT / ".github" / "workflows"
    assert not workflows.exists() or not any(workflows.iterdir())


def test_ci_scans_the_merge_base_range_and_never_all_refs():
    assert "merge-base" in CI and '"$merge_base..HEAD"' in CI
    assert "--full-history HEAD" in CI
    for line in CI.splitlines():
        if '" detect ' in line:
            assert "--log-opts" in line, line
    assert "--all" not in CI and "--branches" not in CI and "--remotes" not in CI


def test_gitleaks_version_pin_and_checksums_stay():
    assert 'GITLEAKS_VERSION="8.30.1"' in CI
    assert len(re.findall(r"sum=[0-9a-f]{64} ;;", CI)) == 4


def test_ci_runs_both_python_versions_by_default():
    assert 'PYTHONS="${CI_PYTHONS:-3.11 3.12}"' in CI


def test_check_secrets_history_still_covers_commits_and_documents_range():
    sh = (ROOT / "scripts" / "check-secrets.sh").read_text()
    assert "--history)" in sh and "--log-opts" in sh
    assert "--range" in sh
    head = "\n".join(sh.splitlines()[:14])
    assert "--range" in head and re.search(r"CI|pull request", head)


def test_docs_explain_pr_scope_main_full_and_finding_handling():
    full = (ROOT / "docs" / "SECURITY.md").read_text().lower()
    start = full.index("what the ci secret scan covers")
    end = full.find("also enable", start)
    doc = full[start:end]
    assert "commits of the pr" in doc
    assert "weekly" in doc and "placeholder" in doc
    assert "allowlist" in doc
    assert "rewrite" in doc, "docs must say never to rewrite public history without the owner"

# --- behaviour, with real gitleaks in throwaway repos -------------------------------------------------------

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True, env=ENV).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "check-secrets.sh", tmp_path / "scripts")
    shutil.copy(ROOT / ".gitleaks.toml", tmp_path)
    (tmp_path / "a.txt").write_text("clean\n")
    git(tmp_path, "add", "-A"); git(tmp_path, "commit", "-qm", "init")
    return tmp_path


def run_check(repo, *args):
    return subprocess.run(["bash", str(repo / "scripts" / "check-secrets.sh"), *args], cwd=repo, capture_output=True, text=True)


def branch_with(repo, name, content):
    git(repo, "checkout", "-q", "-b", name, "main")
    (repo / "x.txt").write_text(content)
    git(repo, "add", "x.txt"); git(repo, "commit", "-qm", name)
    git(repo, "checkout", "-q", "main")


@needs_gitleaks
def test_range_scan_ignores_finding_on_another_branch(repo):
    branch_with(repo, "other", f"addr {TAILNET}\n")
    branch_with(repo, "mine", "harmless\n")
    assert run_check(repo, "--range", "main..mine").returncode == 0
    assert run_check(repo, "--range", "main..other").returncode != 0


@needs_gitleaks
def test_range_scan_flags_tailnet_address_and_env_assignment(repo):
    branch_with(repo, "ip", f"host = {TAILNET}\n")
    assert run_check(repo, "--range", "main..ip").returncode != 0
    branch_with(repo, "kv", "SECRET_KEY=" + "q8Zt3vLp9XwR2mKd7Yb4NcHs\n")
    assert run_check(repo, "--range", "main..kv").returncode != 0


@needs_gitleaks
def test_history_covers_head_history_every_commit_but_not_other_branches(repo):
    branch_with(repo, "other", f"addr {TAILNET}\n")
    assert run_check(repo, "--history").returncode == 0           # other branch not reachable from HEAD
    (repo / "old.txt").write_text(f"addr {TAILNET}\n")
    git(repo, "add", "old.txt"); git(repo, "commit", "-qm", "leak")
    (repo / "old.txt").write_text("fixed\n")
    git(repo, "add", "old.txt"); git(repo, "commit", "-qm", "fix")
    assert run_check(repo, "--history").returncode != 0           # old commit still found: every commit


def run_ci(repo, *args, env=None):
    return subprocess.run(["bash", str(ROOT / "scripts" / "ci.sh"), "--repo", str(repo), *args],
                          capture_output=True, text=True, env=env or ENV)


@needs_gitleaks
def test_ci_secret_stage_goes_red_only_for_the_branch_that_leaks(repo):
    branch_with(repo, "other", f"addr {TAILNET}\n")
    branch_with(repo, "mine", "harmless\n")
    git(repo, "checkout", "-q", "mine")
    ok = run_ci(repo, "--only", "secrets", "--base", "main")
    assert ok.returncode == 0 and "ci: RESULT PASS" in ok.stdout, ok.stdout + ok.stderr
    git(repo, "checkout", "-q", "other")
    red = run_ci(repo, "--only", "secrets", "--base", "main")
    assert red.returncode == 1 and "ci: RESULT FAIL" in red.stdout


def test_ci_fails_when_a_python_is_missing(tmp_path):
    r = run_ci(tmp_path, "--only", "tests", env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "CI_PYTHONS": "9.99"})
    assert r.returncode == 1 and "ci: FAIL tests py9.99" in r.stdout


def test_ci_fails_without_a_merge_base(repo):
    r = run_ci(repo, "--only", "secrets", "--base", "origin/nowhere")
    assert r.returncode == 1 and "no merge base" in r.stdout
