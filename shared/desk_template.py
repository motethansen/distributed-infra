"""The scrum desks' CLAUDE.md files, generated from ONE template plus per-project fields, and a check that flags a desk that has drifted.

Why: every project desk used to be a hand-made copy of the main desk ("copied from the main desk"). The copies went stale one by one (a Stripe rule that was
no longer true for one product, a merge rule the owner had since relaxed, "written 2026-11-14" paragraphs). Now:

  config/desk/CLAUDE.template.md   the text every desk shares, with {{placeholders}}
  config/desk/projects.yaml        the per-project fields (stable facts only; PUBLIC repo: no secrets, IPs or host names)
  config/scrum_projects.yaml       the repo URL of each project (already tracked)

`render(project)` gives the file a desk must contain. `check()` compares every desk folder with it and also reports a desk folder nobody owns,
a project with no desk entry, and fields nobody has reviewed for a while. Nothing here writes outside the desks root, and `write()` keeps the old file as CLAUDE.md.previous (never overwriting an earlier backup).
"""
from __future__ import annotations

import difflib
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "config" / "desk" / "CLAUDE.template.md"
FIELDS = ROOT / "config" / "desk" / "projects.yaml"
SCRUM_PROJECTS = ROOT / "config" / "scrum_projects.yaml"
STALE_AFTER_DAYS = 60
NO_VANTAGE_URL = "the Scrum page of Vantage on the mac-mini (ask the owner for its address; it is not written in this public repo)"

_PLACEHOLDER = re.compile(r"\{\{([a-z_]+)\}\}")
_PROJECT = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_FOLDER = re.compile(r"^scrum-desk(-[a-z0-9][a-z0-9._-]{0,63})?$")


class DeskError(ValueError):
    pass


class FactsError(DeskError):
    """The private desk-facts.md exists but cannot be read."""


@dataclass(frozen=True)
class Finding:
    project: str
    kind: str          # missing | drifted | symlink | not_a_file | unreadable | stale_fields | orphan_desk | no_entry
    detail: str

    def line(self) -> str:
        return f"{self.kind:<13} {self.project}: {self.detail}"


# ── fields ───────────────────────────────────────────────────────────────────

_TEXT_FIELDS = ("title", "source_folder", "stripe_app", "folder")


def _mapping(v, what: str) -> dict:
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise DeskError(f"{what} must be a mapping, not {type(v).__name__}")
    return v


def load_fields(path: Path = FIELDS) -> dict:
    try:
        data = _mapping(yaml.safe_load(path.read_text(encoding="utf-8")), path.name)
    except (OSError, yaml.YAMLError) as e:
        raise DeskError(f"cannot read {path.name}: {type(e).__name__}") from e
    defaults, projects = _mapping(data.get("defaults"), "defaults"), _mapping(data.get("projects"), "projects")
    out = {}
    for name, f in projects.items():
        if not _PROJECT.match(str(name)):
            raise DeskError(f"'{name}' is not a valid project name in {path.name}")
        f = dict(_mapping(f, f"projects.{name}"))
        if f.get("desk") == "none":
            out[name] = {"desk": "none"}
            continue
        merged = {**defaults, **f}
        for key in _TEXT_FIELDS:
            if merged.get(key) is not None and not isinstance(merged[key], str):
                raise DeskError(f"{name}: '{key}' must be text")
        facts = merged.get("facts")
        if facts is not None and not (isinstance(facts, list) and all(isinstance(x, str) for x in facts)):
            raise DeskError(f"{name}: 'facts' must be a list of text lines")
        if merged.get("folder") and not _FOLDER.match(str(merged["folder"])):
            raise DeskError(f"{name}: folder '{merged['folder']}' must be scrum-desk or scrum-desk-<name> (no path)")
        out[name] = merged
    return out


def load_repos(path: Path = SCRUM_PROJECTS) -> dict[str, str]:
    try:
        cfg = _mapping(yaml.safe_load(path.read_text(encoding="utf-8")), path.name)
        return {n: str(_mapping(p, f"projects.{n}").get("repo") or "") for n, p in _mapping(cfg.get("projects"), "projects").items()}
    except (OSError, yaml.YAMLError) as e:
        raise DeskError(f"cannot read {path.name}: {type(e).__name__}") from e


def private_facts(project: str, facts_root: Path | None) -> list[str]:
    """The "- fact" lines of <facts_root>/<project>/desk-facts.md (private planning notes), when that file exists."""
    if not facts_root or not _PROJECT.match(project):
        return []
    f = facts_root / project / "desk-facts.md"
    try:
        if f.is_symlink() or not f.is_file():
            return []
        text = f.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise FactsError(f"{f} cannot be read: {type(e).__name__}") from e
    return [ln[2:].strip() for ln in text.splitlines() if ln.startswith("- ") and ln[2:].strip()]


