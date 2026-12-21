#!/usr/bin/env python3
"""Run the local CI for open pull requests and report the result on the commit. See docs/local-ci.md.

One run: check every open pull request from a trusted branch whose head has no `local-ci` status yet, then, once a
week, scan the history of the default branch. Meant to be started by a timer every few minutes.

Trust: the tests are the pull request's own code, so only a branch IN THIS REPOSITORY opened by an owner, member or
collaborator is run automatically. A fork is never run unless you review it and ask for it with --pr N --allow-fork.
The CI script itself always comes from the checkout this file is in (the default branch), never from the pull request.

Standard library only; `gh` supplies the GitHub sign-in, which is kept out of the environment the tests see.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTEXT = "local-ci"
HISTORY_CONTEXT = "local-ci/history"
TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
STALE_PENDING = dt.timedelta(minutes=90)        # a "pending" this old means the run that set it died
HISTORY_EVERY = dt.timedelta(days=7)
TIMEOUT_SECS = 45 * 60
MARKER = "local-ci-clone"                       # written into .git: the only kind of clone this script will clean


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def parse_time(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def is_trusted(pr: dict, slug: str) -> bool:
    head = (pr.get("head") or {}).get("repo") or {}
    return head.get("full_name") == slug and pr.get("author_association") in TRUSTED


def needs_run(statuses: list[dict], updated_at: str, fallback_after: int, at: dt.datetime) -> bool:
    """statuses: newest first, as GitHub returns them. fallback_after: minutes a second machine waits for the first."""
    mine = [s for s in statuses if s.get("context") == CONTEXT]
    if not mine:
        return at - parse_time(updated_at) >= dt.timedelta(minutes=fallback_after)
    latest = mine[0]
    if latest.get("state") == "pending":
        return at - parse_time(latest["updated_at"]) >= STALE_PENDING
    return False


def description(output: str, code: int) -> str:
    """The short public text of a status: stage names only, never log lines."""
    failed = [ln[len("ci: FAIL "):] for ln in output.splitlines() if ln.startswith("ci: FAIL ")]
    if code == 0:
        return "tests and secret scan passed"
    return ("failed: " + "; ".join(failed) if failed else "failed before finishing")[:140]


def test_env(cache: Path, environ: dict) -> dict:
    """The environment the pull request's code sees: no tokens, no keys, an empty home."""
    home = cache / "home"
    home.mkdir(parents=True, exist_ok=True)
    env = {k: environ[k] for k in ("PATH", "LANG", "LC_ALL", "TMPDIR") if k in environ}
    env.update({"HOME": str(home), "CI": "1", "CI_CACHE": str(cache),
                "PIP_CACHE_DIR": str(cache / "pip"), "UV_CACHE_DIR": str(cache / "uv"),
                "UV_PYTHON_INSTALL_DIR": str(cache / "python")})
    return env


def run(cmd: list[str], **kw) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw).stdout


def gh_json(path: str):
    return json.loads(run(["gh", "api", path]))


def post(slug: str, sha: str, context: str, state: str, text: str) -> None:
    run(["gh", "api", "-X", "POST", f"repos/{slug}/statuses/{sha}",
         "-f", f"state={state}", "-f", f"context={context}", "-f", f"description={text}"])


def repo_slug() -> str:
    url = run(["git", "-C", str(ROOT), "remote", "get-url", "origin"]).strip()
    for prefix in ("git@github.com:", "https://github.com/", "ssh://git@github.com/"):
        if url.startswith(prefix):
            return url[len(prefix):].removesuffix(".git")
    sys.exit("origin is not a GitHub repository")


def ci_clone(cache: Path) -> Path:
    work = cache / "checkout"
    if not work.exists():
        url = run(["git", "-C", str(ROOT), "remote", "get-url", "origin"]).strip()
        run(["git", "clone", "--quiet", url, str(work)])
        (work / ".git" / MARKER).write_text("made by scripts/ci_watch.py; safe to delete\n")
    if not (work / ".git" / MARKER).exists():
        sys.exit(f"{work} was not made by ci_watch.py; refusing to clean it")
    return work


