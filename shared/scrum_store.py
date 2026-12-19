"""Where the desk keeps its plans: in the vizneoprojects repo, with the backlogs and sprint files.

Owner rule (2026-12-19): every desk's plans and activity are recorded in vizneoprojects. Until then the proposals, plans,
reviews, validations and run records lived in `<checkout>/data/scrum/<project>/` (gitignored, one diverging copy per machine).

The code still reads and writes `data/scrum/<project>/<sprint>/...`. That folder is now a link to
`<vizneoprojects>/<project>/_scrum/`, so a plan written on one machine is in the repo, and `dis-agent` commits and pushes it
after each command (and pulls before). The scrum-of-scrums dailies (`data/scrum/_all`) go to `<vizneoprojects>/_scrum/daily`.

What is not recorded: `*.textout.json` (raw agent output; the plan, its run record and the review hold the result). The run
record (`<plan>.run.json`) IS recorded: whether a plan ran is whether that file exists, so another machine must see it.
"""
from __future__ import annotations

import filecmp
import fnmatch
import re
import shutil
import subprocess
from pathlib import Path

from shared import git_sync

PLAN_FOLDER = "_scrum"
DAILY_NAME = "_all"
DAILY_TARGET = ("_scrum", "daily")
NOT_RECORDED = ("*.textout.json",)
_PLANNING_PATH = re.compile(r"^(?:[^/]+/_scrum/|_scrum/daily/)")


class StoreError(RuntimeError):
    pass


def target_dir(viz: Path, name: str) -> Path:
    """Where the plans of one project (or the dailies) live inside the vizneoprojects checkout."""
    if name == DAILY_NAME:
        return viz.joinpath(*DAILY_TARGET)
    return viz / name / PLAN_FOLDER


def local_dir(root: Path, name: str) -> Path:
    return root / "data" / "scrum" / name


def project_names(viz: Path) -> list[str]:
    """The projects of the notes repo: a folder with a product-backlog.md."""
    return sorted(p.name for p in viz.iterdir() if p.is_dir() and (p / "product-backlog.md").is_file())


def _recorded(path: Path) -> bool:
    return not any(fnmatch.fnmatch(path.name, pat) for pat in NOT_RECORDED)


def state(root: Path, viz: Path, name: str) -> str:
    """linked | elsewhere (a link that points somewhere else) | local (a real folder, files stay on this machine) | absent"""
    loc = local_dir(root, name)
    if loc.is_symlink():
        return "linked" if loc.resolve() == target_dir(viz, name).resolve() else "elsewhere"
    if loc.is_dir():
        return "local"
    return "absent"


# ── moving the existing files into the repo and linking ──────────────────────

def link(root: Path, viz: Path, *, apply: bool, machine: str, day: str) -> list[str]:
    """Make data/scrum/<name> a link to the repo folder for every project and for the dailies.

    A real folder is merged into the repo folder first: a file the repo does not have is copied, an identical one is skipped,
    and a different one is kept next to the repo's as `<name>.from-<machine>` (nothing is overwritten). The old folder is moved
    to data/scrum/.local-<name>-<day>, never deleted. Returns one line per action; without `apply` nothing changes."""
    if not viz.is_dir():
        raise StoreError(f"{viz} is not a folder; set VIZNEO_REPO to the vizneoprojects checkout")
    base = root / "data" / "scrum"
    names = set(project_names(viz))
    if base.is_dir():
        names |= {p.name for p in base.iterdir() if (p.is_dir() or p.is_symlink()) and not p.name.startswith(".")}
    lines: list[str] = []
    for name in sorted(names):
        st = state(root, viz, name)
        loc, tgt = local_dir(root, name), target_dir(viz, name)
        if st == "linked":
            lines.append(f"{name}: already linked")
            continue
        if st == "elsewhere":
            lines.append(f"{name}: a link to {loc.resolve()} exists; left as it is (remove it by hand to relink)")
            continue
        if st == "absent":
            lines.append(f"{name}: new link to {tgt.relative_to(viz)}")
            if apply:
                tgt.mkdir(parents=True, exist_ok=True)
                base.mkdir(parents=True, exist_ok=True)
                loc.symlink_to(tgt.resolve(), target_is_directory=True)
            continue
        copied = same = conflicts = skipped = 0
        for f in sorted(p for p in loc.rglob("*") if p.is_file()):
            rel = f.relative_to(loc)
            if not _recorded(f):
                skipped += 1
                continue
            dest = tgt / rel
            if not dest.exists():
                copied += 1
                if apply:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, dest)
            elif filecmp.cmp(f, dest, shallow=False):
                same += 1
            else:
                conflicts += 1
                if apply:
                    side = dest.with_name(f"{dest.name}.from-{machine}")
                    if not side.exists() or not filecmp.cmp(f, side, shallow=False):
                        shutil.copy2(f, side)
        lines.append(f"{name}: {copied} copied into the repo, {same} already there, {conflicts} differ (kept as .from-{machine}), "
                     f"{skipped} not recorded; folder moved to .local-{name}-{day}")
        if apply:
            _verify_copied(loc, tgt, machine)
            keep = base / f".local-{name}-{day}"
            n = 2
            while keep.exists():
                keep = base / f".local-{name}-{day}-{n}"
                n += 1
            loc.rename(keep)
            loc.symlink_to(tgt.resolve(), target_is_directory=True)
    return lines


