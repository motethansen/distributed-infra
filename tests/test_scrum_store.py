"""Plans live in the vizneoprojects repo (owner rule 2026-12-19): linking, committing, pulling and the check."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from shared import scrum_store as store  # noqa: E402


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def world(tmp_path):
    """origin (bare), the desk machine's notes clone, a second machine's clone, and the desk machine's checkout root."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(origin), str(seed)], check=True, capture_output=True)
    git(seed, "config", "user.email", "t@example.invalid")
    git(seed, "config", "user.name", "t")
    for p in ("demo", "other"):
        (seed / p).mkdir()
        (seed / p / "product-backlog.md").write_text("# backlog\n")
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "seed")
    git(seed, "push", "-q", "origin", "HEAD:main")

    def clone(name):
        c = tmp_path / name
        subprocess.run(["git", "clone", "-q", str(origin), str(c)], check=True, capture_output=True)
        git(c, "config", "user.email", "t@example.invalid")
        git(c, "config", "user.name", "t")
        return c

    viz = clone("viz")
    root = tmp_path / "checkout"
    (root / "data" / "scrum").mkdir(parents=True)
    return {"origin": origin, "viz": viz, "other": clone("viz2"), "root": root, "tmp": tmp_path}


def write(root, rel, text):
    p = root / "data" / "scrum" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


# ── linking and migrating ────────────────────────────────────────────────────

def test_a_dry_run_changes_nothing(world):
    write(world["root"], "demo/S1/S-1.plan.json", "{}")
    lines = store.link(world["root"], world["viz"], apply=False, machine="m1", day="2026-12-19")
    assert any("demo: 1 copied" in ln for ln in lines)
    assert not (world["root"] / "data" / "scrum" / "demo").is_symlink()
    assert not (world["viz"] / "demo" / "_scrum").exists()


def test_link_moves_the_files_into_the_repo_and_links_the_folder(world):
    r, v = world["root"], world["viz"]
    write(r, "demo/S1/S-1.plan.json", '{"a": 1}')
    write(r, "demo/S1/S-1.plan.run.json", '{"ran": true}')
    write(r, "demo/S1/S-1.plan.textout.json", "raw output")
    store.link(r, v, apply=True, machine="m1", day="2026-12-19")
    link = r / "data" / "scrum" / "demo"
    assert link.is_symlink() and link.resolve() == (v / "demo" / "_scrum").resolve()
    assert (v / "demo" / "_scrum" / "S1" / "S-1.plan.json").read_text() == '{"a": 1}'
    assert (link / "S1" / "S-1.plan.run.json").exists()          # whether a plan ran is whether this file exists
    assert not (v / "demo" / "_scrum" / "S1" / "S-1.plan.textout.json").exists()
    backup = r / "data" / "scrum" / ".local-demo-2026-12-19"
    assert (backup / "S1" / "S-1.plan.textout.json").read_text() == "raw output"   # nothing is deleted


def test_a_project_without_a_local_folder_still_gets_its_link(world):
    store.link(world["root"], world["viz"], apply=True, machine="m1", day="d")
    assert (world["root"] / "data" / "scrum" / "other").is_symlink()
    write(world["root"], "other/S/x.plan.json", "{}")                      # written through the link
    assert (world["viz"] / "other" / "_scrum" / "S" / "x.plan.json").exists()


def test_a_second_run_changes_nothing(world):
    write(world["root"], "demo/S1/a.json", "1")
    store.link(world["root"], world["viz"], apply=True, machine="m1", day="d")
    again = store.link(world["root"], world["viz"], apply=True, machine="m1", day="d")
    assert all("already linked" in ln for ln in again if ln.startswith(("demo", "other")))


