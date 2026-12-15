"""
The Harbourmaster's Manifest (web, easy). SAMPLE CHALLENGE for DeeCTF authors.

Story: every crew that docks signs the harbour book and gets a manifest page.
Bug:   IDOR (Insecure Direct Object Reference). /manifest/<id> checks that you
       are signed in, but never checks that the manifest is YOURS. The
       harbourmaster signed first, so manifest #1 holds the flag.

AUTHOR NOTES (read the comments marked "AUTHOR:" and change what you need)
- The flag is read from the FLAG environment variable ONLY. On CTFd, the
  containers plugin starts one copy of this image per team and passes that
  team's random flag in FLAG. Locally, docker-compose reads it from .env.
- Everything lives in process memory: each team has its own container, so
  there is no database to reset and no team can spoil another team's instance.
"""

import os
import secrets

from flask import Flask, abort, redirect, render_template, request, session, url_for

app = Flask(__name__)

# AUTHOR: never hardcode the real flag. The fallback makes a missing env var
# obvious while testing, instead of silently serving an empty flag.
FLAG = os.environ.get("FLAG", "DeeCTF{flag_missing_check_env}")

# A new random key on every start signs the session cookie. Players can't
# forge sessions. (A restart logs everyone out, which is fine for a per-team
# instance.) AUTHOR: don't use a fixed, guessable key unless that IS the bug.
app.secret_key = secrets.token_hex(32)

# In-memory "database": manifest id -> record. #1 is the harbourmaster's.
MANIFESTS = {
    1: {
        "crew": "The Harbourmaster",
        "ship": "Office of the Port",
        "cargo": f"Sealed orders. Keep under lock: {FLAG}",
    },
    2: {
        "crew": "Old Pew's Gang",
        "ship": "The Rusty Anchor",
        "cargo": "Barrels of salted fish",
    },
    3: {
        "crew": "Mad Molly",
        "ship": "Sea Wren",
        "cargo": "Spices and a suspicious parrot",
    },
}
NEXT_ID = [100]  # player manifests start at 100, so #1-#3 are not "your" ids


@app.route("/", methods=["GET", "POST"])
def harbour_book():
    """Sign the harbour book: creates YOUR manifest and remembers its id in the session."""
    if request.method == "POST":
        crew = request.form.get("crew", "").strip()[:40] or "Nameless Crew"
        ship = request.form.get("ship", "").strip()[:40] or "Unnamed Sloop"
        mid = NEXT_ID[0]
        NEXT_ID[0] += 1
        MANIFESTS[mid] = {"crew": crew, "ship": ship, "cargo": "Nothing declared yet"}
        session["manifest_id"] = mid
        return redirect(url_for("manifest", mid=mid))
    return render_template("index.html")


@app.route("/manifest/<int:mid>")
def manifest(mid):
    if "manifest_id" not in session:  # signed in? yes, this IS checked...
        return redirect(url_for("harbour_book"))
    # VULNERABILITY (intended): no check that mid == session["manifest_id"].
    # The fix would be:  if mid != session["manifest_id"]: abort(403)
    record = MANIFESTS.get(mid) or abort(404)
    return render_template(
        "manifest.html", mid=mid, record=record, mine=session["manifest_id"]
    )


@app.errorhandler(404)
def lost_at_sea(_):
    # AUTHOR: keep errors in theme, and never print stack traces or debug info.
    return render_template(
        "index.html", error="No such manifest in the harbour book."
    ), 404


# Local run only (python app.py). In Docker, gunicorn starts the app (see Dockerfile).
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
