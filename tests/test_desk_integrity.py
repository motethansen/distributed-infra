"""DI-100: two writers editing the vizneoprojects backlog must not duplicate or lose a story record."""
import subprocess

import pytest

from shared import backlog_edit, scrum_flow as sf

BACKLOG = """# Demo backlog

## Open items

| ID | Story | Priority | Status | Evidence |
|---|---|---|---|---|
| DM-001 | First | High | 🔵 planned | |
"""
REL = "demo/product-backlog.md"


def git(cwd, *a):
    return subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def two_clones(tmp_path, monkeypatch):
    for k in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(k, "t")
    for k in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(k, "t@t")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    a = tmp_path / "a"
    subprocess.run(["git", "clone", "-q", str(origin), str(a)], check=True, capture_output=True)
    (a / "demo").mkdir()
    (a / REL).write_text(BACKLOG)
    (a / "notes.md").write_text("one\n")
    git(a, "add", "."); git(a, "commit", "-qm", "init"); git(a, "push", "-q", "origin", "HEAD:main")
    b = tmp_path / "b"
    subprocess.run(["git", "clone", "-q", str(origin), str(b)], check=True, capture_output=True)   # same starting checkout
    return a, b, origin


def story(n):
    return {"id": "S-1", "title": f"Story {n}"}


def test_two_writers_from_the_same_checkout_get_two_distinct_ids_and_keep_both_rows(two_clones):
    a, b, origin = two_clones
    ra = sf.register_story(a, "demo", story("from a"), "michael", "2026-11-27", "p.json")
    rb = sf.register_story(b, "demo", story("from b"), "michael", "2026-11-27", "p.json")     # b is stale until it pulls
    assert ra["pushed"] and rb["pushed"]
    assert ra["id"] != rb["id"] and {ra["id"], rb["id"]} == {"DM-002", "DM-003"}
    text = git(origin, "show", f"main:{REL}")
    rows = [l for l in text.split("\n") if l.startswith("| DM-")]
    assert [r.split("|")[1].strip() for r in rows] == ["DM-001", "DM-002", "DM-003"]
    assert "Story from a" in text and "Story from b" in text


def test_edit_file_pulls_first_and_a_stale_checkout_does_not_overwrite_a_newer_remote_row(two_clones):
    a, b, origin = two_clones
    sf.mark_story(a, "demo", "DM-001", "🏃 in progress", "worked on a", day="2026-11-27")
    assert "in progress" not in (b / REL).read_text()                    # b has not seen it
    sf.register_story(b, "demo", story("from b"), "michael", "2026-11-27", "p.json")
    text = git(origin, "show", f"main:{REL}")
    assert "🏃 in progress 2026-11-27" in text and "worked on a" in text  # a's newer row survived b's edit
    assert "Story from b" in text
    assert "demo: DM-001" in git(b, "log", "--format=%s")                 # b's checkout really pulled a's commit


def test_next_id_comes_from_the_post_pull_state(two_clones):
    a, b, _ = two_clones
    sf.register_story(a, "demo", story("from a"), "michael", "2026-11-27", "p.json")
    assert backlog_edit.next_id((b / REL).read_text()) == "DM-002"       # b's own file is stale: it would hand out DM-002 again
    seen = []
    sf.edit_file(b, REL, lambda t: (backlog_edit.add_story(t, "x")[0], seen.append(backlog_edit.next_id(t))), "add x")
    assert seen == ["DM-003"]                                            # but edit_file hands fn the pulled text


def _racing_run(on_first_push, fail_pushes=False):
    """A `run` that lets another writer push just before our first push (so it is rejected), or rejects every push."""
    state = {"pushes": 0}

    def run(cmd, **kw):
        if "push" in cmd:
            state["pushes"] += 1
            if fail_pushes:
                return subprocess.CompletedProcess(cmd, 1, "", "! [rejected] HEAD -> main (fetch first)\nerror: failed to push some refs")
            if state["pushes"] == 1:
                on_first_push()
        return subprocess.run(cmd, **kw)
    return run, state


def test_a_rejected_push_is_retried_after_pull_rebase(two_clones):
    a, b, origin = two_clones
    other = origin.parent / "c"
    subprocess.run(["git", "clone", "-q", str(origin), str(other)], check=True, capture_output=True)

    def other_writer_pushes():
        (other / "demo" / "notes.md").write_text("n\n")
        git(other, "add", "."); git(other, "commit", "-qm", "other writer"); git(other, "push", "-q", "origin", "HEAD:main")

    run, state = _racing_run(other_writer_pushes)
    r = sf.mark_story(a, "demo", "DM-001", "🏃 in progress", None, run=run, day="2026-11-27")
    assert r["pushed"] is True and r["push_error"] is None and state["pushes"] == 2
    log = git(origin, "log", "--format=%s", "main")
    assert "other writer" in log and "DM-001" in log


