# DeeCTF challenge author guide

This guide explains how to package a challenge for DeeCTF and submit it. The organisers give you
a private link of the form `https://<ctf host>/submit/<token>`. You need no account.

Start from the downloads on that page:

- **Sample zip**: two working challenges. One is a container challenge and one is file-only.
- **Zip format (empty template)**: an empty `my-challenge/` folder to fill in.
- **Sample yml**: a filled-in `challenge.yml`.
- **Yml format (every field explained)**: `challenge-format.yml`.

## 1. Folder layout

One folder = one challenge. Name it in lowercase with dashes, for example `web-login-bypass`.

```
my-challenge/
  challenge.yml       REQUIRED: everything DeeCTF needs to create the challenge
  dist/               files players download (ONLY these are given out)
  Dockerfile          container challenges only
  src/                your app's code, copied into the image by the Dockerfile
  solution/solve.py   your solver (never given to players)
  solution/writeup.md optional
```

## 2. challenge.yml

```yaml
version: "0.1"
name: "My Challenge" # REQUIRED, unique: an existing challenge with this name is UPDATED
author: "Your Name"
category: "Web" # REQUIRED
description: | # REQUIRED, Markdown. Say WHAT to do, not HOW.
  Find the flag.

  Flag format: `DeeCTF{...}`
type: standard # REQUIRED: standard | dynamic | container
```

### Pick one type

**standard**: one flag for everyone, fixed points.

```yaml
type: standard
value: 100
flags:
  - type: static
    content: "DeeCTF{replace_me}"
    data: case_sensitive # or case_insensitive
```

**dynamic**: one flag for everyone. Points drop as more teams solve it. This is about scoring,
not about the flag.

```yaml
type: dynamic
extra:
  initial: 200 # points at the start
  decay: 5 # points lost per solve
  minimum: 50 # never below this
flags:
  - type: static
    content: "DeeCTF{replace_me}"
    data: case_sensitive
```

**container**: every team gets its own instance and its own flag.

```yaml
type: container
extra:
  scoring_type: dynamic # or standard (then set `value:`)
  initial: 200
  decay: 5
  minimum: 50
  decay_function: linear
  image: "deectf-my-challenge:latest" # use deectf-<folder name>:latest
  internal_ports: "5000" # port(s) the app listens on INSIDE the container, comma separated
  connection_type: "http" # http | https | tcp | ssh
  flag_pattern: "DeeCTF{my_bug_<ran_12>}" # MUST contain <ran_N>
  # command: "..."                        # optional; {FLAG} in it is replaced by the team's flag
flags: [] # MUST be empty
```

### Flag patterns (`<ran_N>`)

- `<ran_N>` is replaced by N random characters. Each team gets a different flag, and DeeCTF
  detects when a team submits another team's flag.
- Use N ≥ 8. The forms reject a smaller N. A yml with a smaller N is raised to 8, and the largest
  allowed value is 128.
- Your app reads its flag from the **`FLAG` environment variable**. Never put the flag in the
  Dockerfile (`ENV FLAG=...`) or in the image: `docker history` would reveal it.
- Any `word{...}` format works. The forms check that a pattern looks like `word{...<ran_N>...}`
  and that a static flag looks like `word{...}`.

### Optional fields

```yaml
files: # only files inside dist/
  - dist/handout.txt
hints: # cost = points to unlock (0 = free); order them vague → almost-spoiler
  - content: "First hint"
    cost: 0
tags: [easy, web] # players see these
topics: [IDOR] # admins only; set only when the challenge is first created
attempts: 0 # 0 = unlimited
state: hidden # leave hidden; organisers publish
track: All # a track name the organisers gave you, or All
connection_info: "..." # optional, shown to players
canaries: # optional fake flags you hide in the challenge;
  - "DeeCTF{n0t_th3_r34l_fl4g}" # anyone who submits one is reported to the organisers
```

## 3. Container challenges: the Dockerfile

- Use a small, pinned base image, for example `python:3.12-slim`. Every team runs a copy of your
  image.
- Copy only `src/`. Never copy `solution/`, `dist/` or `.env` into the image. A `.dockerignore`
  is a good safety net.
- Run the app as a normal user (`USER player`), not root, unless becoming root is part of the
  challenge.
- `EXPOSE` the port that matches `internal_ports`.
- The organisers' server builds the image with limits (by default 2 GB RAM and 15 minutes; they
  can change these). The build has internet access for `pip` and `apt`.
- Inside the instance, the container runs with all capabilities dropped except CHOWN, SETUID and
  SETGID, with a memory cap (by default 512m) and a process limit.

## 4. solution/solve.py (the solve check)

The organisers can press **Test with solve.py**. Your solver runs in a throwaway container
(`python:3.12-slim` with `requests` and `pycryptodome` installed), in `/chal`, with a time limit
(180 s by default). The check **passes if the expected flag appears in your solver's stdout**.
Keep the solver non-interactive.

- **Container challenge**:
  - Your image is built and started on an internal network with **no internet**, using a test flag
    like `DeeCTF{deploy_check_xxxxxxxxxxxx}`. The part before `{` is taken from your
    `flag_pattern`.
  - Only `solution/` and `dist/` are copied to `/chal`.
  - The check waits up to 30 s for your port to open.
  - Your solver is called as `python solution/solve.py http://<host>:<port>` (`https://` for
    https), or `python solution/solve.py <host> <port>` for tcp and ssh.
  - Do not hard-code the flag: print what you extract from the instance.