def test_a_different_file_in_the_repo_is_kept_and_ours_is_saved_next_to_it(world):
    r, v = world["root"], world["viz"]
    (v / "demo" / "_scrum" / "S1").mkdir(parents=True)
    (v / "demo" / "_scrum" / "S1" / "S-1.plan.json").write_text("from the repo")
    write(r, "demo/S1/S-1.plan.json", "from this machine")
    lines = store.link(r, v, apply=True, machine="m1", day="d")
    assert any("1 differ" in ln for ln in lines)
    assert (v / "demo" / "_scrum" / "S1" / "S-1.plan.json").read_text() == "from the repo"
    assert (v / "demo" / "_scrum" / "S1" / "S-1.plan.json.from-m1").read_text() == "from this machine"


def test_a_link_to_somewhere_else_is_left_alone(world):
    r = world["root"]
    elsewhere = world["tmp"] / "elsewhere"
    elsewhere.mkdir()
    (r / "data" / "scrum" / "demo").symlink_to(elsewhere, target_is_directory=True)
    lines = store.link(r, world["viz"], apply=True, machine="m1", day="d")
    assert (r / "data" / "scrum" / "demo").resolve() == elsewhere.resolve()
    assert any(ln.startswith("demo: a link to") for ln in lines)


def test_the_dailies_go_to_the_estate_scrum_folder(world):
    write(world["root"], "_all/2026-12-19.md", "# daily")
    store.link(world["root"], world["viz"], apply=True, machine="m1", day="d")
    assert (world["viz"] / "_scrum" / "daily" / "2026-12-19.md").read_text() == "# daily"


def test_nothing_is_moved_when_a_file_did_not_arrive(world, monkeypatch):
    r, v = world["root"], world["viz"]
    write(r, "demo/S1/a.json", "1")
    monkeypatch.setattr(store.shutil, "copy2", lambda *a, **k: None)      # the copy silently does nothing
    with pytest.raises(store.StoreError, match="did not reach"):
        store.link(r, v, apply=True, machine="m1", day="d")
    assert (r / "data" / "scrum" / "demo" / "S1" / "a.json").exists()
    assert not (r / "data" / "scrum" / "demo").is_symlink()


# ── committing and pulling ───────────────────────────────────────────────────

def linked(world):
    store.link(world["root"], world["viz"], apply=True, machine="m1", day="d")
    return world["viz"]


def test_sync_commits_and_pushes_the_planning_files_and_only_those(world):
    v = linked(world)
    write(world["root"], "demo/S1/S-1.plan.json", "{}")
    (v / "demo" / "product-backlog.md").write_text("someone is editing this\n")        # not a planning file
    r = store.sync(v, "scrum plans: plan demo (dis-agent)")
    assert r["committed"] and r["pushed"] and r["files"] == ["demo/_scrum/S1/S-1.plan.json"]
    assert git(v, "status", "--porcelain") == "M demo/product-backlog.md"            # still the human's, still uncommitted
    assert git(world["origin"], "log", "-1", "--format=%s", "main") == "scrum plans: plan demo (dis-agent)"


def test_sync_with_nothing_to_do_makes_no_commit(world):
    v = linked(world)
    before = git(v, "rev-parse", "HEAD")
    assert store.sync(v, "m")["committed"] is False
    assert git(v, "rev-parse", "HEAD") == before


def test_sync_after_another_machine_pushed_pulls_and_pushes(world):
    v, o = linked(world), world["other"]
    (o / "other" / "_scrum").mkdir(parents=True)
    (o / "other" / "_scrum" / "theirs.json").write_text("{}")
    git(o, "add", "-A")
    git(o, "commit", "-q", "-m", "other machine")
    git(o, "push", "-q", "origin", "HEAD:main")
    write(world["root"], "demo/S1/mine.json", "{}")
    r = store.sync(v, "m")
    assert r["pushed"], r
    log = git(world["origin"], "log", "--format=%s", "main")
    assert "other machine" in log and git(v, "ls-files", "other/_scrum/theirs.json") == "other/_scrum/theirs.json"


