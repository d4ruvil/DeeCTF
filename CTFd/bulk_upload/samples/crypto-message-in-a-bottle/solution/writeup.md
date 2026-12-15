# Writeup: Message in a Bottle

_Crypto · Easy · NEVER shared with players before the event ends_

1. `bottle.txt` holds `WG5ueXtlMGcxM19ndTNhX280ZjM2NF9udWJsfQ==`. The trailing `==` means base64.
2. Base64-decode: `Xnny{e0g13_gu3a_o4f364_nubl}`. It looks like a flag with shifted letters.
3. ROT13 → `DeeCTF{r0t13_th3n_b4s364_ahoy}`.

```bash
grep -o '[A-Za-z0-9+/=]\{20,\}' bottle.txt | base64 -d | tr 'A-Za-z' 'N-ZA-Mn-za-m'
```

CyberChef works too: "From Base64" → "ROT13".

## Test record (AUTHOR: fill in)

| Date       | Tested by | Result                                   |
| ---------- | --------- | ---------------------------------------- |
| YYYY-MM-DD | name      | solve.py OK, solved by hand in CyberChef |