def _verify_copied(loc: Path, tgt: Path, machine: str) -> None:
    """Every recorded local file is in the repo folder, as itself or as its .from-<machine> twin. Else stop before moving anything."""
    for f in loc.rglob("*"):
        if not f.is_file() or not _recorded(f):
            continue
        rel = f.relative_to(loc)
        dest = tgt / rel
        twin = dest.with_name(f"{dest.name}.from-{machine}")
        ok = (dest.exists() and filecmp.cmp(f, dest, shallow=False)) or (twin.exists() and filecmp.cmp(f, twin, shallow=False))
        if not ok:
            raise StoreError(f"{rel} did not reach {tgt}; nothing was moved")


# ── committing and pulling ───────────────────────────────────────────────────

def _git(viz: Path, *args: str, run=subprocess.run, timeout: int = 60) -> subprocess.CompletedProcess:
    return run(["git", "-C", str(viz), *args], capture_output=True, text=True, timeout=timeout)


def pending(viz: Path, run=subprocess.run) -> list[str]:
    """Planning files with uncommitted changes (modified, new or deleted), as paths inside the repo."""
    out = _git(viz, "status", "--porcelain", "-uall", run=run).stdout
    paths = []
    for ln in out.splitlines():
        p = ln[3:].strip().strip('"')
        if " -> " in p:
            p = p.split(" -> ", 1)[1]
        if _PLANNING_PATH.match(p):
            paths.append(p)
    return sorted(set(paths))


def unpushed(viz: Path, run=subprocess.run) -> int:
    r = _git(viz, "rev-list", "--count", "@{u}..HEAD", run=run)
    return int(r.stdout.strip() or 0) if r.returncode == 0 else 0


def behind(viz: Path, run=subprocess.run) -> int:
    r = _git(viz, "rev-list", "--count", "HEAD..@{u}", run=run)
    return int(r.stdout.strip() or 0) if r.returncode == 0 else 0


def refresh(viz: Path, run=subprocess.run) -> str | None:
    """Pull the repo (rebase) so this machine sees the plans the others wrote. Returns a one-line problem, or None. Never raises."""
    try:
        if not git_sync.has_remote(viz, run=run):
            return None
        git_sync.pull_rebase(viz, run=run)
        return None
    except (git_sync.GitSyncError, subprocess.SubprocessError, OSError) as e:
        detail = ((getattr(e, "stderr", "") or str(e)).strip().splitlines() or [type(e).__name__])[-1]
        return f"could not pull {viz.name}: {detail[:160]}"


def sync(viz: Path, message: str, run=subprocess.run) -> dict:
    """Commit and push the pending planning files, and only those. Returns {committed, pushed, files, error}."""
    files = pending(viz, run=run)
    if not files:
        return {"committed": False, "pushed": False, "files": [], "error": None}
    try:
        git_sync.commit_and_push(viz, files, message, run=run)
        return {"committed": True, "pushed": True, "files": files, "error": None}
    except git_sync.PushFailedError as e:
        err = (e.stderr or str(e)).strip().splitlines()[-1:] or ["push failed"]
        return {"committed": True, "pushed": False, "files": files, "error": err[0]}
    except (git_sync.GitSyncError, subprocess.SubprocessError, OSError) as e:
        err = ((getattr(e, "stderr", "") or str(e)).strip().splitlines() or [type(e).__name__])[-1]
        return {"committed": False, "pushed": False, "files": files, "error": err}


# ── the check ────────────────────────────────────────────────────────────────

def check(root: Path, viz: Path, run=subprocess.run) -> list[dict]:
    """Everything that keeps this machine's plans out of vizneoprojects. An empty list means they are all in the repo and pushed."""
    problems: list[dict] = []
    if not viz.is_dir():
        return [{"kind": "no_repo", "detail": f"{viz} is not a folder; set VIZNEO_REPO"}]
    for name in sorted(set(project_names(viz)) | ({p.name for p in (root / "data" / "scrum").iterdir()
                                                  if (p.is_dir() or p.is_symlink()) and not p.name.startswith(".")}
                                                 if (root / "data" / "scrum").is_dir() else set())):
        st = state(root, viz, name)
        if st == "local":
            n = sum(1 for p in local_dir(root, name).rglob("*") if p.is_file() and _recorded(p))
            if n:
                problems.append({"kind": "local_only", "project": name,
                                 "detail": f"data/scrum/{name} holds {n} plan file(s) that only exist on this machine; run `dis-agent link-plans --apply`"})
        elif st == "elsewhere":
            problems.append({"kind": "linked_elsewhere", "project": name, "detail": f"data/scrum/{name} is a link to another folder"})
        elif st == "absent" and name != DAILY_NAME:
            problems.append({"kind": "not_linked", "project": name, "detail": f"data/scrum/{name} is not linked; run `dis-agent link-plans --apply`"})
    pend = pending(viz, run=run)
    if pend:
        problems.append({"kind": "uncommitted", "detail": f"{len(pend)} planning file(s) not committed, e.g. {pend[0]}"})
    ahead = unpushed(viz, run=run)
    if ahead:
        problems.append({"kind": "unpushed", "detail": f"{ahead} commit(s) in {viz.name} not pushed"})
    return problems
