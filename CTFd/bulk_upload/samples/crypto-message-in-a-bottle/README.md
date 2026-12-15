# Message in a Bottle

DeeCTF · Crypto · Easy · Track: All · author: Your Name

> For ORGANIZERS. A **file-only** challenge: no Dockerfile, no instance, no ports.
> Players download `dist/bottle.txt` and solve it offline.

| Path                       | Shipped?               | Purpose                                      |
| -------------------------- | ---------------------- | -------------------------------------------- |
| `challenge.yml`            | description/hints only | CTFd metadata, including the **static flag** |
| `dist/bottle.txt`          | **yes**                | the file players download                    |
| `solution/make_handout.py` | never                  | rebuilds `dist/bottle.txt` from a flag       |
| `solution/solve.py`        | never                  | auto-solver / check                          |
| `solution/writeup.md`      | never                  | the intended solution                        |

**Change the flag:** `python3 solution/make_handout.py 'DeeCTF{...}'`, then put the
same value in `challenge.yml` → `flags`, and run `python3 solution/solve.py` to check.

**In CTFd by hand:** type **dynamic** (dynamic scoring), initial 100 / decay 5 /
minimum 50, put the flag in the popup's Flag box (here it IS needed, unlike container
challenges), attach `dist/bottle.txt`, then Module → your track.
