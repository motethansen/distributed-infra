#!/usr/bin/env python3
"""Generate the scrum desks' CLAUDE.md files from the one template, or check that they have not drifted.

  scripts/desk_gen.py --check                  every desk against the template (exit 1 when any differs, is missing, is stale or has no owner)
  scripts/desk_gen.py --check --json           the same, machine-readable
  scripts/desk_gen.py --write --only winedragons   regenerate one desk (the old file is kept as CLAUDE.md.previous)
  scripts/desk_gen.py --write                  regenerate every desk

The desks live next to the repos (default: the folder that holds this checkout; DESK_ROOT or --desks-root overrides).
The Vantage address is not stored in this public repo: set VANTAGE_URL (or pass --vantage) so the generated desks name it.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from shared import desk_template as dt  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true", help="compare every desk with the template (the default)")
    g.add_argument("--write", action="store_true", help="regenerate the desks (the old file is kept as CLAUDE.md.previous)")
    ap.add_argument("--only", action="append", help="limit --write to this project (repeatable)")
    ap.add_argument("--desks-root", default=os.environ.get("DESK_ROOT"), help="the folder holding scrum-desk* (default: the parent of this checkout)")
    ap.add_argument("--vantage", default=os.environ.get("VANTAGE_URL"), help="the Vantage Scrum page address to write into the desks")
    ap.add_argument("--today", help="YYYY-MM-DD: the day to measure 'not reviewed for 60 days' from (default: today)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    root = Path(a.desks_root).expanduser() if a.desks_root else ROOT.parent
    try:
        if a.write:
            fields = dt.load_fields()
            names = a.only or [n for n, f in fields.items() if f.get("desk") != "none"]
            for n in names:
                if n not in fields or fields[n].get("desk") == "none":
                    sys.exit(f"{n} has no desk entry in config/desk/projects.yaml")
            for n in names:
                print(f"{dt.desk_folder_name(n, fields):<32} {dt.write(root, n, fields=fields, vantage=a.vantage)}")
            return 0
        found = dt.check(root, vantage=a.vantage, today=dt.date.fromisoformat(a.today) if a.today else None)
    except dt.DeskError as e:
        sys.exit(str(e))
    if a.json:
        print(json.dumps([f.__dict__ for f in found], indent=2))
    elif not found:
        print(f"all desks match the template ({root})")
    else:
        print(f"{len(found)} problem(s) in {root}:")
        for f in found:
            print("  " + f.line())
        print("\nFix a drifted desk with `scripts/desk_gen.py --write --only <project>`; change what every desk says in config/desk/CLAUDE.template.md.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