def checkout(work: Path, ref: str, sha: str) -> None:
    run(["git", "-C", str(work), "fetch", "--quiet", "--prune", "origin"])
    run(["git", "-C", str(work), "fetch", "--quiet", "origin", ref])
    run(["git", "-C", str(work), "checkout", "--quiet", "--force", "--detach", sha])
    run(["git", "-C", str(work), "clean", "--quiet", "-xfd"])


def run_ci(cache: Path, work: Path, args: list[str]) -> tuple[int, str]:
    cmd = ["bash", str(ROOT / "scripts" / "ci.sh"), "--repo", str(work), *args]
    try:
        p = subprocess.run(cmd, env=test_env(cache, dict(os.environ)), capture_output=True, text=True, timeout=TIMEOUT_SECS)
    except subprocess.TimeoutExpired:
        return 1, "ci: FAIL timed out"
    return p.returncode, p.stdout + p.stderr


def check(slug: str, cache: Path, ref: str, sha: str, context: str, args: list[str]) -> int:
    post(slug, sha, context, "pending", "running")
    try:
        work = ci_clone(cache)
        checkout(work, ref, sha)
        code, output = run_ci(cache, work, args)
    except (subprocess.CalledProcessError, OSError) as e:
        post(slug, sha, context, "error", "the CI machine could not prepare the checkout")
        print(f"{sha[:7]}: {type(e).__name__}: {getattr(e, 'stderr', '') or e}", file=sys.stderr)
        return 1
    log = cache / "logs" / f"{sha}.log"             # the full output stays on this machine
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(output)
    post(slug, sha, context, "success" if code == 0 else "failure", description(output, code))
    print(f"{sha[:7]}: {'PASS' if code == 0 else 'FAIL'} (log: {log})")
    return code


def history_due(stamp: Path, at: dt.datetime) -> bool:
    try:
        return at - parse_time(stamp.read_text().strip()) >= HISTORY_EVERY
    except (OSError, ValueError):
        return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pr", type=int, help="run this pull request now, even if it already has a result")
    ap.add_argument("--allow-fork", action="store_true", help="with --pr: run a fork or outside author. Read the diff first.")
    ap.add_argument("--fallback-after", type=int, default=0,
                    help="a second machine: only take a pull request nobody has started this many minutes after its last update")
    ap.add_argument("--cache", default=os.environ.get("CI_CACHE") or str(Path.home() / ".cache" / "distributed-infra-ci"))
    ap.add_argument("--dry-run", action="store_true", help="say what would run; post nothing")
    a = ap.parse_args(argv)
    cache = Path(a.cache).expanduser()
    cache.mkdir(parents=True, exist_ok=True)
    lock = open(cache / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another run is in progress")
        return 0

    slug = repo_slug()
    if a.pr:
        prs = [gh_json(f"repos/{slug}/pulls/{a.pr}")]
    else:
        prs = gh_json(f"repos/{slug}/pulls?state=open&per_page=50")
    failed = 0
    for pr in prs:
        sha, base = pr["head"]["sha"], pr["base"]["ref"]
        if not is_trusted(pr, slug) and not (a.pr and a.allow_fork):
            print(f"#{pr['number']}: skipped, not a branch of this repository by a trusted author")
            continue
        if not a.pr and not needs_run(gh_json(f"repos/{slug}/commits/{sha}/statuses?per_page=50"),
                                      pr["updated_at"], a.fallback_after, now()):
            continue
        if a.dry_run:
            print(f"#{pr['number']}: would run {sha[:7]} against {base}")
            continue
        failed |= check(slug, cache, f"pull/{pr['number']}/head", sha, CONTEXT, ["--base", f"origin/{base}"])

    stamp = cache / "history-scan"
    if not a.pr and not a.fallback_after and not a.dry_run and history_due(stamp, now()):
        branch = gh_json(f"repos/{slug}")["default_branch"]
        sha = gh_json(f"repos/{slug}/commits/{branch}")["sha"]
        failed |= check(slug, cache, branch, sha, HISTORY_CONTEXT,
                        ["--only", "secrets", "--history", "--base", f"origin/{branch}"])
        stamp.write_text(now().isoformat())
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
