#!/usr/bin/env python3
"""
Builds dist/bottle.txt (the player file) from the flag. NEVER shipped to players.

File-only challenges have ONE flag shared by all teams (it's baked into the
file players download). Keep this generator so anyone can rebuild the handout
if the flag changes:  python3 solution/make_handout.py 'DeeCTF{new_flag}'
Then update `flags:` in challenge.yml to the same value.

Encoding chain (easy): flag -> ROT13 -> base64.
"""

import base64
import codecs
import os
import sys

FLAG = sys.argv[1] if len(sys.argv) > 1 else "DeeCTF{r0t13_th3n_b4s364_ahoy}"
here = os.path.dirname(os.path.abspath(__file__))
out = os.path.join(here, "..", "dist", "bottle.txt")

secret = base64.b64encode(codecs.encode(FLAG, "rot13").encode()).decode()
with open(out, "w") as f:
    f.write("A bottle washed ashore. Inside, a note in a strange hand:\n\n")
    f.write(f"    {secret}\n\n")
    f.write(
        "Scrawled underneath: 'first the sea of sixty-four, then rotate thirteen'\n"
    )
print(f"wrote {os.path.normpath(out)}")