- **standard or dynamic challenge**:
  - The whole folder is copied to `/chal` and `python solution/solve.py` runs **with no network**
    and no arguments.
  - It must print one of the `flags:` contents, so read your files from `dist/`.

## 5. How to submit

On your `/submit/<token>` page:

- **One challenge (form)**:
  1. Fill in every field marked *.
  2. For container challenges, upload a **Source code (.zip)** of your folder with the
     `Dockerfile` at its top.
  3. Add any **Files for players**.
  4. Fill in **Your email or phone** and, optionally, **Notes for the organizers**.

  The form writes `challenge.yml` for you.

- **Upload zip / challenge.yml**: either
  - **one zip** of one or more challenge folders, each with a `challenge.yml` (each folder
    becomes its own submission; the page lists any folder that was refused and why), or
  - **one `challenge.yml` with its player files** selected together. The files go to `dist/`, so
    list them as `dist/<name>` in `files:`. This path does not work for container challenges,
    which need a Dockerfile, so use a zip for those.

Nothing goes live by itself: the organisers review and import it. If you submit the same
challenge name again from your link, it replaces your earlier version.

### Limits (defaults; the organisers may change them)

- At most 500 MB per upload, and 500 MB once the zip is extracted.
- At most 25 submissions waiting for review per link. Re-submitting an existing name always works.
- A shared storage cap for all authors (5 GB).
- `challenge.yml` uploaded on its own: at most 1 MB.
- 20 uploads per 5 minutes.

Organisers who have the CLI can also validate a folder locally with
`python3 scripts/deploy_challenges.py <folder> --dry-run --check`. Note that `--check` runs your
`solve.py` directly on that machine, not in a sandbox.

## 6. Common rejection reasons

These are the messages you may see, and how to fix each one.

| Message                                                                                          | Fix                                                   |
| ------------------------------------------------------------------------------------------------ | ----------------------------------------------------- |
| ``missing `name` `` / `category` / `description` / `type`                                        | Add the field                                         |
| `unknown type 'x' (container / dynamic / standard)`                                              | Use one of the three types                            |
| `container: missing extra.image` (or `internal_ports`, `connection_type`, `flag_pattern`)        | Fill in all four `extra:` fields                      |
| `container: flag_pattern has no <ran_N>: every team would get the SAME flag`                     | Add `<ran_12>` (N ≥ 8)                                |
| ``container: `flags` must be empty``                                                             | Use `flags: []`; the flag comes from `flag_pattern`   |
| `container: no Dockerfile` / `Container challenge: upload a .zip that has the Dockerfile`        | Put the Dockerfile at the top of the folder or zip    |
| ``file-only: `flags` is empty``                                                                  | Add a flag                                            |
| ``standard: missing `value` ``                                                                   | Add `value:`                                          |
| `dynamic: extra needs initial, decay, minimum`                                                   | Add all three                                         |
| `Minimum points is higher than Initial points` / `points must be numbers`                        | Fix the numbers (forms)                               |
| `Points must be between X and Y`, `Category ... is not allowed`, `Difficulty ... is not allowed` | Use the choices in the form (form submissions only)   |
| `Flag pattern '...' must look like flag{...<ran_12>...} with N >= 8`                             | Fix the pattern (forms)                               |
| `Static flag '...' must look like flag{...}`                                                     | Use `word{...}` (forms)                               |
| `Internal port missing or invalid`                                                               | A port from 1 to 65535 (forms)                        |
| `file not found: dist/x`                                                                         | The file is not in the upload                         |
| `file x is not in dist/ (only dist/ is meant for players)` / `Player files must be in dist/`     | Move player files to `dist/`                          |
| `file x points outside the challenge folder`                                                     | Use a path inside the folder                          |
| `` `canaries` must be a list of fake flags (text) `` / `a canary is the same as the real flag`   | Fix `canaries:`                                       |
| `track 'X' has no module linked to an audience of that name`                                     | Use a track name the organisers gave you, or `All`    |
| `same name as <folder>`                                                                          | Two folders in one upload have the same `name`        |
| `image name 'x' is used by the platform itself: pick another name`                               | Use `deectf-<folder>:latest`                          |
| `challenge.yml: ...`                                                                             | The YAML does not parse: check indentation and quotes |
| `no challenge.yml: submit this one with the form instead`                                        | Add a `challenge.yml`, or use the form                |
| `Upload ONE .zip, or ONE challenge.yml (plus its player files)`                                  | Upload exactly one zip, or one yml plus files         |
| `zip is bigger than N MB when extracted` / `Upload too big: at most N MB at once`                | Make it smaller (no `node_modules`, no big images)    |
| `unsafe path in zip` / `zip has more than 20000 files`                                           | Re-create the zip from the folder                     |
| `N submissions are already waiting for review`                                                   | Ask the organisers to review first                    |
| `The organizers' submission storage is full: contact them`                                       | Contact the organisers                                |
| `empty: <field>`                                                                                 | Fill in the required form field                       |
