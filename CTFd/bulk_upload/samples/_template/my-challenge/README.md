# Challenge template (one folder = one challenge)

```
my-challenge/
  challenge.yml      REQUIRED. Every field is explained inside. Fill it in.
  dist/              files players download (ONLY these are given out). List them in challenge.yml `files:`.
  Dockerfile         container challenges only (each team gets its own instance). Delete it otherwise.
  src/               your app's code, copied into the image by the Dockerfile.
  solution/solve.py  your solver: prints the flag. Never given to players.
```

1. Rename the folder (lowercase-with-dashes, e.g. `web-login-bypass`).
2. Fill in `challenge.yml` (flags look like `DeeCTF{...}`).
3. Put player files in `dist/`, delete what you don't need.
4. Zip the folder (or many such folders) and upload the zip.
   Or upload only `challenge.yml` + the files from `dist/` together.
