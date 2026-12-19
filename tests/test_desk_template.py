"""The scrum desks are generated from one template plus per-project fields, and a check flags a desk that has drifted."""
from __future__ import annotations

import json
import re
import sys
from datetime import date
from pathlib import Path

import pytest

from shared import desk_template as dt

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import desk_gen  # noqa: E402

TODAY = date(2026, 12, 20)
REAL = dt.load_fields()
DESKS = [n for n, f in REAL.items() if f.get("desk") != "none"]


def _tmp_fields(**extra):
    base = {"title": "Demo", "source_folder": "~/x", "reviewed": "2026-12-17", "stripe": "shared", "stripe_app": "demo", "merge": "default", "facts": ["A fact."]}
    base.update(extra)
    return {"demo": base}


REPOS = {"demo": "git@github.com:o/demo.git"}
TPL = "# Desk: {{title}} {{project}} {{repo}} {{source_folder}} {{reviewed}}\n{{facts}}\n{{stripe_rule}}\n{{merge_rule}}\n{{vantage}}\n"


@pytest.fixture
def desks(tmp_path):
    root = tmp_path / "desks"
    root.mkdir()
    for n in DESKS:
        dt.write(root, n, vantage="the board")
    return root


# ---- the real template and fields

@pytest.mark.parametrize("name", DESKS)
def test_every_real_desk_renders_cleanly(name):
    text = dt.render(name)
    assert "{{" not in text and f"-p {name}" in text
    assert f"| Project (desk name) | `{name}` |" in text


def test_every_scrum_project_has_a_desk_entry_or_says_it_has_none():
    assert set(dt.load_repos()) <= set(REAL), sorted(set(dt.load_repos()) - set(REAL))