def test_a_failed_push_is_reported_and_the_commit_is_kept(world):
    v = linked(world)
    git(v, "remote", "set-url", "origin", str(world["tmp"] / "nowhere.git"))
    write(world["root"], "demo/S1/a.json", "{}")
    r = store.sync(v, "m")
    assert r["committed"] and not r["pushed"] and r["error"]
    assert store.unpushed(v) == 1


def test_refresh_brings_in_what_another_machine_planned(world):
    v, o = linked(world), world["other"]
    (o / "demo" / "_scrum" / "S9").mkdir(parents=True)
    (o / "demo" / "_scrum" / "S9" / "S-1.plan.run.json").write_text("{}")
    git(o, "add", "-A")
    git(o, "commit", "-q", "-m", "ran elsewhere")
    git(o, "push", "-q", "origin", "HEAD:main")
    assert store.refresh(v) is None
    assert (world["root"] / "data" / "scrum" / "demo" / "S9" / "S-1.plan.run.json").exists()


def test_refresh_reports_a_missing_remote_without_raising(world):
    v = linked(world)
    git(v, "remote", "set-url", "origin", str(world["tmp"] / "nowhere.git"))
    assert "could not pull" in store.refresh(v)


# ── the check ────────────────────────────────────────────────────────────────

def kinds(world):
    return sorted(p["kind"] for p in store.check(world["root"], world["viz"]))


def test_the_check_names_each_way_plans_stay_out_of_the_repo(world):
    write(world["root"], "demo/S1/a.json", "{}")
    assert "local_only" in kinds(world) and "not_linked" in kinds(world)
    linked(world)
    assert "uncommitted" in kinds(world)
    store.sync(world["viz"], "m")
    assert kinds(world) == []
    git(world["viz"], "remote", "set-url", "origin", str(world["tmp"] / "nowhere.git"))
    write(world["root"], "demo/S1/b.json", "{}")
    store.sync(world["viz"], "m")
    assert kinds(world) == ["unpushed"]


def test_the_check_ignores_files_that_are_not_recorded(world):
    linked(world)
    write(world["root"], "demo/S1/x.plan.textout.json", "raw")
    (world["viz"] / ".gitignore").write_text("*.textout.json\n")
    git(world["viz"], "add", ".gitignore")
    git(world["viz"], "commit", "-q", "-m", "ignore")
    git(world["viz"], "push", "-q", "origin", "HEAD:main")
    assert kinds(world) == []


# ── dis-agent runs every command through the sync ────────────────────────────

def test_a_command_that_stops_still_has_its_plans_committed(world, monkeypatch, capsys):
    import dis_agent as da
    v = linked(world)
    monkeypatch.setattr(da, "viz_repo", lambda: v)

    def failing(a):
        write(world["root"], "demo/S1/partial.plan.run.json", "{}")
        sys.exit("stopped: boom")

    class A:
        cmd, fn, project = "go", staticmethod(failing), "demo"

    with pytest.raises(SystemExit):
        da.run_command(A)
    assert "committed and pushed" in capsys.readouterr().out
    assert git(world["origin"], "log", "-1", "--format=%s", "main") == "scrum plans: go demo (dis-agent)"


def test_chat_and_ask_do_not_touch_the_repo(world, monkeypatch):
    import dis_agent as da
    v = linked(world)
    monkeypatch.setattr(da, "viz_repo", lambda: v)
    monkeypatch.setattr(da.store, "refresh", lambda *_: pytest.fail("refreshed"))
    monkeypatch.setattr(da.store, "sync", lambda *_a, **_k: pytest.fail("synced"))
    seen = []

    class A:
        cmd, fn, project = "ask", staticmethod(lambda a: seen.append(1)), None

    da.run_command(A)
    assert seen == [1]


