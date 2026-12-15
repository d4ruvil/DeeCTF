#!/usr/bin/env python3
"""
Turn Google Form responses (challenge_form.gs) into challenge.yml files.

  Sheet -> File -> Download -> CSV, then:
  python3 scripts/form_to_yml.py responses.csv --out "/path/to/Challenges"

For every response it writes  <out>/<Folder name>/challenge.yml
(an existing challenge.yml is kept as challenge.yml.bak). The author's code
goes into the same folder (their zip). Then deploy as usual:
  python3 scripts/deploy_challenges.py "/path/to/Challenges" --dry-run --check

- One folder answered twice? The LATEST response wins (rows are in time order).
- Responses with problems are listed and skipped; the others are still written.
- Canary flags from all responses are collected into honeypots.txt for
  cheat_report.py --honeypot-file.

Needs: pyyaml (sudo apt install python3-yaml).
"""

import argparse
import csv
import importlib.util
import os
import sys

# the conversion rules live in CTFd/bulk_upload/ymlform.py (shared with the Bulk Upload page)
_p = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "..",
    "CTFd",
    "bulk_upload",
    "ymlform.py",
)
_spec = importlib.util.spec_from_file_location("ymlform", _p)
ymlform = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ymlform)
TITLES, convert, lines = ymlform.TITLES, ymlform.convert, ymlform.lines


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("csv", help="responses CSV downloaded from the Sheet")
    ap.add_argument(
        "--out",
        required=True,
        help="Challenges folder; writes <out>/<Folder name>/challenge.yml",
    )
    ap.add_argument(
        "--honeypots",
        default="honeypots.txt",
        help="canary flag list for cheat_report.py",
    )
    a = ap.parse_args()

    with open(a.csv, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        head = {h.strip(): h for h in reader.fieldnames or []}
        missing = [
            t
            for k, t in TITLES.items()
            if t not in head and k not in ("email", "time") and not k.startswith("hint")
        ]
        if missing:
            sys.exit(
                f"ERROR: CSV has no column(s) {missing}: wrong file, or form titles changed"
            )
        cols = dict(
            TITLES,
            **{f"hint{i}": f"Hint {i}" for i in (1, 2, 3)},
            **{f"hint{i}cost": f"Hint {i} cost" for i in (1, 2, 3)},
        )
        rows = [
            {k: (row.get(head.get(t, t)) or "").strip() for k, t in cols.items()}
            for row in reader
        ]

    latest = {}
    for n, r in enumerate(rows, start=2):  # row 1 is the header
        r["_row"] = n
        key = r.get("folder") or f"(row {n})"
        if key in latest:
            print(f"  note: {key}: row {n} replaces row {latest[key]['_row']}")
        latest[key] = r

    ok, problems, canaries = 0, 0, set()
    for key, r in sorted(latest.items()):
        c, probs, cans, notes = convert(r)
        who = r.get("email") or r.get("author") or "?"
        if probs:
            problems += 1
            print(f"✗ {key} (row {r['_row']}, {who})")
            for pr in probs:
                print(f"    - {pr}")
            continue
        d = os.path.join(a.out, key)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "challenge.yml")
        if os.path.exists(path):
            os.replace(path, path + ".bak")
        with open(path, "w") as f:
            f.write(
                f"# GENERATED from the challenge form ({who}, {r.get('time') or 'no timestamp'}).\n"
                f"# Change answers in the form and re-run form_to_yml.py instead of editing here.\n"
            )
            ymlform.dump(c, f)
        if notes:
            with open(os.path.join(d, "NOTES_FROM_FORM.md"), "w") as f:
                f.write(f"# Notes from {who}\n\n{notes}\n")
        canaries.update(cans)
        ok += 1
        print(f"✓ {key}  [{c['type']}, {c['track']}]  -> {path}")

    if canaries:
        old = (
            set(lines(open(a.honeypots).read()))
            if os.path.exists(a.honeypots)
            else set()
        )
        with open(a.honeypots, "w") as f:
            f.write("\n".join(sorted(old | canaries)) + "\n")
        print(
            f"\n{len(canaries)} canary flag(s) -> {a.honeypots} (use: cheat_report.py --honeypot-file {a.honeypots})"
        )
    print(f"\n{ok} written, {problems} with problems (fix in the form, then re-run).")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