def test_the_public_files_hold_no_ip_address_account_id_or_secret_shape():
    for p in (dt.TEMPLATE, dt.FIELDS):
        t = p.read_text(encoding="utf-8")
        assert not re.search(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", t), p.name
        assert not re.search(r"acct_[A-Za-z0-9]|sk_(live|test)_", t), p.name
        # product plans, hostnames and sign-in coupling belong in the private notes (desk-facts.md), not here
        assert not re.search(r"issuer|\bapi\.[a-z0-9-]+\.[a-z]+|https?://(?!github\.com|gitlab\.com)", t, re.I), p.name


def test_the_drifted_claims_are_gone():
    for n in DESKS:
        t = dt.render(n)
        assert "no products yet" not in t and not re.search(r"written 2026-11-14", t)
        assert "no-github-actions.md" in t and "Never add `.github/workflows`" in t
        assert "acct_" not in t and "100.76." not in t


def test_winedragons_has_its_own_stripe_account_and_the_standing_merge_permission():
    t = dt.render("winedragons")
    assert "One Stripe account (the VizNeo account)" not in t and "its own Stripe account" in t and "`winedragons`" in t
    assert "standing permission of 2026-11-28" in t and "independent review" in t and "Production migrations still need the owner's explicit go" in t


def test_other_projects_keep_the_default_merge_rule_and_the_shared_stripe_rule():
    t = dt.render("budgetapp")
    assert "Agents never merge, deploy or run production migrations." in t and "One Stripe account (the VizNeo account)" in t and "`budgetapp`" in t
    assert "since 20" not in t.split("# Shared desk rules")[0]


def test_a_project_without_stripe_says_to_ask_and_n_agents_has_no_invented_app_value():
    assert "has no Stripe objects" in dt.render("vantage")
    assert "not chosen yet" in dt.render("n-agents")


def test_the_shared_body_depends_on_nothing_but_the_project_name_and_the_vantage_address():
    """Per-project text lives in the header; the body after the marker may only vary by {{project}} and {{vantage}}."""
    body = dt.TEMPLATE.read_text(encoding="utf-8").split("# Shared desk rules", 1)[1]
    assert set(re.findall(r"\{\{([a-z_]+)\}\}", body)) <= {"project", "vantage"}
    rendered = {n: dt.render(n, vantage="the board").split("# Shared desk rules", 1)[1] for n in DESKS}
    assert all(rendered[n] == body.replace("{{project}}", n).replace("{{vantage}}", "the board") for n in DESKS)


def test_the_template_defines_the_built_outside_the_fleet_and_the_no_work_folders_cases():
    body = dt.TEMPLATE.read_text(encoding="utf-8")
    assert "--from-planned" in body and "--built-pr" in body
    assert "It has no task rows" in body and "nothing to clean" in body and "never blocks the close" in body.replace("\n", " ") or "never blocks the close" in " ".join(body.split())


# ---- render

def test_render_fills_every_placeholder():
    out = dt.render("demo", _tmp_fields(), REPOS, TPL, vantage="the board")
    assert "{{" not in out and "git@github.com:o/demo.git" in out and "- A fact." in out and "the board" in out and out.endswith("\n")


def test_an_unknown_placeholder_is_an_error():
    with pytest.raises(dt.DeskError, match="no value"):
        dt.render("demo", _tmp_fields(), REPOS, "{{nope}}")


def test_standing_merge_needs_a_date_and_a_project_needs_its_fields_and_a_repo():
    with pytest.raises(dt.DeskError, match="merge_since"):
        dt.render("demo", _tmp_fields(merge="standing"), REPOS, TPL)
    f = _tmp_fields()
    del f["demo"]["title"]
    with pytest.raises(dt.DeskError, match="'title' is missing"):
        dt.render("demo", f, REPOS, TPL)
    with pytest.raises(dt.DeskError, match="no repo"):
        dt.render("demo", _tmp_fields(), {}, TPL)
    with pytest.raises(dt.DeskError, match="no desk entry"):
        dt.render("other", _tmp_fields(), REPOS, TPL)


def test_without_a_vantage_address_the_desk_says_to_ask():
    assert "ask the owner for its address" in dt.render("demo", _tmp_fields(), REPOS, TPL)


# ---- check

def test_freshly_written_desks_pass_the_check(desks):
    assert dt.check(desks, today=date(2026, 12, 18), vantage="the board") == []


def test_a_hand_edit_is_reported_as_drift_with_the_first_differences(desks):
    p = desks / "scrum-desk-winedragons" / "CLAUDE.md"
    p.write_text(p.read_text().replace("Never `--force`", "Sometimes `--force`", 1) if "Never `--force`" in p.read_text() else p.read_text() + "\nextra line\n")
    found = dt.check(desks, today=date(2026, 12, 18), vantage="the board")
    assert [(f.project, f.kind) for f in found] == [("winedragons", "drifted")]
    assert "differs from the template" in found[0].detail and "desk has:" in found[0].detail


def test_a_stale_stripe_rule_in_one_desk_is_caught(desks):
    p = desks / "scrum-desk-winedragons" / "CLAUDE.md"
    p.write_text(p.read_text().replace("its own Stripe account", "One Stripe account (VizNeo) serves every product"))
    assert [f.kind for f in dt.check(desks, today=date(2026, 12, 18), vantage="the board")] == ["drifted"]


def test_a_missing_desk_is_reported(desks):
    (desks / "scrum-desk-molbot" / "CLAUDE.md").unlink()
    found = dt.check(desks, today=date(2026, 12, 18), vantage="the board")
    assert [(f.project, f.kind) for f in found] == [("molbot", "missing")]


def test_a_desk_folder_nobody_owns_is_reported(desks):
    (desks / "scrum-desk-ghost").mkdir()
    found = dt.check(desks, today=date(2026, 12, 18), vantage="the board")
    assert [(f.project, f.kind) for f in found] == [("scrum-desk-ghost", "orphan_desk")]


def test_a_project_with_no_desk_entry_is_reported_and_desk_none_is_accepted(tmp_path):
    repos = {"demo": "r", "newproj": "r2", "noappdesk": "r3"}
    fields = {**_tmp_fields(), "noappdesk": {"desk": "none"}}
    (tmp_path / "scrum-desk-demo").mkdir()
    dt.write(tmp_path, "demo", fields=fields, repos=repos, template=TPL)
    found = dt.check(tmp_path, fields=fields, repos=repos, template=TPL, today=date(2026, 12, 18))
    assert [(f.project, f.kind) for f in found] == [("newproj", "no_entry")]


def test_fields_not_reviewed_for_60_days_are_flagged(tmp_path):
    fields = _tmp_fields(reviewed="2026-10-01")
    dt.write(tmp_path, "demo", fields=fields, repos=REPOS, template=TPL)
    old = dt.check(tmp_path, fields=fields, repos=REPOS, template=TPL, today=date(2026, 12, 20))
    assert [f.kind for f in old] == ["stale_fields"] and "days ago" in old[0].detail
    assert dt.check(tmp_path, fields=fields, repos=REPOS, template=TPL, today=date(2026, 11, 20)) == []


def test_the_main_desk_folder_is_scrum_desk():
    assert dt.desk_folder_name("academictool", REAL) == "scrum-desk" and dt.desk_folder_name("winedragons", REAL) == "scrum-desk-winedragons"


# ---- write

def test_write_keeps_the_old_file_and_reports_what_it_did(tmp_path):
    f = _tmp_fields()
    assert dt.write(tmp_path, "demo", fields=f, repos=REPOS, template=TPL) == "created"
    assert dt.write(tmp_path, "demo", fields=f, repos=REPOS, template=TPL) == "unchanged"
    p = tmp_path / "scrum-desk-demo" / "CLAUDE.md"
    p.write_text("hand made\n")
    assert dt.write(tmp_path, "demo", fields=f, repos=REPOS, template=TPL) == "updated"
    assert (tmp_path / "scrum-desk-demo" / "CLAUDE.md.previous").read_text() == "hand made\n"
    assert "hand made" not in p.read_text()


# ---- the command

def test_cli_check_exit_codes_and_json(desks, capsys, monkeypatch):
    monkeypatch.setenv("VANTAGE_URL", "the board")
    assert desk_gen.main(["--check", "--desks-root", str(desks), "--today", "2026-12-18"]) == 0
    assert "all desks match" in capsys.readouterr().out
    (desks / "scrum-desk-vantage" / "CLAUDE.md").write_text("old\n")
    assert desk_gen.main(["--check", "--desks-root", str(desks), "--today", "2026-12-18", "--json"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out[0]["project"] == "vantage" and out[0]["kind"] == "drifted"


def test_cli_write_only_one_desk(tmp_path, capsys):
    assert desk_gen.main(["--write", "--only", "winedragons", "--desks-root", str(tmp_path)]) == 0
    assert (tmp_path / "scrum-desk-winedragons" / "CLAUDE.md").exists() and not (tmp_path / "scrum-desk-molbot").exists()
    with pytest.raises(SystemExit, match="no desk entry"):
        desk_gen.main(["--write", "--only", "academictool-app", "--desks-root", str(tmp_path)])


# ---- review hardening: paths, symlinks, bytes, backups, private facts, merge wording

def test_a_folder_that_would_leave_the_desks_root_is_refused_when_the_fields_load(tmp_path):
    for bad in ("../x", "/etc", "scrum-desk/../../x", "other-name"):
        f = tmp_path / "p.yaml"
        f.write_text(f"projects:\n  demo:\n    folder: '{bad}'\n    title: T\n")
        with pytest.raises(dt.DeskError, match="must be scrum-desk"):
            dt.load_fields(f)
    f.write_text("projects:\n  '../evil':\n    title: T\n")
    with pytest.raises(dt.DeskError, match="not a valid project name"):
        dt.load_fields(f)


def test_write_refuses_a_symlinked_folder_or_file(tmp_path):
    f = _tmp_fields()
    real = tmp_path / "elsewhere"
    real.mkdir()
    (tmp_path / "scrum-desk-demo").symlink_to(real)
    with pytest.raises(dt.DeskError, match="symbolic link"):
        dt.write(tmp_path, "demo", fields=f, repos=REPOS, template=TPL)
    assert list(real.iterdir()) == []
    (tmp_path / "scrum-desk-demo").unlink()
    (tmp_path / "scrum-desk-demo").mkdir()
    target = tmp_path / "victim.txt"
    target.write_text("keep me")
    (tmp_path / "scrum-desk-demo" / "CLAUDE.md").symlink_to(target)
    with pytest.raises(dt.DeskError, match="symbolic link"):
        dt.write(tmp_path, "demo", fields=f, repos=REPOS, template=TPL)
    assert target.read_text() == "keep me"


def test_check_flags_a_symlinked_desk_even_when_the_text_matches(tmp_path):
    f = _tmp_fields()
    real = tmp_path / "real"
    real.mkdir()
    (real / "CLAUDE.md").write_text(dt.render("demo", f, REPOS, TPL))
    (tmp_path / "scrum-desk-demo").symlink_to(real)
    assert [x.kind for x in dt.check(tmp_path, fields=f, repos=REPOS, template=TPL, today=date(2026, 12, 18))] == ["symlink"]


def test_a_crlf_only_difference_is_drift(tmp_path):
    f = _tmp_fields()
    dt.write(tmp_path, "demo", fields=f, repos=REPOS, template=TPL)
    p = tmp_path / "scrum-desk-demo" / "CLAUDE.md"
    p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
    found = dt.check(tmp_path, fields=f, repos=REPOS, template=TPL, today=date(2026, 12, 18))
    assert [x.kind for x in found] == ["drifted"] and "line endings" in found[0].detail


def test_an_earlier_backup_is_never_overwritten(tmp_path):
    f = _tmp_fields()
    dt.write(tmp_path, "demo", fields=f, repos=REPOS, template=TPL)
    p = tmp_path / "scrum-desk-demo" / "CLAUDE.md"
    for n in (1, 2, 3):
        p.write_text(f"hand made {n}\n")
        assert dt.write(tmp_path, "demo", fields=f, repos=REPOS, template=TPL) == "updated"
    d = tmp_path / "scrum-desk-demo"
    assert (d / "CLAUDE.md.previous").read_text() == "hand made 1\n"
    assert (d / "CLAUDE.md.previous-2").read_text() == "hand made 2\n" and (d / "CLAUDE.md.previous-3").read_text() == "hand made 3\n"


def test_private_facts_are_appended_when_the_notes_file_exists_and_part_of_the_check(tmp_path):
    f = _tmp_fields()
    facts = tmp_path / "notes" / "demo"
    facts.mkdir(parents=True)
    (facts / "desk-facts.md").write_text("# private\n- A private fact.\nnot a bullet\n- Another.\n")
    out = dt.render("demo", f, REPOS, TPL, facts_root=tmp_path / "notes")
    assert "- A fact.\n- A private fact.\n- Another." in out and "not a bullet" not in out
    assert "A private fact" not in dt.render("demo", f, REPOS, TPL)
    desks = tmp_path / "desks"
    desks.mkdir()
    dt.write(desks, "demo", fields=f, repos=REPOS, template=TPL)          # written without the private facts
    found = dt.check(desks, fields=f, repos=REPOS, template=TPL, today=date(2026, 12, 18), facts_root=tmp_path / "notes")
    assert [x.kind for x in found] == ["drifted"]


def test_the_template_follows_the_merge_policy_instead_of_saying_merging_is_never_the_agents():
    t = dt.render("winedragons")
    assert "never yours" not in t and "merge rule above" in t
    assert "A story built outside the fleet has no tasks to check" in t


def test_a_hard_linked_desk_file_is_replaced_not_truncated(tmp_path):
    f = _tmp_fields()
    dt.write(tmp_path, "demo", fields=f, repos=REPOS, template=TPL)
    p = tmp_path / "scrum-desk-demo" / "CLAUDE.md"
    p.write_text("hand made\n")
    other = tmp_path / "other-link.txt"
    other.hardlink_to(p)
    dt.write(tmp_path, "demo", fields=f, repos=REPOS, template=TPL)
    assert other.read_text() == "hand made\n" and "hand made" not in p.read_text()
    assert not list((tmp_path / "scrum-desk-demo").glob(".desk-*.tmp"))


def test_a_dangling_desk_symlink_is_an_orphan(tmp_path):
    f = _tmp_fields()
    dt.write(tmp_path, "demo", fields=f, repos=REPOS, template=TPL)
    (tmp_path / "scrum-desk-ghost").symlink_to(tmp_path / "nowhere")
    found = dt.check(tmp_path, fields=f, repos=REPOS, template=TPL, today=date(2026, 12, 18))
    assert [(x.project, x.kind) for x in found] == [("scrum-desk-ghost", "orphan_desk")]


def test_a_project_desk_never_tells_the_session_to_run_an_estate_wide_command():
    for n in DESKS:
        t = dt.render(n)
        assert "`dis-agent scrum`" not in t.split("# Shared desk rules", 1)[1].replace("do not run `dis-agent scrum`", "") and "dis-agent status`" not in t and "dis-agent roles`" not in t
        assert f"`dis-agent next -p {n}`" in t and f"`dis-agent review -p {n}`" in t


def test_the_standing_merge_permission_is_stated_directly():
    t = dt.render("winedragons")
    assert "Agents may merge and deploy this project, by the owner's standing permission of 2026-11-28" in t
    assert "on their own initiative" not in t


def test_the_template_examples_use_no_real_story_ids_of_other_projects():
    t = dt.TEMPLATE.read_text(encoding="utf-8")
    assert not re.search(r"\b(WD|BA|ST|CF|AT|MB|VZ)-\d{2,4}\b", t)


def test_a_directory_named_claude_md_is_a_finding_not_a_crash_and_write_refuses_it(tmp_path):
    f = _tmp_fields()
    (tmp_path / "scrum-desk-demo" / "CLAUDE.md").mkdir(parents=True)
    found = dt.check(tmp_path, fields=f, repos=REPOS, template=TPL, today=date(2026, 12, 18))
    assert [x.kind for x in found] == ["not_a_file"]
    with pytest.raises(dt.DeskError, match="not a regular file"):
        dt.write(tmp_path, "demo", fields=f, repos=REPOS, template=TPL)


def test_the_close_example_and_the_cleanup_lookup_are_scoped_to_the_project():
    for n in DESKS:
        t = dt.render(n)
        assert f"`/close {n} <sprint> <story>`" in t and f"`dis-agent review -p {n}` or the task list" in t
        assert "/close distributed-infra 1" not in t or n == "distributed-infra"


def test_an_unreadable_desk_file_is_a_finding_and_the_scan_goes_on(tmp_path, monkeypatch):
    f = {**_tmp_fields(), "second": {**_tmp_fields()["demo"]}}
    repos = {**REPOS, "second": "r2"}
    for n in ("demo", "second"):
        dt.write(tmp_path, n, fields=f, repos=repos, template=TPL)
    real = Path.read_bytes

    def deny(self):
        if self.parent.name == "scrum-desk-demo":
            raise PermissionError("no")
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", deny)
    found = dt.check(tmp_path, fields=f, repos=repos, template=TPL, today=date(2026, 12, 18))
    assert [(x.project, x.kind) for x in found] == [("demo", "unreadable")]


def test_an_unreadable_private_facts_file_is_a_finding_and_the_scan_goes_on(tmp_path):
    f = {**_tmp_fields(), "second": {**_tmp_fields()["demo"]}}
    repos = {**REPOS, "second": "r2"}
    (tmp_path / "desks").mkdir()
    for n in ("demo", "second"):
        dt.write(tmp_path / "desks", n, fields=f, repos=repos, template=TPL)
    notes = tmp_path / "notes" / "demo"
    notes.mkdir(parents=True)
    (notes / "desk-facts.md").write_bytes(b"- caf\xe9 \xff\xfe broken\n")
    found = dt.check(tmp_path / "desks", fields=f, repos=repos, template=TPL, today=date(2026, 12, 18), facts_root=tmp_path / "notes")
    assert [(x.project, x.kind) for x in found] == [("demo", "unreadable")]


@pytest.mark.parametrize("field,extra", [("reviewed", {"reviewed": "soon"}), ("merge_since", {"merge": "standing", "merge_since": "later"})])
def test_a_bad_date_in_the_fields_is_a_finding_and_the_scan_goes_on(tmp_path, field, extra):
    good = _tmp_fields()["demo"]
    f = {"demo": {**good, **extra}, "second": dict(good)}
    repos = {**REPOS, "second": "r2"}
    dt.write(tmp_path, "second", fields=f, repos=repos, template=TPL)
    found = dt.check(tmp_path, fields=f, repos=repos, template=TPL, today=date(2026, 12, 18))
    assert [(x.project, x.kind) for x in found if x.project == "demo"] == [("demo", "no_entry")]
    assert not [x for x in found if x.project == "second"]


@pytest.mark.parametrize("yaml_text", ["- a\n- b\n", "projects: [1, 2]\n", "projects:\n  demo: 5\n", "defaults: 3\nprojects: {}\n",
                                       "projects:\n  demo:\n    title: 123\n", "projects:\n  demo:\n    facts: 123\n", "projects:\n  demo:\n    facts: [1, 2]\n",
                                       "projects: {a: [\n"])
def test_a_malformed_fields_file_is_one_clear_error(tmp_path, yaml_text):
    f = tmp_path / "p.yaml"
    f.write_text(yaml_text)
    with pytest.raises(dt.DeskError):
        dt.load_fields(f)


def test_a_malformed_scrum_projects_file_is_one_clear_error(tmp_path):
    f = tmp_path / "s.yaml"
    f.write_text("projects: [1]\n")
    with pytest.raises(dt.DeskError, match="must be a mapping"):
        dt.load_repos(f)


def test_the_command_reports_a_bad_date_and_a_bad_fields_file_without_a_traceback(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit) as ex:
        desk_gen.main(["--check", "--desks-root", str(tmp_path), "--today", "tomorrow"])
    assert ex.value.code == 2 and "not a date" in capsys.readouterr().err

    def broken(*a, **k):
        raise dt.DeskError("projects must be a mapping, not int")
    monkeypatch.setattr(dt, "load_repos", broken)
    with pytest.raises(SystemExit, match="must be a mapping"):
        desk_gen.main(["--check", "--desks-root", str(tmp_path)])


def test_a_desk_folder_that_cannot_be_examined_is_a_finding_and_the_scan_goes_on(tmp_path, monkeypatch):
    f = {**_tmp_fields(), "second": {**_tmp_fields()["demo"]}}
    repos = {**REPOS, "second": "r2"}
    for n in ("demo", "second"):
        dt.write(tmp_path, n, fields=f, repos=repos, template=TPL)
    real = Path.is_symlink

    def deny(self):
        if self.name == "CLAUDE.md" and self.parent.name == "scrum-desk-demo":
            raise PermissionError("no search permission")
        return real(self)
    monkeypatch.setattr(Path, "is_symlink", deny)
    found = dt.check(tmp_path, fields=f, repos=repos, template=TPL, today=date(2026, 12, 18))
    assert [(x.project, x.kind) for x in found] == [("demo", "unreadable")]


def test_write_reports_a_failing_desk_and_still_writes_the_others(tmp_path, capsys):
    (tmp_path / "scrum-desk-molbot").mkdir()
    (tmp_path / "scrum-desk-molbot" / "CLAUDE.md").mkdir()          # a directory where the file should be
    rc = desk_gen.main(["--write", "--only", "molbot", "--only", "winedragons", "--desks-root", str(tmp_path)])
    out = capsys.readouterr().out
    assert rc == 1 and "FAILED" in out and "molbot" in out
    assert (tmp_path / "scrum-desk-winedragons" / "CLAUDE.md").exists()


def test_a_private_facts_folder_that_cannot_be_probed_is_a_finding(tmp_path, monkeypatch):
    f = _tmp_fields()
    (tmp_path / "d").mkdir()
    dt.write(tmp_path / "d", "demo", fields=f, repos=REPOS, template=TPL)
    notes = tmp_path / "notes"
    (notes / "demo").mkdir(parents=True)
    real = Path.is_symlink

    def deny(self):
        if self.name == "desk-facts.md":
            raise PermissionError("no")
        return real(self)
    monkeypatch.setattr(Path, "is_symlink", deny)
    found = dt.check(tmp_path / "d", fields=f, repos=REPOS, template=TPL, today=date(2026, 12, 18), facts_root=notes)
    assert [(x.project, x.kind) for x in found] == [("demo", "unreadable")]