def test_a_push_that_still_fails_is_returned_to_the_caller_not_only_logged(two_clones):
    a, _, origin = two_clones
    run, state = _racing_run(lambda: None, fail_pushes=True)
    r = sf.mark_story(a, "demo", "DM-001", "🏃 in progress", None, run=run, day="2026-11-27")
    assert r["committed"] is True and r["pushed"] is False
    assert r["push_error"] and "failed to push" in " ".join(r["push_error"])
    assert state["pushes"] == 3                                          # retried, then gave up
    assert "in progress" not in git(origin, "show", f"main:{REL}")
    assert "DM-001" in git(a, "log", "-1", "--format=%s")                # the commit is kept locally


def test_a_failed_pull_of_a_real_remote_stops_the_edit(two_clones):
    a, _, origin = two_clones
    git(a, "remote", "set-url", "origin", str(origin) + ".gone")
    before = (a / REL).read_text()
    with pytest.raises(sf.PlanError, match="could not pull"):
        sf.mark_story(a, "demo", "DM-001", "🏃 in progress", None)
    assert (a / REL).read_text() == before


def _backlog_ids(origin):
    text = git(origin, "show", f"main:{REL}")
    return [l.split("|")[1].strip() for l in text.split("\n") if l.startswith("| DM-")]


def test_a_writer_landing_between_our_pull_and_our_push_gets_a_fresh_id_and_nothing_wedges(two_clones):
    """Probe from the S-1 review: the other writer adds a story after our pull but before our push. A rebase of our
    commit conflicts on the same table row and the id would be taken twice; the edit must be redone instead."""
    a, b, origin = two_clones
    rb = {}
    run, state = _racing_run(lambda: rb.update(sf.register_story(b, "demo", story("from b"), "michael", "2026-12-17", "p.json")))
    ra = sf.register_story(a, "demo", story("from a"), "michael", "2026-12-17", "p.json", run=run)
    assert ra["pushed"] is True and rb["pushed"] is True and state["pushes"] == 2
    assert {ra["id"], rb["id"]} == {"DM-002", "DM-003"} and ra["id"] == "DM-003"     # b won the race, a was redone
    assert _backlog_ids(origin) == ["DM-001", "DM-002", "DM-003"]
    assert git(a, "rev-list", "--left-right", "--count", "HEAD...origin/main").split() == ["0", "0"]   # not diverged
    assert git(a, "log", "--format=%s", "origin/main").count("story registered") == 2                # no stray commit
    assert sf.register_story(a, "demo", story("later"), "michael", "2026-12-17", "p.json")["id"] == "DM-004"   # still usable


def test_an_uncommitted_file_the_remote_also_changed_stops_the_pull_and_is_left_untouched(two_clones):
    a, b, origin = two_clones
    (b / "notes.md").write_text("from b\n")
    git(b, "commit", "-qam", "b notes"); git(b, "push", "-q", "origin", "HEAD:main")
    (a / "notes.md").write_text("my unsaved edit\n")
    before = git(origin, "rev-parse", "main")
    with pytest.raises(sf.PlanError, match="notes.md"):
        sf.register_story(a, "demo", story("from a"), "michael", "2026-12-17", "p.json")
    assert (a / "notes.md").read_text() == "my unsaved edit\n"          # no conflict markers, nothing stashed away
    assert git(a, "stash", "list") == ""
    assert git(origin, "rev-parse", "main") == before and (a / REL).read_text() == BACKLOG


def test_an_uncommitted_file_the_remote_did_not_change_is_kept_through_the_edit(two_clones):
    a, b, origin = two_clones
    sf.register_story(b, "demo", story("from b"), "michael", "2026-12-17", "p.json")    # the remote moves on, notes.md untouched
    (a / "notes.md").write_text("my unsaved edit\n")
    r = sf.register_story(a, "demo", story("from a"), "michael", "2026-12-17", "p.json")
    assert r["pushed"] is True and r["id"] == "DM-003"
    assert (a / "notes.md").read_text() == "my unsaved edit\n" and git(a, "stash", "list") == ""