def desk_folder_name(project: str, fields: dict) -> str:
    return fields[project].get("folder") or f"scrum-desk-{project}"


def _day(v) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v))
    except ValueError as e:
        raise DeskError(f"'{v}' is not a date (use YYYY-MM-DD)") from e


# ── the rules that depend on the project ─────────────────────────────────────

def stripe_rule(f: dict) -> str:
    app = f.get("stripe_app")
    app_txt = f"`app` (`{app}`)" if app else "`app` (its value is not chosen yet: ask the owner before creating any Stripe object)"
    kind = f.get("stripe", "shared")
    standard = "See `vizneoprojects/_architecture/stripe-metadata-standard.md` and DI-084."
    if kind == "own":
        return (f"This product has its own Stripe account (the exception recorded in DI-084), so the estate account's rule about account-wide details does not apply to it. "
                f"Every Stripe object must still carry {app_txt}, `env` and `product_type`; the `app` value is a permanent accounting key and is never renamed with a brand. {standard}")
    if kind == "none":
        return ("This project has no Stripe objects. If a story adds one, stop and ask the owner which account and `app` value to use; "
                f"every Stripe object must carry `app`, `env` and `product_type`. {standard}")
    return (f"One Stripe account (the VizNeo account) serves this product. Every Stripe object must carry {app_txt}, `env` and `product_type`; "
            f"the `app` value is a permanent accounting key and is never renamed with a brand. {standard} "
            "Stripe's support e-mail, public business name and receipt sender are account-wide: never change them for one product.")


def merge_rule(f: dict) -> str:
    if f.get("merge") == "standing":
        since = f.get("merge_since")
        if not since:
            raise DeskError("merge: standing needs merge_since (the day the owner allowed it)")
        return (f"Agents may merge and deploy this project, by the owner's standing permission of {_day(since).isoformat()}, only when CI is green and an independent review "
                "(a different agent from the author) has approved. Production migrations still need the owner's explicit go. "
                "In every other case merging and deploying are the owner's, on his explicit go.")
    return "Agents never merge, deploy or run production migrations. They are the owner's, on his explicit go."


# ── render ───────────────────────────────────────────────────────────────────

def render(project: str, fields: dict | None = None, repos: dict | None = None, template: str | None = None, *, vantage: str | None = None,
           facts_root: Path | None = None) -> str:
    fields = fields if fields is not None else load_fields()
    repos = repos if repos is not None else load_repos()
    if project not in fields or fields[project].get("desk") == "none":
        raise DeskError(f"{project} has no desk entry in config/desk/projects.yaml")
    f = fields[project]
    for need in ("title", "source_folder", "reviewed"):
        if not f.get(need):
            raise DeskError(f"{project}: field '{need}' is missing in config/desk/projects.yaml")
    if not repos.get(project):
        raise DeskError(f"{project} has no repo in config/scrum_projects.yaml")
    facts = "\n".join(f"- {x}" for x in [*(f.get("facts") or []), *private_facts(project, facts_root)]) or "- (none recorded)"
    values = {"title": f["title"], "project": project, "repo": repos[project], "source_folder": f["source_folder"],
              "reviewed": _day(f["reviewed"]).isoformat(), "facts": facts, "stripe_rule": stripe_rule(f), "merge_rule": merge_rule(f),
              "vantage": (vantage or "").strip() or NO_VANTAGE_URL}
    text = template if template is not None else TEMPLATE.read_text(encoding="utf-8")

    def sub(m):
        if m.group(1) not in values:
            raise DeskError(f"the template uses {{{{{m.group(1)}}}}}, which has no value")
        return values[m.group(1)]
    out = _PLACEHOLDER.sub(sub, text)
    if not out.endswith("\n"):
        out += "\n"
    return out


# ── check and write ──────────────────────────────────────────────────────────

def _first_differences(want: str, have: str, n: int = 4) -> str:
    out = []
    for ln in difflib.unified_diff(have.splitlines(), want.splitlines(), "desk", "template", n=0, lineterm=""):
        if ln.startswith(("---", "+++", "@@")):
            continue
        out.append(("desk has:      " if ln.startswith("-") else "template has:  ") + ln[1:][:110])
        if len(out) >= n:
            break
    return "; ".join(out)