def test_a_warning_shows_when_the_push_fails(world, monkeypatch, capsys):
    import dis_agent as da
    v = linked(world)
    git(v, "remote", "set-url", "origin", str(world["tmp"] / "nowhere.git"))
    monkeypatch.setattr(da, "viz_repo", lambda: v)

    class A:
        cmd, fn, project = "plan", staticmethod(lambda a: write(world["root"], "demo/S1/p.plan.json", "{}")), "demo"

    da.run_command(A)
    out = capsys.readouterr().out
    assert "committed, NOT pushed" in out and "plans-check" in out


# ── the alerts ───────────────────────────────────────────────────────────────

def test_next_warns_on_stderr_and_keeps_stdout_clean(world, monkeypatch, capsys):
    import dis_agent as da
    monkeypatch.setattr(da, "ROOT", world["root"])
    monkeypatch.setattr(da, "viz_repo", lambda: world["viz"])
    write(world["root"], "demo/S1/a.json", "{}")                        # a real folder: only on this machine
    da._plans_banner()
    cap = capsys.readouterr()
    assert cap.out == "" and "plans-check" in cap.err and "only exist on this machine" in cap.err


def test_next_is_quiet_when_every_plan_is_in_the_repo(world, monkeypatch, capsys):
    import dis_agent as da
    linked(world)
    monkeypatch.setattr(da, "ROOT", world["root"])
    monkeypatch.setattr(da, "viz_repo", lambda: world["viz"])
    da._plans_banner()
    assert capsys.readouterr().err == ""


def test_plans_check_exits_1_with_a_problem_and_0_without(world, monkeypatch, capsys):
    import dis_agent as da
    monkeypatch.setattr(da, "ROOT", world["root"])
    monkeypatch.setattr(da, "viz_repo", lambda: world["viz"])

    class A:
        fetch = False

    with pytest.raises(SystemExit) as e:
        da.cmd_plans_check(A)                                           # nothing linked yet
    assert e.value.code == 1 and "not_linked" in capsys.readouterr().out
    linked(world)
    da.cmd_plans_check(A)
    assert "all in vizneoprojects and pushed" in capsys.readouterr().out


def test_desk_gen_plans_flag_reports_plan_problems(world, tmp_path, capsys):
    import desk_gen
    code = desk_gen.main(["--check", "--plans", "--json", "--desks-root", str(tmp_path), "--facts-root", str(world["viz"]),
                          "--today", "2026-12-18"])
    kinds_ = [f["kind"] for f in json.loads(capsys.readouterr().out)]
    assert code == 1 and "plans_not_linked" in kinds_


# ── review round 1 (Codex, PR #90) ───────────────────────────────────────────

def test_an_earlier_conflict_copy_is_never_overwritten(world):
    r, v = world["root"], world["viz"]
    (v / "demo" / "_scrum" / "S1").mkdir(parents=True)
    (v / "demo" / "_scrum" / "S1" / "p.json").write_text("repo")
    (v / "demo" / "_scrum" / "S1" / "p.json.from-m1").write_text("an earlier machine copy")
    write(r, "demo/S1/p.json", "this machine, newer")
    store.link(r, v, apply=True, machine="m1", day="d")
    assert (v / "demo" / "_scrum" / "S1" / "p.json.from-m1").read_text() == "an earlier machine copy"
    assert (v / "demo" / "_scrum" / "S1" / "p.json.from-m1-2").read_text() == "this machine, newer"


def test_a_symbolic_link_inside_the_folder_stops_the_migration(world):
    r = world["root"]
    write(r, "demo/S1/a.json", "1")
    (r / "data" / "scrum" / "demo" / "S1" / "secret.txt").symlink_to(world["tmp"] / "somewhere-else.txt")
    with pytest.raises(store.StoreError, match="symbolic link"):
        store.link(r, world["viz"], apply=True, machine="m1", day="d")
    assert not (r / "data" / "scrum" / "demo").is_symlink() and not (world["viz"] / "demo" / "_scrum").exists()


