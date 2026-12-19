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
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from shared import git_sync

PLAN_FOLDER = "_scrum"
DAILY_NAME = "_all"
DAILY_TARGET = ("_scrum", "daily")
NOT_RECORDED = ("*.textout.json",)
COMMIT_PREFIX = "scrum plans: "
_PLANNING_PATH = re.compile(r"^(?:[^/]+/_scrum/|_scrum/daily/)")


class StoreError(RuntimeError):
    pass


def default_viz() -> Path:
    """The notes repo of this machine (VIZNEO_REPO, else the MacBook layout)."""
    return Path(os.environ.get("VIZNEO_REPO", "~/Projects/github/techstartups/vizneoprojects")).expanduser()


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
        links = _symlinks(loc)
        if links:
            raise StoreError(f"{name}: {len(links)} symbolic link(s) inside data/scrum/{name}, e.g. {links[0]}; a link would be copied as "
                             "its target or break when the folder moves. Remove or replace them, then run again. Nothing was moved.")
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
                    side = _conflict_name(dest, f, machine)
                    if not side.exists():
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
            # a writer may have saved a file between the check and the rename: it is in the moved folder now, so bring it over too
            for f in sorted(p for p in keep.rglob("*") if p.is_file() and _recorded(p)):
                dest = tgt / f.relative_to(keep)
                if not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, dest)
                elif not filecmp.cmp(f, dest, shallow=False):
                    side = _conflict_name(dest, f, machine)
                    if not side.exists():
                        shutil.copy2(f, side)
            _verify_copied(keep, tgt, machine)
    return lines


def _symlinks(folder: Path) -> list[str]:
    """Every symbolic link (file or folder) inside `folder`, as relative paths."""
    found = []
    for dirpath, dirs, files in os.walk(folder, followlinks=False):
        for n in dirs + files:
            p = Path(dirpath) / n
            if p.is_symlink():
                found.append(str(p.relative_to(folder)))
    return sorted(found)


def _conflict_name(dest: Path, source: Path, machine: str) -> Path:
    """<name>.from-<machine>, or -2, -3 ...: the first twin that does not exist yet or already holds exactly this content. Never an existing different file."""
    n = 1
    while True:
        cand = dest.with_name(f"{dest.name}.from-{machine}" + ("" if n == 1 else f"-{n}"))
        if not cand.exists() or filecmp.cmp(source, cand, shallow=False):
            return cand
        n += 1


def _twins(dest: Path, machine: str):
    """The file itself and every .from-<machine> copy next to it, however many there are."""
    yield dest
    if dest.parent.is_dir():
        yield from sorted(dest.parent.glob(glob_escape(dest.name) + f".from-{glob_escape(machine)}*"))


def glob_escape(text: str) -> str:
    return re.sub(r"([\[\]*?])", r"[\1]", text)


def _verify_copied(loc: Path, tgt: Path, machine: str) -> None:
    """Every recorded local file is in the repo folder, as itself or as one of its .from-<machine> twins. Else stop."""
    for f in loc.rglob("*"):
        if not f.is_file() or not _recorded(f):
            continue
        rel = f.relative_to(loc)
        if not any(t.exists() and filecmp.cmp(f, t, shallow=False) for t in _twins(tgt / rel, machine)):
            raise StoreError(f"{rel} did not reach {tgt}; the original is still in {loc}")


# ── committing and pulling ───────────────────────────────────────────────────

def _git(viz: Path, *args: str, run=subprocess.run, timeout: int = 60) -> subprocess.CompletedProcess:
    return run(["git", "-C", str(viz), *args], capture_output=True, text=True, timeout=timeout)


def pending(viz: Path, run=subprocess.run) -> list[str]:
    """Planning files with uncommitted changes (modified, new, deleted or renamed away), as paths inside the repo.
    Parsed from `status --porcelain -z`, so odd names and renames are exact; unrecorded kinds (raw agent output) are left out."""
    out = _git(viz, "status", "--porcelain", "-z", "-uall", run=run).stdout
    parts = out.split("\0")
    paths: list[str] = []
    i = 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        names = [path]
        if code[0] in "RC" or code[1] in "RC":
            names.append(parts[i] if i < len(parts) else "")
            i += 1
        for n in names:
            if n and _PLANNING_PATH.match(n) and _recorded(Path(n)):
                paths.append(n)
    return sorted(set(paths))


