"""
Fixed-field challenge answers -> challenge.yml. Shared by scripts/form_to_yml.py (Google Form CSV)
and Admin -> Challenges -> Bulk Upload (the built-in form). Pure Python + PyYAML.
"""

import re

import yaml

# CSV column header = form question title. Keep in sync with challenge_form.gs.
TITLES = {
    "email": "Email Address",
    "time": "Timestamp",
    "author": "Author name",
    "folder": "Folder name",
    "name": "Challenge name",
    "category": "Category",
    "track": "Track",
    "difficulty": "Difficulty",
    "description": "Description",
    "initial": "Initial points",
    "decay": "Decay",
    "minimum": "Minimum points",
    "attempts": "Max attempts",
    "kind": "Challenge kind",
    "port": "Internal port",
    "conn": "Connection type",
    "pattern": "Flag pattern",
    "flag": "Static flag",
    "case": "Flag case",
    "files": "Player files",
    "tags": "Tags",
    "topics": "Topics",
    "canaries": "Canary flags",
    "notes": "Notes for organizers",
}
REQUIRED = [
    "author",
    "folder",
    "name",
    "category",
    "track",
    "difficulty",
    "description",
    "initial",
    "decay",
    "minimum",
    "kind",
]
FOLDER_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)+$")


# Any flag format (DeeCTF{...}, flag{...}, ...): the author's flag itself sets it.
PATTERN_RE = re.compile(r"^[^{}\s]+\{[^{}]*<ran_(\d+)>[^{}]*\}$")
STATIC_RE = re.compile(r"^[^{}\s]+\{[^{}]+\}$")


class Block(str):
    """A string dumped as a YAML | block (keeps the description readable)."""


yaml.SafeDumper.add_representer(
    Block, lambda d, s: d.represent_scalar("tag:yaml.org,2002:str", s, style="|")
)


def lines(s):
    return [x.strip() for x in (s or "").splitlines() if x.strip()]


def csv_list(s):
    return [x.strip() for x in (s or "").split(",") if x.strip()]


def to_int(s):
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return None


def convert(r, check_folder=True):
    """One answer set (dict by short key) -> (challenge dict, problems, canaries, notes)."""
    kind = r.get("kind", "").lower()
    container, standard = kind.startswith("container"), kind.startswith("standard")
    need = [
        k for k in REQUIRED if not (standard and k in ("decay", "minimum"))
    ]  # standard = fixed points
    p = [f"empty: {TITLES[k]}" for k in need if not r.get(k)]
    folder = r.get("folder", "")
    if check_folder and folder and not FOLDER_RE.match(folder):
        p.append(f"Folder name {folder!r} must be lowercase-with-dashes")
    nums = {k: to_int(r.get(k)) for k in ("initial", "decay", "minimum")}
    if nums["initial"] is None or (not standard and None in nums.values()):
        p.append("points must be numbers")
    elif not standard and nums["minimum"] > nums["initial"]:
        p.append("Minimum points is higher than Initial points")

    c = {
        "version": "0.1",
        "name": r.get("name"),
        "author": r.get("author"),
        "category": r.get("category"),
        "description": Block(
            r.get("description", "").replace("\r\n", "\n").strip() + "\n"
        ),
        "type": "container" if container else "standard" if standard else "dynamic",
        "extra": {
            "initial": nums["initial"],
            "decay": nums["decay"],
            "minimum": nums["minimum"],
        },
    }
    if standard:
        c["value"], c["extra"] = nums["initial"], {}
    if container:
        port = to_int(r.get("port"))
        pat = (r.get("pattern") or "").strip()
        m = PATTERN_RE.match(pat)
        if not port or not 1 <= port <= 65535:
            p.append("Internal port missing or invalid")
        if not m or int(m.group(1)) < 8:
            p.append(
                f"Flag pattern {pat!r} must look like flag{{...<ran_12>...}} with N >= 8"
            )
        c["extra"] = {
            "scoring_type": "dynamic",
            **c["extra"],
            "decay_function": "linear",
            "image": f"deectf-{folder}:latest",
            "internal_ports": str(port or ""),
            "connection_type": (r.get("conn") or "http").lower(),
            "flag_pattern": pat,
        }
        c["flags"] = []
    else:
        flag = (r.get("flag") or "").strip()
        if not STATIC_RE.match(flag):
            p.append(f"Static flag {flag!r} must look like flag{{...}}")
        case = (
            "case_insensitive"
            if "insensitive" in (r.get("case") or "").lower()
            else "case_sensitive"
        )
        c["flags"] = [{"type": "static", "content": flag, "data": case}]

    files = lines(r.get("files"))
    bad = [f for f in files if not f.startswith("dist/")]
    if bad:
        p.append(f"Player files must be in dist/: {', '.join(bad)}")
    c["files"] = files

    hints = []
    for i in (1, 2, 3):
        text = (r.get(f"hint{i}") or "").strip()
        if text:
            hints.append({"content": text, "cost": to_int(r.get(f"hint{i}cost")) or 0})
    c["hints"] = hints
    diff = (r.get("difficulty") or "").lower()
    c["tags"] = list(dict.fromkeys(([diff] if diff else []) + csv_list(r.get("tags"))))
    c["topics"] = csv_list(r.get("topics"))
    c["attempts"] = to_int(r.get("attempts")) or 0
    c["state"] = "hidden"
    c["track"] = r.get("track")
    canaries = lines(r.get("canaries"))
    if canaries:  # honeypot flags: kept in the yml for the organizers, never sent to CTFd as flags
        c["canaries"] = canaries
    return c, p, canaries, (r.get("notes") or "").strip()


def dump(c, f, header=""):
    if header:
        f.write(header)
    yaml.safe_dump(c, f, sort_keys=False, allow_unicode=True, width=100)