def test_a_file_saved_while_the_folder_moves_still_reaches_the_repo(world, monkeypatch):
    r, v = world["root"], world["viz"]
    write(r, "demo/S1/a.json", "1")
    real = store._verify_copied
    calls = []

    def verify_then_a_writer_saves(loc, tgt, machine):
        real(loc, tgt, machine)
        if not calls:
            calls.append(1)
            (loc / "S1" / "late.json").write_text("saved after the check")

    monkeypatch.setattr(store, "_verify_copied", verify_then_a_writer_saves)
    store.link(r, v, apply=True, machine="m1", day="d")
    assert (v / "demo" / "_scrum" / "S1" / "late.json").read_text() == "saved after the check"


def test_pending_reads_odd_names_and_renames_exactly(world):
    v = linked(world)
    write(world["root"], 'demo/S 1/é "q".json', "{}")
    write(world["root"], "demo/S1/old.json", "{}")
    store.sync(v, "m")
    git(v, "mv", "demo/_scrum/S1/old.json", "demo/moved-out.json")
    assert store.pending(v) == ["demo/_scrum/S1/old.json"]                 # the rename away is a planning change too
    r = store.sync(v, "m")
    assert r["pushed"] and git(v, "ls-files", "demo/_scrum/S1/old.json") == ""
    write(world["root"], 'demo/S 1/é "q".json', '{"changed": true}')
    assert store.pending(v) == ['demo/_scrum/S 1/é "q".json']


def test_raw_agent_output_is_not_committed_even_when_nothing_ignores_it(world):
    v = linked(world)
    write(world["root"], "demo/S1/x.plan.textout.json", "raw")
    write(world["root"], "demo/S1/x.plan.json", "{}")
    assert store.pending(v) == ["demo/_scrum/S1/x.plan.json"]


def test_a_rebase_under_way_is_left_alone(world):
    v = linked(world)
    (v / ".git" / "rebase-merge").mkdir()
    write(world["root"], "demo/S1/a.json", "{}")
    assert "rebase is in progress" in store.refresh(v)
    r = store.sync(v, "m")
    assert not r["committed"] and "rebase is in progress" in r["error"]


def test_the_older_cli_syncs_too(world, monkeypatch):
    import scrum_cli
    called = []
    monkeypatch.setattr(scrum_cli.store, "run_synced", lambda fn, a, **kw: called.append(kw))
    monkeypatch.setattr(sys, "argv", ["scrum_cli.py", "dispatch", "--plan", "x.json"])
    scrum_cli.main()
    assert called and called[0]["cmd"] == "scrum_cli dispatch"


def test_a_sync_error_is_shown_even_when_finding_the_files_fails(world, monkeypatch, capsys):
    import dis_agent as da
    v = linked(world)
    monkeypatch.setattr(da, "viz_repo", lambda: v)

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("git status", 60)

    monkeypatch.setattr(store, "pending", boom)

    class A:
        cmd, fn, project = "plan", staticmethod(lambda a: None), "demo"

    da.run_command(A)
    out = capsys.readouterr().out
    assert "NOT saved" in out and "plans-check" in out


def test_a_commit_that_never_got_out_is_pushed_by_the_next_command(world, capsys):
    v = linked(world)
    good = git(v, "remote", "get-url", "origin")
    git(v, "remote", "set-url", "origin", str(world["tmp"] / "nowhere.git"))
    write(world["root"], "demo/S1/a.json", "{}")
    assert not store.sync(v, "scrum plans: first (dis-agent)")["pushed"] and store.unpushed(v) == 1
    git(v, "remote", "set-url", "origin", good)
    r = store.sync(v, "scrum plans: second (dis-agent)")                       # nothing new to commit
    assert r["pushed"] and r["retried"] == 1 and store.unpushed(v) == 0
    assert git(world["origin"], "log", "-1", "--format=%s", "main") == "scrum plans: first (dis-agent)"


