# DeeCTF sample challenges

- `challenge-format.yml`: every field explained. Copy it as `challenge.yml` into your folder.
- `web-harbour-manifest/`: a **container** challenge (each team gets its own instance and flag).
- `crypto-message-in-a-bottle/`: a **file-only** challenge (players download `dist/`).

Flags look like `DeeCTF{...}`. Container flags use `flag_pattern` with `<ran_N>`, so every team's flag is different.

To submit: zip your challenge folder(s), like this sample zip, and upload it on the page you got this from.
Or upload just the `challenge.yml` together with its player files (they go to `dist/`, so list them as `dist/<name>` in `files:`).
No `challenge.yml`? Use the form instead: it asks for every field.