def _probe(desks_root: Path, folder: str, name: str, path: Path, want: str) -> list[Finding]:
    """What is wrong with one desk file, if anything. May raise OSError; the caller reports that as 'unreadable'."""
    if path.is_symlink() or (desks_root / folder).is_symlink():
        return [Finding(name, "symlink", f"{folder}/CLAUDE.md is (or sits in) a symbolic link; a desk must be a plain file in its own folder")]
    if path.exists() and not path.is_file():
        return [Finding(name, "not_a_file", f"{folder}/CLAUDE.md exists but is not a regular file")]
    if not path.exists():
        return [Finding(name, "missing", f"{folder}/CLAUDE.md does not exist; run `scripts/desk_gen.py --write --only {name}`")]
    raw = path.read_bytes()
    if raw == want.encode("utf-8"):
        return []
    have = raw.decode("utf-8", errors="replace")
    changed = sum(1 for ln in difflib.unified_diff(have.splitlines(), want.splitlines(), n=0, lineterm="") if ln[:1] in "+-" and ln[:3] not in ("+++", "---"))
    how = f"{changed} lines; {_first_differences(want, have)}" if changed else "line endings or trailing whitespace only"
    return [Finding(name, "drifted", f"{folder}/CLAUDE.md differs from the template in {how}")]


def check(desks_root: Path, *, fields: dict | None = None, repos: dict | None = None, template: str | None = None,
          today: date | None = None, vantage: str | None = None, facts_root: Path | None = None) -> list[Finding]:
    fields = fields if fields is not None else load_fields()
    repos = repos if repos is not None else load_repos()
    today = today or date.today()
    found: list[Finding] = []
    owned = set()
    for name, f in sorted(fields.items()):
        if f.get("desk") == "none":
            continue
        folder = desk_folder_name(name, fields)
        owned.add(folder)
        path = desks_root / folder / "CLAUDE.md"
        try:
            want = render(name, fields, repos, template, vantage=vantage, facts_root=facts_root)
        except FactsError as e:
            found.append(Finding(name, "unreadable", str(e)))
            continue
        except DeskError as e:
            found.append(Finding(name, "no_entry", str(e)))
            continue
        try:
            found.extend(_probe(desks_root, folder, name, path, want))
        except OSError as e:                         # e.g. a desk folder without search permission: report it and go on
            found.append(Finding(name, "unreadable", f"{folder}/CLAUDE.md cannot be examined: {type(e).__name__}"))
        try:
            age = (today - _day(f["reviewed"])).days
        except DeskError as e:
            found.append(Finding(name, "no_entry", f"reviewed: {e}"))
            continue
        if age > STALE_AFTER_DAYS:
            found.append(Finding(name, "stale_fields", f"its fields in config/desk/projects.yaml were last reviewed {f['reviewed']} ({age} days ago); read them against reality and update `reviewed`"))
    # a project the fleet knows but the desk list does not
    for name in sorted(repos):
        if name not in fields:
            found.append(Finding(name, "no_entry", "is in config/scrum_projects.yaml but has no entry in config/desk/projects.yaml (add one, or `desk: none`)"))
    # a desk folder nobody owns
    try:
        for d in sorted(desks_root.glob("scrum-desk*")):
            if (d.is_dir() or d.is_symlink()) and d.name not in owned:
                found.append(Finding(d.name, "orphan_desk", "is a desk folder with no entry in config/desk/projects.yaml"))
    except OSError as e:
        found.append(Finding(str(desks_root), "unreadable", f"the desks folder cannot be listed: {type(e).__name__}"))
    return found


def _write_atomically(path: Path, data: bytes) -> None:
    """Write a NEW file and rename it over the old one: other hard links to the old file keep their content."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".desk-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _backup_name(folder: Path) -> Path:
    """CLAUDE.md.previous, or the first CLAUDE.md.previous-N that is free: an earlier backup is never overwritten."""
    p = folder / "CLAUDE.md.previous"
    n = 1
    while p.exists() or p.is_symlink():
        n += 1
        p = folder / f"CLAUDE.md.previous-{n}"
    return p


def write(desks_root: Path, project: str, *, fields: dict | None = None, repos: dict | None = None, template: str | None = None,
          vantage: str | None = None, facts_root: Path | None = None) -> str:
    """Write the desk's CLAUDE.md. A different existing file is kept as CLAUDE.md.previous (or -2, -3 ...). Returns 'created', 'updated' or 'unchanged'.
    Refuses a folder that is a symbolic link or that would sit outside the desks root."""
    fields = fields if fields is not None else load_fields()
    text = render(project, fields, repos, template, vantage=vantage, facts_root=facts_root)
    folder = desks_root / desk_folder_name(project, fields)
    if folder.is_symlink() or folder.resolve().parent != desks_root.resolve():
        raise DeskError(f"{folder} is a symbolic link or outside {desks_root}; not writing")
    path = folder / "CLAUDE.md"
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise DeskError(f"{path} is a symbolic link or not a regular file; not writing")
    if path.exists():
        old = path.read_bytes()
        if old == text.encode("utf-8"):
            return "unchanged"
        _write_atomically(_backup_name(folder), old)
        _write_atomically(path, text.encode("utf-8"))
        return "updated"
    folder.mkdir(parents=True, exist_ok=True)
    _write_atomically(path, text.encode("utf-8"))
    return "created"