# ── review round 2 ───────────────────────────────────────────────────────────

def test_someone_elses_unpushed_commit_is_never_published_for_them(world):
    v = linked(world)
    (v / "demo" / "product-backlog.md").write_text("# deliberate local work\n")
    git(v, "commit", "-q", "-am", "wip: not for publishing yet")
    r = store.sync(v, "scrum plans: x (dis-agent)")
    assert not r["pushed"] and "not made by the plans sync" in r["error"]
    assert "wip: not for publishing yet" not in git(world["origin"], "log", "--format=%s", "main")


def test_many_conflict_copies_are_all_recognised_by_the_verification(world):
    r, v = world["root"], world["viz"]
    (v / "demo" / "_scrum" / "S1").mkdir(parents=True)
    (v / "demo" / "_scrum" / "S1" / "p.json").write_text("repo")
    for n in range(1, 61):
        suffix = "" if n == 1 else f"-{n}"
        (v / "demo" / "_scrum" / "S1" / f"p.json.from-m1{suffix}").write_text(f"earlier {n}")
    write(r, "demo/S1/p.json", "this machine")
    store.link(r, v, apply=True, machine="m1", day="d")                         # used to raise "did not reach"
    assert (v / "demo" / "_scrum" / "S1" / "p.json.from-m1-61").read_text() == "this machine"


def test_a_new_plan_commit_does_not_carry_someone_elses_unpushed_commit_out(world):
    v = linked(world)
    (v / "demo" / "product-backlog.md").write_text("# deliberate local work\n")
    git(v, "commit", "-q", "-am", "wip: not for publishing yet")
    write(world["root"], "demo/S1/a.json", "{}")
    r = store.sync(v, "scrum plans: plan demo (dis-agent)")
    assert r["committed"] and not r["pushed"] and "not made by the plans sync" in r["error"]
    assert "wip: not for publishing yet" not in git(world["origin"], "log", "--format=%s", "main")
    assert "scrum plans: plan demo (dis-agent)" not in git(world["origin"], "log", "--format=%s", "main")


def test_a_commit_that_borrowed_the_prefix_but_touches_other_files_is_not_ours(world):
    v = linked(world)
    (v / "demo" / "product-backlog.md").write_text("# deliberate local work\n")
    git(v, "commit", "-q", "-am", "scrum plans: unfinished work")
    write(world["root"], "demo/S1/a.json", "{}")
    r = store.sync(v, "scrum plans: plan demo (dis-agent)")
    assert not r["pushed"] and "not made by the plans sync" in r["error"]
    assert "scrum plans: unfinished work" not in git(world["origin"], "log", "--format=%s", "main")


def test_a_merge_commit_is_never_published_by_the_sync(world):
    v, o = linked(world), world["other"]
    git(v, "checkout", "-q", "-b", "side")
    (v / "demo" / "side.txt").write_text("x")
    git(v, "add", "-A")
    git(v, "commit", "-q", "-m", "scrum plans: side (dis-agent)")
    git(v, "checkout", "-q", "main")
    (v / "demo" / "_scrum" / "m.json").write_text("{}")
    git(v, "add", "-A")
    git(v, "commit", "-q", "-m", "scrum plans: main side (dis-agent)")
    git(v, "merge", "-q", "--no-ff", "-m", "scrum plans: merged by hand", "side")
    r = store.sync(v, "scrum plans: x (dis-agent)")
    assert not r["pushed"] and "not made by the plans sync" in r["error"]


def test_a_missing_upstream_is_an_error_not_a_silent_success(world):
    v = linked(world)
    git(v, "branch", "--unset-upstream")
    write(world["root"], "demo/S1/a.json", "{}")
    r = store.sync(v, "scrum plans: x (dis-agent)")
    assert r["committed"] and not r["pushed"] and "no upstream" in r["error"]
    assert "no_upstream" in [p["kind"] for p in store.check(world["root"], v)]


