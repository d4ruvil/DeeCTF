#!/usr/bin/env python3
"""Reference solver: python3 solution/solve.py [dist/bottle.txt]. Exit 0 when the flag is found."""

import base64
import codecs
import os
import re
import sys

path = (
    sys.argv[1]
    if len(sys.argv) > 1
    else os.path.join(os.path.dirname(__file__), "..", "dist", "bottle.txt")
)
text = open(path).read()
blob = re.search(r"^\s{4}(\S+)$", text, re.M).group(1)  # the indented line in the note
flag = codecs.decode(
    base64.b64decode(blob).decode(), "rot13"
)  # undo base64, then ROT13
print(f"[+] FLAG: {flag}" if flag.startswith("DeeCTF{") else "[-] FAILED")
sys.exit(0 if flag.startswith("DeeCTF{") else 1)