def default_branch(viz: Path, run=subprocess.run) -> str:
    r = _git(viz, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", run=run)
    name = r.stdout.strip().split("/", 1)[-1] if r.returncode == 0 and r.stdout.strip() else ""
    return name or "main"


def wrong_branch(viz: Path, run=subprocess.run) -> str | None:
    """A sentence when the notes clone is on a branch other than the default one (plans pushed there would never reach main), else None."""
    if not git_sync.has_remote(viz, run=run):
        return None                                      # no notes repo here (or no remote): there is nothing to sync, and nothing to say
    try:
        cur = git_sync.current_branch(viz, run=run)
    except git_sync.GitSyncError:
        return f"{viz.name} has no current branch (detached HEAD?); plans are not synced"
    want = default_branch(viz, run=run)
    return None if cur == want else f"{viz.name} is on branch '{cur}', not '{want}'; plans are not synced until it is back on '{want}'"


def has_upstream(viz: Path, run=subprocess.run) -> bool:
    """The branch tracks origin/<the same branch name>: the guard, the ahead count and the push must all talk about the same remote branch."""
    r = _git(viz, "rev-parse", "--abbrev-ref", "@{u}", run=run)
    if r.returncode != 0:
        return False
    try:
        branch = git_sync.current_branch(viz, run=run)
    except git_sync.GitSyncError:
        return False
    return r.stdout.strip() == f"origin/{branch}"          # the push goes to origin/<this branch>: the guard must look at that same range


def unpushed(viz: Path, run=subprocess.run) -> int:
    r = _git(viz, "rev-list", "--count", "@{u}..HEAD", run=run)
    return int(r.stdout.strip() or 0) if r.returncode == 0 else 0


def behind(viz: Path, run=subprocess.run) -> int:
    r = _git(viz, "rev-list", "--count", "HEAD..@{u}", run=run)
    return int(r.stdout.strip() or 0) if r.returncode == 0 else 0


def _mid_rebase(viz: Path, run=subprocess.run) -> bool:
    return git_sync._rebase_in_progress(viz, run=run)


def refresh(viz: Path, run=subprocess.run) -> str | None:
    """Pull the repo (rebase) so this machine sees the plans the others wrote. Returns a one-line problem, or None. Never raises.
    Leaves the repo alone while a rebase is under way: a pull that fails would abort it."""
    try:
        if not git_sync.has_remote(viz, run=run):
            return None
        if _mid_rebase(viz, run=run):
            return f"a rebase is in progress in {viz.name}; finish or abort it, then plans sync again"
        branch_problem = wrong_branch(viz, run=run)
        if branch_problem:
            return branch_problem
        git_sync.pull_rebase(viz, run=run)
        return None
    except (git_sync.GitSyncError, subprocess.SubprocessError, OSError) as e:
        detail = ((getattr(e, "stderr", "") or str(e)).strip().splitlines() or [type(e).__name__])[-1]
        return f"could not pull {viz.name}: {detail[:160]}"


def _commit(viz: Path, files: list[str], message: str, run=subprocess.run) -> None:
    """Stage exactly `files` (a deleted or renamed-away file too) and commit only them."""
    present = [f for f in files if (viz / f).exists()]          # a file that is gone is committed as a deletion by the pathspec below
    if present:
        add = _git(viz, "add", "-A", "--", *present, run=run)
        if add.returncode != 0:
            raise git_sync.GitSyncError("git add failed", (add.stderr or "").strip())
    commit = _git(viz, "commit", "-q", "-m", message, "--", *files, run=run)
    if commit.returncode != 0:
        raise git_sync.GitSyncError("git commit failed", (commit.stderr or commit.stdout or "").strip())


def _foreign_outgoing(viz: Path, run=subprocess.run) -> list[str]:
    """Subjects of the unpushed commits that the plans sync did not make: one whose subject lacks the prefix, or that touches a file
    outside the planning folders (someone's deliberate local work, even if it borrowed the prefix)."""
    out = _git(viz, "log", "--format=%x01%s", "--name-only", "@{u}..HEAD", run=run)
    if out.returncode != 0:
        return []
    foreign = [f"{ln} (a merge commit)" for ln in
               _git(viz, "log", "--merges", "--format=%s", "@{u}..HEAD", run=run).stdout.splitlines()]      # the sync makes none
    for block in out.stdout.split("\x01")[1:]:
        lines = block.split("\n")
        subject, files = lines[0], [ln for ln in lines[1:] if ln.strip()]
        if not subject.startswith(COMMIT_PREFIX) or any(not _PLANNING_PATH.match(f) for f in files):
            foreign.append(subject)
    return foreign


def _foreign_error(viz: Path, others: list[str]) -> str:
    return (f"{len(others)} unpushed commit(s) in {viz.name} were not made by the plans sync "
            f"(e.g. '{others[0][:60]}'); push or drop them yourself")


def sync(viz: Path, message: str, run=subprocess.run) -> dict:
    """Commit the pending planning files, and only those, then push. Also pushes earlier commits of the plans sync that never got out.
    Nothing is pushed while the outgoing range holds a commit this sync did not make: that is someone's unpublished work.
    Returns {committed, pushed, files, error, retried}."""
    res = {"committed": False, "pushed": False, "files": [], "error": None, "retried": 0}
    try:
        if not git_sync.has_remote(viz, run=run):
            return res                                   # no notes repo here: `dis-agent plans-check` is where that is reported
        if _mid_rebase(viz, run=run):
            res["error"] = f"a rebase is in progress in {viz.name}; plans were not committed"
            res["files"] = pending(viz, run=run)
            return res
        branch_problem = wrong_branch(viz, run=run)
        if branch_problem:
            res["error"] = branch_problem
            res["files"] = pending(viz, run=run)
            return res
        files = pending(viz, run=run)
        res["files"] = files
        others = _foreign_outgoing(viz, run=run)                # looked at BEFORE our own commit joins the range
        if files:
            _commit(viz, files, message, run=run)
            res["committed"] = True
        if not has_upstream(viz, run=run):
            res["error"] = f"{viz.name} has no upstream branch on origin to push to; plans are {'committed' if res['committed'] else 'saved'} locally only"
            return res
        ahead = unpushed(viz, run=run)
        if not ahead:
            return res
        if others:
            res["error"] = _foreign_error(viz, others)
            return res
        if not files:
            res["retried"] = ahead
        git_sync.push_with_retry(viz, run=run)
        res["pushed"] = True
        return res
    except git_sync.PushFailedError as e:
        res["error"] = ((e.stderr or str(e)).strip().splitlines() or ["push failed"])[-1]
        return res
    except (git_sync.GitSyncError, subprocess.SubprocessError, OSError) as e:
        res["error"] = ((getattr(e, "stderr", "") or str(e)).strip().splitlines() or [type(e).__name__])[-1]
        return res


def run_synced(fn, args, *, cmd: str, project: str | None, viz: Path, out=print, read_only: bool = False) -> None:
    """Run fn(args) with the plans kept in vizneoprojects: pull first, commit and push what it wrote afterwards, even when it stops.
    The command's own result (return, exception or exit) is never changed or hidden."""
    blocked = wrong_branch(viz)
    if blocked and not read_only:
        # a command that writes plans or backlog rows would write them onto a branch that never reaches main
        sys.exit(f"stopped: {blocked}")
    problem = refresh(viz)
    if problem:
        out(f"  plans: {problem}; carrying on with this machine's copy")
    try:
        fn(args)
    finally:
        try:
            r = sync(viz, f"{COMMIT_PREFIX}{cmd}" + (f" {project}" if project else "") + " (dis-agent)")
        except Exception as e:                          # noqa: BLE001
            r = {"committed": False, "pushed": False, "files": [], "error": f"{type(e).__name__}: {e}", "retried": 0}
        if r["pushed"] and r["files"]:
            out(f"  plans: {len(r['files'])} file(s) committed and pushed to vizneoprojects")
        elif r["pushed"] and r["retried"]:
            out(f"  plans: {r['retried']} earlier commit(s) pushed to vizneoprojects")
        elif r["error"]:
            what = f"{len(r['files'])} file(s) " if r["files"] else ""
            state_ = "committed, NOT pushed" if r["committed"] else "NOT saved"
            out(f"  plans: {what}{state_} to vizneoprojects ({r['error']}); run `dis-agent plans-check` and fix it before you stop for the day")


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
    branch_problem = wrong_branch(viz, run=run)
    if branch_problem:
        problems.append({"kind": "wrong_branch", "detail": branch_problem})
    pend = pending(viz, run=run)
    if pend:
        problems.append({"kind": "uncommitted", "detail": f"{len(pend)} planning file(s) not committed, e.g. {pend[0]}"})
    if not has_upstream(viz, run=run):
        problems.append({"kind": "no_upstream", "detail": f"{viz.name} has no upstream branch on origin, so nothing it commits is pushed"})
    ahead = unpushed(viz, run=run)
    if ahead:
        problems.append({"kind": "unpushed", "detail": f"{ahead} commit(s) in {viz.name} not pushed"})
    return problems