def test_an_upstream_on_another_remote_is_refused(world):
    v = linked(world)
    git(v, "remote", "add", "backup", str(world["origin"]))
    git(v, "fetch", "-q", "backup")
    git(v, "branch", "--set-upstream-to=backup/main")
    write(world["root"], "demo/S1/a.json", "{}")
    r = store.sync(v, "scrum plans: x (dis-agent)")
    assert r["committed"] and not r["pushed"] and "no upstream branch on origin" in r["error"]


def test_an_upstream_with_another_branch_name_is_refused(world):
    v = linked(world)
    git(v, "push", "-q", "origin", "HEAD:staging")
    git(v, "fetch", "-q", "origin")
    git(v, "branch", "--set-upstream-to=origin/staging")
    write(world["root"], "demo/S1/a.json", "{}")
    r = store.sync(v, "scrum plans: x (dis-agent)")
    assert r["committed"] and not r["pushed"] and "no upstream branch on origin" in r["error"]


# ── the notes clone must be on its default branch ────────────────────────────

def test_a_notes_clone_on_a_feature_branch_is_left_alone(world):
    v = linked(world)
    git(v, "checkout", "-q", "-b", "feature/something")
    write(world["root"], "demo/S1/a.json", "{}")
    assert "not 'main'" in store.refresh(v)
    r = store.sync(v, "scrum plans: x (dis-agent)")
    assert not r["committed"] and not r["pushed"] and "feature/something" in r["error"] and r["files"]
    assert git(v, "log", "-1", "--format=%s") == "seed"                        # nothing was committed on the feature branch
    assert "wrong_branch" in [p["kind"] for p in store.check(world["root"], v)]
    git(v, "checkout", "-q", "main")
    assert store.sync(v, "scrum plans: x (dis-agent)")["pushed"]               # back on main, the plans go out


def test_a_writing_command_stops_on_the_wrong_branch_before_it_writes(world, monkeypatch):
    import dis_agent as da
    v = linked(world)
    git(v, "checkout", "-q", "-b", "feature/x")
    monkeypatch.setattr(da, "viz_repo", lambda: v)
    ran = []

    class W:
        cmd, project = "plan", "demo"
        fn = staticmethod(lambda a: (ran.append(1), write(world["root"], "demo/S1/p.plan.json", "{}")))

    with pytest.raises(SystemExit) as e:
        da.run_command(W)
    assert "not 'main'" in str(e.value) and ran == []
    assert not (v / "demo" / "_scrum" / "S1" / "p.plan.json").exists()


def test_a_reading_command_still_runs_on_the_wrong_branch(world, monkeypatch, capsys):
    import dis_agent as da
    v = linked(world)
    git(v, "checkout", "-q", "-b", "feature/x")
    monkeypatch.setattr(da, "viz_repo", lambda: v)
    ran = []

    class R:
        cmd, project = "next", None
        fn = staticmethod(lambda a: ran.append(1))

    da.run_command(R)
    assert ran == [1] and "not 'main'" in capsys.readouterr().out


def test_a_machine_without_a_notes_repo_runs_commands_quietly(tmp_path, monkeypatch, capsys):
    import dis_agent as da
    empty = tmp_path / "no-notes-repo-here"
    empty.mkdir()
    monkeypatch.setattr(da, "viz_repo", lambda: empty)
    ran = []

    class A:
        cmd, project = "plan", "demo"
        fn = staticmethod(lambda a: ran.append(1))

    da.run_command(A)
    assert ran == [1] and capsys.readouterr().out == ""
    assert store.sync(empty, "scrum plans: x (dis-agent)")["error"] is None and store.wrong_branch(empty) is None


def test_the_test_suite_never_points_at_the_real_notes_clone():
    import dis_agent as da
    assert "no-notes-repo" in str(da.viz_repo())
