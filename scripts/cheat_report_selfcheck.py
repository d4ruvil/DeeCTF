# Self-check for cheat_report.py on a throwaway SQLite DB with planted cheating. Run in the ctfd folder:
#   docker compose exec -T -e PYTHONPATH=/opt/CTFd ctfd python scripts/cheat_report_selfcheck.py
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta

DB = "sqlite:///" + tempfile.mktemp(suffix=".db")
os.environ["DATABASE_URL"] = DB
os.environ.pop("REDIS_URL", None)

from CTFd import create_app  # noqa: E402
from CTFd.config import TestingConfig  # noqa: E402


class C(TestingConfig):
    SQLALCHEMY_DATABASE_URI = DB
    CACHE_TYPE = "simple"
    SAFE_MODE = False  # creates the containers plugin tables too


app = create_app(C)
with app.app_context():
    from sqlalchemy import text

    from CTFd.models import (
        Challenges,
        Configs,
        Fails,
        Solves,
        Teams,
        Tracking,
        Users,
        db,
    )

    T = [Teams(name=f"team{i}", email=f"t{i}@x.y", password="p") for i in range(5)]
    db.session.add_all(T)
    db.session.commit()
    U = [
        Users(name=f"u{i}", email=f"u{i}@x.y", password="p", team_id=T[i].id)
        for i in range(5)
    ]
    admin = Users(name="root", email="r@x.y", password="p", type="admin")
    ch = [
        Challenges(name=f"chal{i}", description="d", value=100, category="c")
        for i in range(4)
    ]
    db.session.add_all(U + [admin] + ch)
    db.session.commit()
    t0 = datetime(2026, 1, 1, 10, 0, 0)

    def sub(cls, i, c, provided, sec, ip="10.0.0.%d"):
        db.session.add(
            cls(
                user_id=U[i].id,
                team_id=T[i].id,
                challenge_id=ch[c].id,
                provided=provided,
                ip=ip % i if "%" in ip else ip,
                date=t0 + timedelta(seconds=sec),
            )
        )

    for c in range(3):  # team0 and team1 solve 3 challenges 20s apart -> pair
        sub(Solves, 0, c, "ok", c * 3600)
        sub(Solves, 1, c, "ok", c * 3600 + 20)
    sub(Solves, 2, 0, "ok", 5000)  # team2: one solve, far away -> not paired
    sub(Fails, 2, 3, "DeeCTF{w4rong_but_s4me}", 100)  # same unusual wrong answer
    sub(Fails, 3, 3, "deectf{w4rong_but_s4me}", 200)
    sub(Fails, 4, 3, "test", 300)  # too short -> ignored
    sub(Fails, 3, 2, "DeeCTF{l3ak3d_adm1n_k3y}", 400)  # honeypot (--honeypot)
    sub(
        Fails, 4, 1, "deectf{c4n4ry_1n_c0nf1g}", 450
    )  # honeypot (config honeypot_flags, from Bulk Upload canaries)
    db.session.add(
        Configs(
            key="honeypot_flags", value="DeeCTF{other_canary}\nDeeCTF{C4N4RY_1n_c0nf1g}"
        )
    )
    db.session.add(
        Fails(
            user_id=admin.id,
            challenge_id=ch[3].id,
            provided="DeeCTF{w4rong_but_s4me}",
            ip="10.9.9.9",
            date=t0,
        )
    )  # admin -> ignored
    db.session.add_all(
        [
            Tracking(ip="198.51.100.5", user_id=U[2].id),
            Tracking(ip="198.51.100.5", user_id=U[4].id),
        ]
    )
    db.session.add_all(
        [Tracking(ip="203.0.113.7", user_id=U[i].id) for i in range(5)]
    )  # campus NAT
    db.session.commit()
    db.session.execute(
        text(
            "INSERT INTO container_flag_attempts (challenge_id, account_id, user_id, submitted_flag_hash, is_correct, "
            "is_cheating, flag_owner_account_id, ip_address, timestamp) VALUES (:c, :a, :u, 'h', 0, 1, :o, '10.0.0.4', :t)"
        ),
        {"c": ch[1].id, "a": T[4].id, "u": U[4].id, "o": T[0].id, "t": t0},
    )
    db.session.commit()

script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cheat_report.py")
out = subprocess.run(
    [
        sys.executable,
        script,
        "--db",
        DB,
        "--honeypot",
        "DEECTF{l3ak3d_adm1n_k3y}",
        "--max-teams",
        "4",
    ],
    capture_output=True,
    text=True,
    check=True,
).stdout
print(out)


def section(i):
    return out.split(f"== {i}.")[1].split("\n== ")[0]


assert "team4 [team 5] used flag of team0 [team 1]" in section(1)
assert "team3" in section(2) and "team4" in section(2) and "(2 found)" in section(2)
assert (
    "w4rong_but_s4me" in section(3)
    and "(1 found)" in section(3)
    and "root" not in section(3)
)
assert "team0 [team 1]  &  team1 [team 2]: 3 challenges" in section(
    4
) and "(1 pairs)" in section(4)
assert "198.51.100.5: team2 [team 3], team4 [team 5]" in section(
    5
) and "203.0.113.7 (5 teams)" in section(5)
print("ALL OK")
