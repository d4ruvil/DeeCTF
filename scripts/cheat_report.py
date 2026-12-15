"""
Cheat report for CTFd. Read-only: it never writes to the database.

Run (in the ctfd folder):
  docker compose exec ctfd python scripts/cheat_report.py
  docker compose exec ctfd python scripts/cheat_report.py --honeypot 'DeeCTF{l3ak3d_adm1n_k3y}' --ignore-ip 203.0.113.7
  docker compose exec ctfd python scripts/cheat_report.py > report.txt

Sections:
  1. Instance flag reuse    a team submitted ANOTHER team's per-instance flag (containers plugin)
  2. Honeypot flags         someone submitted a planted fake flag (--honeypot, --honeypot-file, and the
                            config honeypot_flags that Bulk Upload fills from each challenge's canaries)
  3. Same wrong flag        2+ teams submitted the same unusual wrong answer
  4. Solve timing           two teams repeatedly solving the same challenges within seconds
  5. Shared IPs             one IP used by members of several teams

Everything here is a signal, not proof: check before you ban.
"""

import argparse
import os
from collections import defaultdict
from datetime import datetime

from sqlalchemy import create_engine, inspect, text


def accounts(conn):
    """name lookup: ('team', id) / ('user', id) -> name; user_id -> account key."""
    names, user_acc, admins = {}, {}, set()
    for r in conn.execute(text("SELECT id, name FROM teams")):
        names[("team", r.id)] = r.name
    for r in conn.execute(text("SELECT id, name, team_id, type FROM users")):
        names[("user", r.id)] = r.name
        user_acc[r.id] = ("team", r.team_id) if r.team_id else ("user", r.id)
        if r.type == "admin":
            admins.add(r.id)
    return names, user_acc, admins


def acc_of(row):
    return ("team", row.team_id) if row.team_id else ("user", row.user_id)


def _dt(v):
    return v if isinstance(v, datetime) else datetime.fromisoformat(str(v))


def submissions(conn, admins, kind):
    rows = conn.execute(
        text(
            "SELECT challenge_id, user_id, team_id, ip, provided, date FROM submissions WHERE type = :t"
        ),
        {"t": kind},
    )
    return [r for r in rows if r.user_id not in admins]


def instance_reuse(conn):
    if "container_flag_attempts" not in inspect(conn).get_table_names():
        return []
    return list(
        conn.execute(
            text(
                "SELECT challenge_id, account_id, flag_owner_account_id, ip_address, timestamp "
                "FROM container_flag_attempts WHERE is_cheating = 1 ORDER BY timestamp"
            )
        )
    )


def config_honeypots(conn):
    """Canary flags merged by Bulk Upload into config honeypot_flags (one per line)."""
    row = conn.execute(
        text("SELECT value FROM config WHERE `key` = 'honeypot_flags'")
    ).first()
    return (row.value or "").splitlines() if row else []


def honeypots(fails, solves, traps):
    traps = {t.strip().lower() for t in traps if t.strip()}
    return [s for s in fails + solves if (s.provided or "").strip().lower() in traps]


def same_wrong(fails, min_len, max_teams):
    """(challenge, answer) -> teams, for unusual wrong answers shared by 2..max_teams teams."""
    groups = defaultdict(set)
    for f in fails:
        ans = (f.provided or "").strip()
        if len(ans) >= min_len:
            groups[(f.challenge_id, ans.lower())].add(acc_of(f))
    return {k: v for k, v in groups.items() if 2 <= len(v) <= max_teams}


def solve_timing(solves, window_s, min_hits):
    """Pairs of teams that solved >= min_hits challenges within window_s of each other."""
    by_chal = defaultdict(list)
    for s in solves:
        by_chal[s.challenge_id].append((_dt(s.date), acc_of(s)))
    pairs = defaultdict(list)
    for chal, lst in by_chal.items():
        lst.sort()
        for i, (t1, a) in enumerate(lst):
            for t2, b in lst[i + 1 :]:
                gap = (t2 - t1).total_seconds()
                if gap > window_s:
                    break
                if a != b:
                    pairs[(a, b)].append((chal, int(gap)))  # a solved first
    merged = defaultdict(list)
    for (a, b), hits in pairs.items():
        merged[tuple(sorted((a, b)))] += [(c, g, a) for c, g in hits]
    return {k: v for k, v in merged.items() if len(v) >= min_hits}


