# Writeup: The Harbourmaster's Manifest

_Web · Easy · NEVER shared with players before the event ends_

## TL;DR

`/manifest/<id>` checks that you're signed in, but not that the manifest is
yours (IDOR). Open `/manifest/1` and you get the harbourmaster's manifest, with the flag.

## Steps

1. **Fetch Instance** → open the link → sign the harbour book with any name.
2. You land on `/manifest/100` (or 101, 102 ...). The notice says manifests are
   numbered in signing order and the harbourmaster signed first.
3. Change the URL to `/manifest/1`.
4. The Cargo row shows `DeeCTF{1d0r_m4n1f3st_XXXXXXXXXXXX}` (different for every team).

```bash
curl -s -c j -d 'crew=a&ship=b' http://HOST:PORT/ >/dev/null
curl -s -b j http://HOST:PORT/manifest/1 | grep -o 'DeeCTF{[^}]*}'
```

## Why it works / the fix

The handler trusts the id in the URL. The fix is one line:
`if mid != session["manifest_id"]: abort(403)`.

## What players learn

Access control has to check _ownership_, not just "is logged in". IDOR is one
of the most common real-world bugs (OWASP Top 10: Broken Access Control).

## Test record (AUTHOR: fill in before you submit)

| Date       | Tested by | Where                               | Result         |
| ---------- | --------- | ----------------------------------- | -------------- |
| YYYY-MM-DD | name      | laptop (docker compose)             | solve.py OK    |
| YYYY-MM-DD | name      | CTFd test instance (Fetch Instance) | solved by hand |