def shared_ips(conn, subs, user_acc, admins, ignore, max_teams):
    ip_accs = defaultdict(set)
    for r in conn.execute(text("SELECT ip, user_id FROM tracking")):
        if r.user_id in user_acc and r.user_id not in admins and r.ip:
            ip_accs[r.ip].add(user_acc[r.user_id])
    for s in subs:
        if s.ip:
            ip_accs[s.ip].add(acc_of(s))
    shared = {ip: a for ip, a in ip_accs.items() if len(a) >= 2 and ip not in ignore}
    small = {ip: a for ip, a in shared.items() if len(a) <= max_teams}
    nat = {ip: len(a) for ip, a in shared.items() if len(a) > max_teams}
    return small, nat


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "--db", default=os.environ.get("DATABASE_URL"), help="defaults to $DATABASE_URL"
    )
    p.add_argument(
        "--honeypot", action="append", default=[], help="fake flag (repeatable)"
    )
    p.add_argument("--honeypot-file", help="file with one fake flag per line")
    p.add_argument(
        "--window",
        type=int,
        default=120,
        help="seconds between solves counted as 'together'",
    )
    p.add_argument(
        "--min-hits",
        type=int,
        default=3,
        help="challenges solved together before reporting a pair",
    )
    p.add_argument(
        "--min-len",
        type=int,
        default=6,
        help="ignore shorter wrong answers (typos, 'test')",
    )
    p.add_argument(
        "--max-teams",
        type=int,
        default=5,
        help="above this, a shared answer/IP is a common mistake/NAT",
    )
    p.add_argument(
        "--ignore-ip",
        action="append",
        default=[],
        help="known shared IP, e.g. college NAT",
    )
    a = p.parse_args()
    if not a.db:
        p.error("no database: run inside the ctfd container or pass --db")
    traps = list(a.honeypot)
    if a.honeypot_file:
        with open(a.honeypot_file) as f:
            traps += f.read().splitlines()

    with create_engine(a.db).connect() as conn:
        traps += config_honeypots(conn)
        names, user_acc, admins = accounts(conn)
        chal = {
            r.id: r.name for r in conn.execute(text("SELECT id, name FROM challenges"))
        }
        fails = submissions(conn, admins, "incorrect")
        solves = submissions(conn, admins, "correct")
        n = lambda acc: f"{names.get(acc, '?')} [{acc[0]} {acc[1]}]"  # noqa: E731
        c = lambda cid: chal.get(cid) or f"challenge {cid}"  # noqa: E731

        print(
            f"CTFd cheat report, {datetime.now():%Y-%m-%d %H:%M}. "
            f"{len(solves)} solves, {len(fails)} wrong submissions. Signals, not proof.\n"
        )

        print("== 1. Instance flag reuse (submitted another team's instance flag)")
        rows = instance_reuse(conn)
        acc_kind = "team" if any(k[0] == "team" for k in names) else "user"
        for r in rows:
            print(
                f"  {r.timestamp}  {c(r.challenge_id)}: {n((acc_kind, r.account_id))} "
                f"used flag of {n((acc_kind, r.flag_owner_account_id))}  ip={r.ip_address}"
            )
        print(f"  ({len(rows)} found)\n")

        print("== 2. Honeypot flags")
        if not traps:
            print(
                "  (no honeypots given: use --honeypot, --honeypot-file or canary flags in Bulk Upload)\n"
            )
        else:
            hits = honeypots(fails, solves, traps)
            for s in hits:
                print(
                    f"  {s.date}  {c(s.challenge_id)}: {n(acc_of(s))} submitted {s.provided!r}  ip={s.ip}"
                )
            print(f"  ({len(hits)} found)\n")

        print(
            f"== 3. Same wrong flag from 2-{a.max_teams} teams (answers >= {a.min_len} chars)"
        )
        groups = same_wrong(fails, a.min_len, a.max_teams)
        for (cid, ans), accs in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            print(f"  {c(cid)}: {ans!r} <- " + ", ".join(sorted(n(x) for x in accs)))
        print(f"  ({len(groups)} found)\n")

        print(
            f"== 4. Teams solving together (>= {a.min_hits} challenges within {a.window}s)"
        )
        pairs = solve_timing(solves, a.window, a.min_hits)
        for (x, y), hits in sorted(pairs.items(), key=lambda kv: -len(kv[1])):
            print(f"  {n(x)}  &  {n(y)}: {len(hits)} challenges")
            for cid, gap, first in hits:
                print(f"      {c(cid)}: {gap}s apart, first: {names.get(first, '?')}")
        print(f"  ({len(pairs)} pairs)\n")

        print(f"== 5. IPs shared by 2-{a.max_teams} teams")
        small, nat = shared_ips(
            conn, fails + solves, user_acc, admins, set(a.ignore_ip), a.max_teams
        )
        for ip, accs in sorted(small.items()):
            print(f"  {ip}: " + ", ".join(sorted(n(x) for x in accs)))
        print(f"  ({len(small)} found)")
        if nat:
            print(
                "  Likely NAT / campus IPs (too many teams to mean anything): "
                + ", ".join(
                    f"{ip} ({k} teams)"
                    for ip, k in sorted(nat.items(), key=lambda kv: -kv[1])
                )
            )


if __name__ == "__main__":
    main()
