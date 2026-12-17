# DeeCTF admin guide

This guide is for the people who run a DeeCTF event. It follows the event from install to
clean-up. Menu paths are written as **Admin → X → Y**. Unless a step says otherwise, every
command runs in the repository root (the folder that holds `docker-compose.yml`).

Most DeeCTF pages are in the admin navbar under the **DeeCTF** dropdown: Anti-cheat,
Login & 2FA, Registration, First blood, Certificates, Live ops, Roles, Writeups, Archive and
Library. **Tracks** and **Instances** have their own navbar links. Bulk Upload is the upload icon
next to the **Challenges** heading. Every feature that changes the game (first blood, writeups,
certificates, approval mode and so on) is **off by default**.

Contents:

1. [Install and secure](#1-install-and-secure)
2. [Before the event](#2-before-the-event)
3. [During the event](#3-during-the-event)
4. [After the event](#4-after-the-event)
5. [Troubleshooting](#5-troubleshooting)
6. [Checks](#6-checks)
7. [Settings reference](#7-settings-reference)

---

## 1. Install and secure

### Services

`docker-compose.yml` runs these services:

| Service        | Role                                                                                    | Exposed               |
| -------------- | --------------------------------------------------------------------------------------- | --------------------- |
| `nginx`        | HTTPS termination; port 80 only redirects to 443                                        | host 80, 443          |
| `ctfd`         | The DeeCTF app: gunicorn with gevent, `WORKERS=8`                                       | internal 8000 only    |
| `db`           | MariaDB 10.11, data in `.data/mysql`                                                    | internal network only |
| `cache`        | Redis with `--notify-keyspace-events Ex` (exact instance expiry), data in `.data/redis` | internal network only |
| `docker-guard` | Docker API policy proxy; the only service that mounts `/var/run/docker.sock`            | `guard` network only  |

Uploads (challenge files, author submissions, the library, archives) live in `.data/CTFd/uploads`.
Logs are in `.data/CTFd/logs`.

### Secrets (`.env`)

Compose reads `SECRET_KEY`, `MARIADB_ROOT_PASSWORD`, `MARIADB_PASSWORD` and `DOCKER_GUARD_TOKEN`
from `.env` and will not start if any of them is missing. Keep the file at `chmod 600`.

- `SECRET_KEY` must stay the same across restarts. If it changes, everyone is logged out, and
  with 8 workers the workers would disagree with each other.
- MariaDB uses its passwords only on the **first** start of `.data/mysql`. To rotate a password,
  run `ALTER USER` in the running database first, then edit `.env`, then `docker compose up -d`.
- `FLASK_SKIP_DOTENV=1` in the ctfd service is intentional. The repository (including `.env`) is
  mounted read-only at `/opt/CTFd`, and this setting stops the `flask` CLI from loading `.env`.

### HTTPS

- `scripts/gen_cert.sh <hostname-or-IP>` writes a self-signed certificate to
  `conf/nginx/certs/cert.pem` and `key.pem`. The certificate covers localhost, 127.0.0.1 and your
  argument. Browsers will show a warning until the certificate is trusted.
- **Real domain:** get a Let's Encrypt certificate and copy the full chain to
  `conf/nginx/certs/cert.pem` and the key to `conf/nginx/certs/key.pem`. Repeat the copy whenever
  the certificate renews.
- After any certificate change, run `docker compose restart nginx`.
- `SESSION_COOKIE_SECURE=true` is set in the ctfd service. It keeps the login cookie off the
  plain-HTTP challenge ports. Turn it off only if you serve the site without HTTPS.
- Command-line tools (`deploy_challenges.py`, `load_test.py`) read `CTFD_URL=https://<host>` and
  `CTFD_VERIFY=conf/nginx/certs/cert.pem`. `CTFD_VERIFY=0` skips the certificate check, which is
  not recommended.

**Put challenges on a different hostname.** Browsers send cookies by hostname, not by port. If
CTFd and the challenge instances share a hostname, a challenge with a code-execution bug can steal
players' cookies. Serve CTFd on a domain and the challenges on the bare IP, or use two IPs. Set
the challenge hostname in **Instances → Settings → Connection Hostname (for users)**. For the
two-IP setup, also set **Bind Challenge Ports To**.

### HTTPS without warnings

For a local event, use a local certificate authority (CA) and trust its **public CA
certificate** on each client. Run this in the live installation, with nginx already running:

```bash
scripts/trust_cert.sh ctf.lan 192.168.1.20
```

Replace those arguments with the DNS names and LAN IPs participants will actually use.
Multiple names, IPv4 addresses and IPv6 addresses are accepted; `localhost`, `127.0.0.1`
and the server's hostname are always included. DNS names must resolve to this server separately.

The helper uses OpenSSL to create `conf/nginx/certs/deectf-local-ca.key` (mode 600) and
`deectf-local-ca.crt` once, then reuses that CA. It issues a 397-day server certificate at
nginx's existing `cert.pem` / `key.pem` paths, backs up the previous pair as `.bak`, runs
`docker compose exec -T nginx nginx -t`, and reloads nginx. If testing or reloading fails,
it restores the previous pair. Each successful replacement overwrites the previous `.bak`
pair. Run the helper again before expiry or when the names/IPs change, supplying all extra
names you still need. An incomplete CA pair must be restored before retrying; an expired
CA must be replaced and trusted again on every client.

The script prints commands with the full CA path but never changes system or browser trust
stores. On another device, first copy **only** `deectf-local-ca.crt` there and adjust the path:

```bash
# Ubuntu system trust (run on each client)
sudo cp conf/nginx/certs/deectf-local-ca.crt /usr/local/share/ca-certificates/deectf-local-ca.crt
sudo update-ca-certificates

# Chrome / Brave / Chromium NSS trust, as the browser's user
# certutil comes from libnss3-tools: sudo apt install libnss3-tools
# Only if the NSS database does not exist:
mkdir -p "$HOME/.pki/nssdb"
certutil -N --empty-password -d "sql:$HOME/.pki/nssdb"
certutil -d "sql:$HOME/.pki/nssdb" -A -t C,, -n DeeCTF-local-CA -i conf/nginx/certs/deectf-local-ca.crt
```

- **Firefox:** Settings → Privacy & Security → Certificates → View Certificates →
  Authorities → Import; select the CA `.crt` and allow it to identify websites.
- **Android:** copy the CA `.crt` to the device, then use Settings → Security → Encryption &
  credentials → Install a certificate → CA certificate (labels vary by device).
- **iOS:** open the copied CA `.crt`, install its profile under Settings → General →
  VPN & Device Management, then enable full trust under General → About → Certificate Trust Settings.

Restart the browser and use a hostname/IP listed in the certificate. For the CLI tools,
set `CTFD_VERIFY=conf/nginx/certs/deectf-local-ca.crt`. Keep the CA private key on the server;
anyone with that key can issue certificates trusted by these clients. Public deployments
should use the real-domain certificate procedure above. `scripts/install.sh` keeps its
existing behavior and preserves existing certificates.

### Deploying updates

`scripts/deploy.sh` copies **committed** changes from a clean Git checkout into an existing
live installation. Run it from the source checkout. The default source is the helper's
repository (`/home/ubuntu/DeeCTF-push` here), the live directory is `/home/ubuntu/ctfd`, and
the target ref is `main`. Build and commit any required generated theme assets before deploying.
The helper does not build frontend assets or commit code. It refuses staged, unstaged or
untracked source changes, even when deploying a different ref.

For the first deployment, identify the commit that matches the live code and supply it as
`--from`. Replace `PREVIOUS_REF` below with that commit or tag; do not guess the baseline:

```bash
PREVIOUS_REF=previous-live-tag
scripts/deploy.sh --from "$PREVIOUS_REF" --dry-run
scripts/deploy.sh --from "$PREVIOUS_REF"
```

After success, the helper records the target commit in the live `.deectf-deployed-ref`.
Subsequent deployments read that marker automatically:

```bash
scripts/deploy.sh --dry-run
scripts/deploy.sh

# Explicit source, live folder, ref and HTTPS endpoint
scripts/deploy.sh --source /home/ubuntu/DeeCTF-push --live /home/ubuntu/ctfd \
  --ref main --url https://127.0.0.1:8443/login --dry-run
```

`DEECTF_SOURCE`, `DEECTF_LIVE`, `DEECTF_REF` and `DEECTF_LOGIN_URL` provide the same defaults;
flags override them. Without `--url`, the helper discovers nginx's published HTTPS port
through Compose. It probes `/login` with certificate verification disabled so existing
self-signed installations can still deploy; this is a local availability check.

Before writing, it compares every affected live file against the old commit, including
content and executable mode. An added path that already exists is also a conflict. It lists
conflicts and stops. Inspect those edits first; `--force` explicitly allows overwriting them.
Changed symlinks, hard links, submodules and file/directory transitions are refused, even
with `--force`. Source and live directories must be separate and non-nested.

Each ordinary deployment first saves a code snapshot at
`~/deectf-code-snapshot-before-deploy-<UTC-date-time>-<pid>.tar.gz`. It excludes `.data`,
`node_modules`, `.env`, TLS material, the approval CSV, internal setup notes and `.git`.
This is a **code** snapshot; keep using `scripts/backup.sh` for database/uploads backups.
The helper never synchronizes `.env`, `.data/`, `conf/nginx/certs/`,
`CTFd/tracks/approved.csv` or `SERVER_SETUP_PROMPT.md`, even if Git tracks them.

Changes under `CTFd/`, `requirements*`, `Dockerfile` or `docker-compose.yml` trigger an app
restart. Changes under `conf/nginx/` trigger nginx configuration validation and reload.
Dockerfile or requirements changes pause **after copying**, with exit status 2, and print a
manual rebuild command. Complete that rebuild, then resume using the same source/ref/from
options as the first invocation:

```bash
(cd /home/ubuntu/ctfd && docker compose up -d --build ctfd)
scripts/deploy.sh --resume
# If the original command supplied --from, repeat it on resume:
# scripts/deploy.sh --from "$PREVIOUS_REF" --resume
```

`--resume` checks that every affected live path already matches the target commit; it skips
copying and snapshotting. It is also useful after a failed health check once the underlying
service issue is fixed. It cannot prove that an image was rebuilt: complete the printed
command before resuming. Compose service-definition changes may also require the owner to
run `docker compose up -d` to recreate affected services; a restart alone does not apply new
container settings.

Finally, the helper clears only the memoized `get_asset_json` cache entry (never sessions),
waits for HTTPS `/login` to return 200, and runs the live `scripts/check_all.sh`. That check
includes services, self-checks, logs, free disk space and backup freshness. Only a complete
pass advances the deployment marker. A failure leaves copied files in place and keeps the
old marker; the snapshot path is printed for recovery. `--dry-run` prints file and service
decisions without making snapshots, copying files, calling services or writing the marker.

### docker-guard

The ctfd container has no Docker socket. It talks to `tcp://docker-guard:2375` (set as
`DOCKER_HOST`) and sends the `X-Docker-Guard-Token` header. docker-guard (`guard/guard.py`) denies
by default. It only allows:

- creating containers with the label `ctfd.managed=true` or `deectf.solvecheck=1`. Each one must
  have a memory limit. Only the capabilities CHOWN, SETUID and SETGID may be added. Privileged mode,
  host mounts, host network and host PID are refused, and so is any host port below 1024.
- starting, stopping, reading logs of and removing only those labelled containers, and the same
  for networks with those labels.
- image builds (no host network), but they may only overwrite tags that start with `deectf-` or
  that DeeCTF built itself. Image pulls are allowed, and so is deleting `deectf-*` images.
- everything else is refused: exec, prune, swarm, volumes, events and so on.

When docker-guard refuses a request, it logs it as `DENY ...`. See them with
`docker compose logs docker-guard`. In compose, keep the Docker connection at Local
(`tcp://docker-guard:2375`).

The guard shares these limits across all web workers and teams. Set overrides in `.env` and
run `docker compose up -d --build docker-guard` to apply them.

| Variable               | Default | What counts                                                         |
| ---------------------- | ------: | ------------------------------------------------------------------- |
| `GUARD_MAX_CONTAINERS` |     200 | Running containers with either DeeCTF label, including solve checks |
| `GUARD_MAX_BUILDS`     |       2 | Concurrent image builds                                             |
| `GUARD_MAX_PULLS`      |       2 | Concurrent image pulls                                              |

Use non-negative integers. Zero blocks that operation. At the container limit, the guard
refuses create, start and restart requests. You can still stop and remove instances.
Each build or pull holds a slot until its response stream ends. When a limit is reached, the
guard returns HTTP 429 with a JSON message and logs the reason. Check the logs before raising a limit.
These limits leave disk usage and the total number of images uncapped. Keep 2FA on for admins.

**Docker group id.** Set `DOCKER_GID` in `.env` to the number printed by `getent group docker`
(`scripts/install.sh` does this; without it the compose file uses `128`). If it is wrong, every Docker call fails with
"permission denied" in `docker compose logs docker-guard`.

### Docker network overlap with the LAN (172.17.x.x)

If the server's LAN uses 172.17.0.0/16, it overlaps Docker's default bridge network. Containers
and image builds then cannot resolve DNS (`pip install` fails during builds). The fix restarts
Docker and every container on the host. Put this in `/etc/docker/daemon.json`:

```json
{
  "bip": "10.200.0.1/24",
  "default-address-pools": [{ "base": "10.201.0.0/16", "size": 24 }]
}
```

Then run `sudo systemctl restart docker` and `docker compose up -d`.

### First start

On a brand-new `.data/mysql`, MariaDB restarts once while it initialises. CTFd can reach the
temporary server and start its migrations too early. To avoid this, start the database alone
first:

```
docker compose up -d db cache
until docker compose logs db 2>&1 | grep -q "MariaDB init process done"; do sleep 3; done
sleep 10
docker compose up -d --build
```

Check:

- `docker compose ps`: every service shows Up.
- `docker compose logs ctfd | grep -E "Containers loaded|Dynamic flags"` shows both lines.
- `https://<host>/` redirects to `/setup`.

### Firewall

From outside, allow only SSH, 80, 443 and the challenge port range (**Instances → Settings → Port
Range Start / End**, default 30000-31000). Nothing else needs to be reachable: ctfd, db and cache
publish no host ports.

### Backups

`scripts/backup.sh` writes two files to `~/deectf-backups` (`BACKUP_DIR=`), with permissions 700:

- `db-<date>.sql.gz`: `mariadb-dump --all-databases`. The password is read inside the db container.
- `uploads-<date>.tar.gz`: `/var/uploads`, which holds challenge files, author submissions, the
  library and archives.

The script keeps the newest 14 of each (`KEEP=`). It refuses to replace good backups if a dump
looks empty.

```
scripts/backup.sh                 # one backup now
scripts/backup.sh --install-cron  # daily at 03:00, log in ~/deectf-backups/backup.log
scripts/backup.sh --remove-cron   # stop the daily run
```

During the event, consider running it more often (for example hourly). Copy `~/deectf-backups`
to another machine regularly: a backup on the same disk is lost with that disk.

**Restore** (stop players first; test it once on a scratch machine before the event):

```
gunzip -c ~/deectf-backups/db-<date>.sql.gz | docker compose exec -T db sh -c 'mariadb -uroot -p"$MARIADB_ROOT_PASSWORD"'
docker compose exec -T ctfd tar xzf - -C /var/uploads < ~/deectf-backups/uploads-<date>.tar.gz
docker compose restart ctfd
```

`scripts/check_all.sh` fails if the newest backup is older than 26 hours.

#### Testing restores

Run `scripts/restore_test.sh` on the Docker host to test the newest database backup and
the uploads archive with the same timestamp in `BACKUP_DIR` (default `~/deectf-backups`).
To test a specific pair, or include the test in the pre-deploy checks, run one of these commands.

```bash
scripts/restore_test.sh --db /path/to/db-2026-12-17-0300.sql.gz --uploads /path/to/uploads-2026-12-17-0300.tar.gz
scripts/check_all.sh --restore-test
```

The test verifies the archives, imports the dump into an isolated MariaDB container, checks
the CTFd tables and migration version, and reports row counts and the number of extracted
upload files. It removes the container, network and temporary files before reporting
`RESTORE TEST PASS`.

---

## 2. Before the event

### Setup and core config

1. `/setup`: create the admin account and set the event name, **User Mode** and times.
2. **Admin → Config**:
   - **User Mode**: Teams or Users. Set this before anyone registers: switching later deletes
     records. After switching, press **Save & re-sync all teams** on Admin → Tracks.
   - **Accounts**: Team Size (this also caps "instances per team per challenge"). Set **Team
     Disbanding** to Disabled, or a captain could disband a team and recreate it in another track.
     Set Verify Emails as needed.
   - **Start and End Time**: start, end and optionally Freeze Time. **View After CTF** keeps
     challenges readable after the end.
   - **Email Notifications**: needed for password reset, approval emails, waitlist emails and
     author-submission notifications.
   - **Custom Fields**: extra questions on the signup form.
3. Turn on **Require 2FA for admins** in **Admin → DeeCTF → Login & 2FA**, then enrol at `/twofa`.

### Product tour

The admin tour starts on the first visit to **Admin → Statistics**. To replay it from
any admin page, choose **Take the tour** beside **View site** in the sidebar. Players
get a separate tour on their first visit to **Challenges** while signed in. They can
replay it from their account menu. Each tour skips unavailable features.

Use **Back** and **Next** or the left and right arrow keys. Choose **Skip** or press
**Esc** to leave. The browser remembers each tour separately.

To turn off automatic tours for everyone, add `"tour": false` to the JSON object in
**Admin → Config → Theme → Theme settings** and select **Update**. For example,
`{"palette": "olive", "tour": false}` keeps Olive as the default. **Take the tour**
stays available. Remove the entry or set it to `true` to enable automatic tours for
people who haven't seen them yet.

The **Getting started** card on **Statistics** checks for an event name and description,
both event times and at least one challenge. Follow the other links to review registration,
staff roles and certificates yourself. **Dismiss** hides the card in this browser
independently of the tour.

### Colour palette

In **Admin → Config → Theme → Theme settings**, enter `{"palette": "olive"}` and select
**Update** to make Olive the default for players and admins. If you already have settings,
add the `"palette": "olive"` entry to the existing JSON object. Remove that entry or set it
to `"teal"` to restore Teal. Each sidebar remembers its own choice in this browser, overriding
the site default without changing light or dark mode.

### Tracks

Tracks are optional. Without tracks, every team sees every challenge. Manage them at
**Admin → Tracks** (`/admin/tracks`). Do not create brackets, audiences or modules by hand.

- **Add track** creates a bracket (its scoreboard), an audience and a module with the same name,
  linked together. **Rename** and **Delete** act on all three. Delete is refused while the track
  still has challenges. A track name cannot contain a comma.
- An **incomplete** badge means the audience or module with that name is missing. Delete the track
  and add it again.
- Put a challenge in a track with `track:` in its `challenge.yml`, or on the challenge page in the
  **Module** tab. No track / `All` = visible to every team.
- **Who decides a team's track?**
  - **The team** (default, `tracks_mode=choice`): the team picks its bracket when it registers.
  - **My email list** (`list`): paste or load a CSV of `email,track` lines into **Email list**. A
    team gets track T only if **every** member's email is listed with T. The team's own pick is
    then ignored and its bracket is set to T. A team with an unlisted member, or with members on
    different tracks, gets no track and sees only challenges that are in no track.
- **Save & re-sync all teams** applies the change at once, with no restart. The **Without a track**
  table lists everyone who has no track, and why. "unknown track(s)" in red means the list names a
  track that does not exist. The email list is personal data: do not share it.

### Challenges

**Bulk Upload** (Admin → Challenges → upload icon, `/admin/challenges/bulk`):

1. Drop **one .zip** (one or many challenge folders), or **one `challenge.yml` plus its player
   files**. The player files are saved to `dist/`.
2. Every folder is validated. **Ready** rows can be imported. **Fix needed** rows list their
   problems. Folders that have a `Dockerfile` or `dist/` but no `challenge.yml` show
   **Fill details**: a form that writes the yml for you. **Create one challenge with the form**
   works without any zip (Dynamic or Standard challenges only).
3. **Files** shows every file in the folder, with the Dockerfile first. Read the Dockerfile before
   you import: the build runs on your server.
4. **Test with solve.py** (shown when `solution/solve.py` exists) runs the author's solver in
   throwaway containers, never inside CTFd. For a container challenge, the image is built and run
   on an internal network with no internet and a test flag, and the solver runs in
   `deectf-solver:latest`. That image is built the first time and needs internet access once.
   **PASS** means the solver printed the flag.
5. Choose **Hidden** (recommended) or **Visible**, then **Import selected**. Container images are
   built through docker-guard. A challenge whose name already exists is **updated**: its hints,
   tags, files and (except for container challenges) flags are replaced by the yml.

Leftover solve-check containers after a crash:
`docker rm -f $(docker ps -aq -f label=deectf.solvecheck)`.

**Samples**: the page has **Sample zip**, **Zip format (empty template)**, **Sample yml** and
**Yml format (every field explained)**. Their public URLs are under `/deectf/samples/`. Send
authors to `docs/CHALLENGE_AUTHOR_GUIDE.md`.

**Author submissions** (the **Author submissions** box on the same page):

- **Add author link** with the author's name creates a secret `/submit/<token>` URL. Authors need
  no account. **Revoke** kills the link but keeps its submissions.
- Authors fill in the form, or upload a zip or `challenge.yml`. Nothing goes live by itself. The
  navbar shows **N to review**. **Review & import** opens a submission in the same
  validate/import table. **Delete** removes it.
- If an author submits the same challenge name again from the same link, it replaces their
  earlier version.
- **Email me on new submissions** needs Config → Email to be set up.
- Submissions are stored in `.data/CTFd/uploads/submissions/` (included in backups).

**Form options**: the categories, difficulties and points range used by both forms. Uploaded
`challenge.yml` files are not limited by these.

**Limits** card. Each limit is a whole number; leave it empty for the default:

| Limit                               | Default |
| ----------------------------------- | ------- |
| Admin zip, extracted                | 2 GB    |
| Pending submissions per author link | 25      |
| All author submissions on disk      | 5 GB    |
| One author upload (request size)    | 500 MB  |
| One author zip, extracted           | 500 MB  |
| docker build memory (and swap)      | 2048 MB |
| docker build CPU shares             | 512     |
| docker build time                   | 15 min  |
| solve.py run time                   | 180 s   |
| Solve checks at once (others wait)  | 2       |

A yellow warning appears if a limit is larger than nginx `client_max_body_size` (4G in
`conf/nginx/http.conf`) or Flask `MAX_CONTENT_LENGTH`. Uploads above that size are cut off before
they reach DeeCTF.

**Canary flags**: authors can list fake flags hidden in their challenge. When you import through
the Bulk Upload page, they are merged into the `honeypot_flags` config. Anti-cheat and
`scripts/cheat_report.py` then report anyone who submits one.

**CLI deploy** (same validation as the page):

```
export CTFD_URL=https://127.0.0.1 CTFD_VERIFY=conf/nginx/certs/cert.pem CTFD_TOKEN=<admin access token>
python3 scripts/deploy_challenges.py <folder> --dry-run --check   # validate + build + solve check, upload nothing
python3 scripts/deploy_challenges.py <folder> --check             # same, then create/update
```

If any yml is broken, the CLI changes nothing. Its `--check` runs `solve.py` **on the machine
where you run the CLI** (no sandbox), so only use it on code you trust.

**Library** (**Admin → DeeCTF → Library**, `/admin/deectf/library`): **Import selected into this
event** brings in challenges saved from earlier events. It uses the Bulk Upload pipeline. A name
that already exists is skipped unless you tick **overwrite conflicts**. You can also
**Upload pack** (a zip of challenge folders).

**Per-team flags for file-only challenges**: on a normal challenge, add a flag of type
`dynamic_formula` whose value is JSON, for example
`{"scheme":"hmac-sha256","secret":"<long random>","source":"{team_id}-{challenge_id}","format":"FLAG{%s}","length":32}`.

- `scheme` is one of `sha256`, `hmac-sha256`, `base64` or `simple`.
- `source` and `secret` may use `{user_name} {user_email} {user_id} {team_name} {team_id} {challenge_id}`.
- `simple` means the resolved `source` is the flag itself, compared case-insensitively.

### Container challenges

**Admin → Instances** opens the classic page. Its tabs are **Console (new UI)**,
**Instances (classic)**, **Settings**, **Cheat Logs** and **Import**. Settings
(`/admin/containers/settings`):

| Setting                                   | Default         | Suggestion for ~350 teams                               |
| ----------------------------------------- | --------------- | ------------------------------------------------------- |
| Docker Connection Type                    | Local           | Local (= docker-guard)                                  |
| Connection Hostname (for users)           | localhost       | the **challenge** hostname or IP, not the CTFd hostname |
| Bind Challenge Ports To (optional)        | empty (0.0.0.0) | the challenge IP if you use two IPs                     |
| Default Container Timeout (minutes)       | 60              | 45                                                      |
| Default Max Renewals                      | 3               | 3                                                       |
| Renewal Extension (minutes)               | 5               | 15-30                                                   |
| Max Concurrent Containers (per User/Team) | 3               | 2                                                       |
| Instances per team per challenge          | 1               | 1 (teams mode only)                                     |
| Max Memory per Container                  | 512m            | 256m for light web apps                                 |
| Max CPUs per Container                    | 0.5             | 0.5                                                     |
| Port Range Start / End                    | 30000 / 31000   | widen it so it holds the worst case (see below)         |
| Auto-ban Threshold                        | 0 (never)       | 0: review cheat logs by hand                            |
| Log every flag submission attempt         | on              |                                                         |
| Audit Retention (days)                    | 7               |                                                         |
| Discord Webhook URL                       | empty           | optional: cheat and error alerts                        |

The status box at the bottom must say **Reachable**. The new console shows **Docker connected**.

**Instances per team per challenge.** 1 means one shared instance per team that any member
controls. Above 1, each member runs their own instance with the same team flag, up to N per team
per challenge (at most Team Size, or 10 if Team Size is unset). The
**Max Concurrent Containers** cap then applies to each member instead of each team. A container
challenge can override this value with its own **Instances per team (optional override)** field.

**Per-challenge fields** (challenge type `container`):

- **Image**: it must exist on the server.
- **Connect type**: HTTP, HTTPS or TCP.
- **Internal Port(s)**: the ports the app listens on _inside_ the container.
- **Docker Command (Optional)**: `{FLAG}` in it is replaced by the instance's flag.
- **Flag Pattern**: it must contain `<ran_N>` to give a unique flag per team. N is clamped to
  8-128. A pattern without `<ran_N>` gives everyone the same flag and turns off reuse detection.
  The flag reaches the container as the env var `FLAG`.
- In the flag popup after **Create**, leave the Flag box empty. Anything typed there becomes a
  shared static flag.

**RAM and port math.** Max Memory is a cap, not a reservation. The worst case is:

```
instances  ≤ teams × Max Concurrent Containers            (× members, if instances per team > 1)
RAM (cap)  ≤ instances × Max Memory                       e.g. 350 × 2 × 256 MB ≈ 175 GB
ports      = instances × number of internal ports         must fit in Port Range End - Start + 1
```

Real use is usually far lower. Measure it once: start a few hundred copies of your heaviest image
and watch `docker stats` and `free -g`. Then pick Max Memory and Max Concurrent so that the
realistic peak fits in RAM. All isolated instances share one Docker bridge network
(`ctfd-isolated`); a single bridge network holds roughly a thousand containers.

### Registration

**Admin → DeeCTF → Registration** (`/admin/registration`):

- **Mode**:
  - **Open** (default).
  - **Approval**: new accounts wait in **Pending approval** until you **Approve selected** or
    **Reject (delete) selected**.
  - **Invite codes only**: signup needs a code.
- **Max users / Max teams** (0 = no cap): signups over the cap go to the **Waitlist**. A user over
  the team cap is waitlisted when they try to create a team. **Auto-promote from waitlist** (on by
  default) moves the oldest waiting account in when room frees up: an account is deleted, banned
  or hidden, or the cap is raised. Promoted users are emailed if mail is set up.
- **Invite codes**: **Create code** (empty = random), with max uses and an optional expiry date
  (end of that day, UTC). Share `/register?invite=CODE` to fill in the code for the player.
- Waiting users only see `/registration/waiting`.
- Registration must also be public (Config → Visibility).
- The core **Maximum Number of Users/Teams** in Config → Accounts is a separate hard limit that
  refuses signups outright. Use one or the other.

### Login & 2FA and social login

**Admin → DeeCTF → Login & 2FA** (`/admin/twofa`):

- **Allow players to use 2FA** (on by default). Players enrol at `/twofa`: the **Two-factor** link
  in the navbar, a QR code and 10 recovery codes.
- **Require 2FA for admins** (off by default): an admin without 2FA is sent to enrolment after
  login.
- **Users with 2FA** → **Reset 2FA (lost phone)**: the user can then log in with the password
  alone and enrol again.
- **Social login**: for Google, GitHub and CTFtime, register an OAuth app with the provider. Give
  it the callback URL shown on the page, `https://<host>/oauth2/<google|github|ctftime>/callback`,
  then paste the Client ID and secret and Save. A provider appears on the login page only when both
  are set. Clear the client ID to turn a provider off.
- Social signup follows the registration rules. In invite mode, players must register with the
  form first and then link the provider on `/twofa`. An existing account is matched only by a
  verified email (Google, GitHub).

### Roles

**Admin → DeeCTF → Roles** (`/admin/roles`). Staff are normal user accounts with a role. Users of
type admin stay full owners and cannot get a role.

| Role    | Can do                                                                                                                            |
| ------- | --------------------------------------------------------------------------------------------------------------------------------- |
| author  | Create challenges and edit only their own: flags, hints, tags, topics, files, solutions, and the submissions for their challenges |
| support | View users and teams; reset passwords of plain users; view submissions; send notifications; view the scoreboard                   |
| judge   | Read-only scoreboard and submissions; Anti-cheat (may set case status and notes, not settings); read Writeups                     |

- **Give role**: enter a user name or email and choose a role.
- **Assign author** gives a challenge to an author. Challenges an author creates are theirs
  automatically.
- The **Audit log** shows the last 200 staff writes.

### First blood

**Admin → DeeCTF → First blood** (`/admin/blood`). Off by default.

- **Enable first blood**.
- **Bonus based on**: Initial value (default) or Current value at solve time.
- **Bonus as % of that value**: 1st / 2nd / 3rd, defaults 30 / 20 / 10. The bonus is given as an
  Award named "First blood: ...".
- **Announcements**: a Discord webhook URL (must start with `https://`) and/or a Telegram bot
  token and chat id. Optional: **Also announce 2nd and 3rd blood** and **Also post a DeeCTF
  notification to players**.
- Use **Send test message** to check the webhook.
- Awards are rebuilt automatically when you save, when you delete a submission, user, team or
  award, and when you hide or ban an account. **Recalculate** is for direct database edits.
  Rebuilds never announce. Turning the feature off removes all blood awards.

### Writeups

**Admin → DeeCTF → Writeups** (`/admin/deectf/writeups`). Off by default.

- **Enable writeups**.
- **Required for prizes: top N** (0 = no): highlights top-N teams that have not submitted a
  writeup.
- **Deadline** (UTC).
- **One writeup**: per challenge or per team.
- **Formats**: text and file / markdown text / file (pdf, md, zip).
- **Max file MB**: default 10.
- **Public after the event**: lists accepted writeups at `/writeups/public` once the CTF has ended.

Players submit at `/writeups`.

### Anti-cheat settings and the NAT ignore list

Configure these at the bottom of **Admin → DeeCTF → Anti-cheat**:

| Field                                                     | Default                                                                                                                             |
| --------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| Too-fast solve (seconds)                                  | 60. This is for a challenge worth the median points and is scaled by the challenge's value. Challenges below the median are ignored |
| Shared IP: min accounts                                   | 2                                                                                                                                   |
| Ignore IPs                                                | empty: IPs or CIDR ranges                                                                                                           |
| Hint farming: unlocks / ... within minutes                | 5 / 10                                                                                                                              |
| Same wrong flag: min length / min accounts / max accounts | 6 / 2 / 5                                                                                                                           |

**Put the college NAT or proxy IPs in Ignore IPs.** Otherwise every team behind the NAT shows up
as "Shared IP". Real client IPs only work if players reach CTFd through nginx (`REVERSE_PROXY=true`
is set). If Cloudflare is in front, configure nginx `set_real_ip_from` and
`real_ip_header CF-Connecting-IP`.

### Final checks before opening

- `scripts/check_all.sh --pytest` prints PASS.
- Run a test team end to end: register, Fetch Instance, submit, Extend, Terminate.
- Take a backup.
- Set challenges to Visible.

---

## 3. During the event

### Live ops

**Admin → DeeCTF → Live ops** (`/admin/ops`). The page refreshes every 10 s and shows:

- **Players and activity**: players online in the last 5 minutes, and solves and fails per minute.
- **Infrastructure**: DB and Redis ping times.
- **Host** (as seen from the ctfd container).
- **Docker**.
- **Instances**: running and starting, per challenge.
- **Errors**: requests, 4xx and 5xx per minute.
- **Slowest endpoints** (p95, last 10 min).
- **Recent 5xx**.

Warnings at the top:

| Warning                                             | Meaning / what to do                                                                                                         |
| --------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| Disk ... only N% free (red, < 10 %)                 | Uploads or root disk nearly full. Delete old archives or backups, prune unused images                                        |
| RAM N% used (red, > 90 %)                           | Instances are eating memory. Lower Max Memory or Max Concurrent, stop idle instances                                         |
| N server errors (5xx) in the last 5 min             | Red at ≥ 10 and ≥ 5 % of requests, yellow at ≥ 3. Check **Recent 5xx** and `docker compose logs ctfd`                        |
| N instance start(s) failed in the last 10 min       | Red at ≥ 3. See "Handling instance problems"                                                                                 |
| N instance starts refused as busy in the last 5 min | Hits on the **Max concurrent instance starts** cap. Players are told to retry in 5 s. Raise the cap if the host has headroom |

**Max concurrent instance starts (0 = no cap)**, default 8: how many instances may start at the
same time across all workers. A second start for the same team and challenge while one is already
starting is refused with "This instance is already starting".

### Anti-cheat workflow

**Admin → DeeCTF → Anti-cheat** (`/admin/anticheat`). These are signals, not proof. Nothing is
banned automatically.

1. Open the page or click **Scan now**. Results are cached for 60 s.
2. Filter by status, type and severity. The detectors are: Shared instance flag, Honeypot flag,
   Shared IP, Too-fast solve, Same wrong flag, Hint farming, Solve without instance.
3. Use **timeline** (`/admin/anticheat/account/<id>`) and **Compare two accounts** to check the
   evidence.
4. **Confirm** or **Dismiss** each case and add a note. Status and note survive re-scans.
5. Act through the normal Users/Teams pages (ban or hide). **Export CSV** keeps a record.

Instance flag reuse also appears in **Instances → Cheat Logs**. The command-line equivalent is
`docker compose exec ctfd python scripts/cheat_report.py --ignore-ip <NAT IP> [--honeypot-file honeypots.txt]`.

### Handling instance problems

- **Console (new UI)** → Instances: **Logs**, stop or **Delete** one instance; **Emergency stop**
  (stops ALL); **Delete N selected**.
- **Maintenance**: **Clean expired**, **Prune old records**, **Delete solved records**.
- Players see errors when:
  - they hit the per-team cap ("maximum number of concurrent containers");
  - all slots of a challenge are full;
  - the challenge is already solved (no new instance);
  - renewals are exhausted ("Maximum renewals (N) reached").
- Start failures, most likely first:
  1. A wrong docker group id, which gives permission denied in `docker compose logs docker-guard`.
  2. A docker-guard `DENY` line, for example a host port below 1024 or a missing label.
  3. A missing image: build it, or re-import the challenge.
  4. An exhausted port range: widen Port Range.
  5. Out of memory.
- List or kill instances from the shell: `docker ps --filter label=ctfd.managed=true`.

### Peak load tips

- The first minutes are the spike. `WORKERS=8` (gunicorn with gevent) is set in compose.
- **DB pool math**: each worker holds up to pool 10 + `SQLALCHEMY_MAX_OVERFLOW` 5 = 15
  connections. 8 × 15 = 120, below MariaDB's default `max_connections` 151. If you raise WORKERS,
  add `--max_connections=<n>` to the db `command`.
- Keep **Max concurrent instance starts** at about the number of CPU cores. Raise it only if the
  Live ops warnings show "refused as busy" while CPU is idle.
- The instance request, Extend and Terminate endpoints are rate-limited to **10 requests per
  minute per IP**. Behind a single campus NAT, that limit is shared by every player behind it.
  `RATELIMIT_DISABLE=true` in the ctfd environment turns off **all** rate limits (login
  included). Use it only for load tests, and remove it afterwards.
- Pre-build or pre-pull every challenge image before the event: the first start of a missing
  image pulls it.

---

## 4. After the event

1. **Freeze and end**: set Freeze Time and End Time in **Config → Start and End Time**, or use
   **Config → Pause**. After End, no flags are accepted. **View After CTF** keeps challenges
   readable.
2. **Backup**: `scripts/backup.sh`, then copy the backup to another machine. Also consider
   **Config → Import & Export** → Export.
3. **Writeups**: review on **Admin → DeeCTF → Writeups**. Set each one to
   pending / reviewed / accepted / rejected, with a note to the team. Check the "Top N without a
   writeup" list before awarding prizes.
4. **Certificates**: **Admin → DeeCTF → Certificates** (`/admin/certificates`). Set the Title,
   Signature name and title, **Minimum score to qualify**, **Wording** (rank or participation) and
   the **"Winner" line for the top 3**, then switch on **Certificates available**. Players open
   `/certificate` (the **Certificate** link in the navbar) and print it A4 landscape with
   background graphics on. **Print all** prints every certificate. Each certificate has a verify
   link at `/certificate/verify/<code>`. With tracks, the rank is within the track.
5. **Archive**: **Admin → DeeCTF → Archive** (`/admin/deectf/archive`) → **Build static archive**.
   This produces a zip of an offline HTML site with the scoreboard (freeze-aware), challenges,
   solves timeline and files, plus accepted writeups (text only) if ticked. It contains no flags,
   emails, IPs, or hidden or banned accounts. Archives are stored in `uploads/archives/`.
6. **Library**: **Admin → DeeCTF → Library** → **Save selected** / **Save all**, then
   **Download whole library (.zip)**. Library zips **contain the flags**: keep them private.
7. Stop leftover instances (**Emergency stop**) and take a final backup.

### Clean up old challenge images

Run `scripts/prune_images.sh` on the Docker host to preview cleanup. The default is
`--dry-run --keep 1`. For example, to keep the newest two tags per repository and remove
only images older than 30 days, review the first command's output before running the second.

```sh
scripts/prune_images.sh --keep 2 --older-than 30
scripts/prune_images.sh --keep 2 --older-than 30 --yes
```

The script ranks tags in each `deectf-*` repository by image creation time. It skips images
used by running or stopped containers, even through another tag. Check the preview for tags
you still need for future challenges and avoid rebuilding or retagging during cleanup.
Only `--yes` removes tags and finishes with a dangling-image prune scoped to the
`deectf.build=1` label from Bulk Upload. The optional age cutoff applies to both steps.

---

## 5. Troubleshooting

| Symptom                                                                     | Where to look / fix                                                                          |
| --------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------- |
| Instances never start, "permission denied"                                  | `docker compose logs docker-guard`: fix `DOCKER_GID` in `.env`, then `docker compose up -d`  |
| `docker-guard: ...` error in a player message or log                        | `docker compose logs docker-guard` shows the `DENY` reason                                   |
| Status says **Unreachable**                                                 | docker-guard down, or `DOCKER_GUARD_TOKEN` differs between services. Run `docker compose ps` |
| Builds fail on `pip install` / DNS                                          | LAN overlaps 172.17.0.0/16: see "Docker network overlap"                                     |
| Build overwrote refused: "tag ... belongs to an image DeeCTF did not build" | Pick another `image:` name (use `deectf-<folder>:latest`)                                    |
| 502 from nginx after first boot, "Duplicate column name" in ctfd logs       | MariaDB first-boot race: see "First start"                                                   |
| Everyone logged out after a restart                                         | `SECRET_KEY` changed or missing in `.env`                                                    |
| Players can't log in over HTTP                                              | `SESSION_COOKIE_SECURE=true`: use HTTPS                                                      |
| A team sees the wrong challenges                                            | Admin → Tracks → "Without a track" shows why; `docker compose logs ctfd \| grep tracks`      |
| Upload refused before reaching DeeCTF                                       | nginx `client_max_body_size` (4G) or a Bulk Upload limit                                     |
| Author link returns 404                                                     | Link revoked, or token mistyped                                                              |
| Approval / waitlist emails not sent                                         | Config → Email Notifications not set up                                                      |
| Solve check stuck "waiting for a free slot"                                 | Raise "Solve checks at once" in Limits, or wait                                              |
| Leftover solve-check containers                                             | `docker rm -f $(docker ps -aq -f label=deectf.solvecheck)`                                   |

Logs:

- `docker compose logs -f ctfd`: app, tracebacks and access log.
- `docker compose logs docker-guard`: Docker API denials.
- `docker compose logs db` and `docker compose logs nginx`.
- `.data/CTFd/logs/`: CTFd's logins, registrations and submissions logs.
- **Instances → Console → Audit log**: instance events.

---

## 6. Checks

- `scripts/check_all.sh [--pytest]` checks:
  1. that the compose services are running;
  2. that `https://127.0.0.1/` returns 200 and `http://` returns 301;
  3. every `CTFd/*/selfcheck*.py`, which must print `ALL OK`;
  4. optionally the full pytest suite, run in a throwaway container;
  5. that there is no Traceback in the last 10 minutes of logs;
  6. that `/` and `.data` have more than 10 % free disk;
  7. that the newest backup is less than 26 h old.

  It prints PASS or FAIL.

- Run a single self-check:
  `docker compose exec -T -w /opt/CTFd -e PYTHONPATH=/opt/CTFd ctfd python CTFd/<feature>/selfcheck.py`.
  The features are anticheat, archive, blood, bulk_upload, certificates, library, ops, roles,
  tracks, twofa and writeups, plus `containers/selfcheck_permember.py`. `registration` runs the
  twofa check. The `bulk_upload` and `ops` checks use the real DB and Redis with temporary rows.
- Cheat report self-check:
  `docker compose exec -T -e PYTHONPATH=/opt/CTFd ctfd python scripts/cheat_report_selfcheck.py`.
- docker-guard policy self-test: runs at image build time (`python /guard.py --selftest`).
- Start-of-event benchmark:
  `docker compose exec -T -w /opt/CTFd -e PYTHONPATH=/opt/CTFd ctfd python CTFd/ops/bench.py [teams] [samples]`.
- **Load test** (`scripts/load_test.py`): creates fake teams × 3 players, logs them all in, and has
  everyone Fetch Instance on one container challenge.
  1. Add `RATELIMIT_DISABLE=true` to the ctfd environment and run `docker compose up -d ctfd`.
  2. `export CTFD_URL=https://127.0.0.1 CTFD_VERIFY=conf/nginx/certs/cert.pem CTFD_TOKEN=<admin token>`
  3. `python3 scripts/load_test.py setup --teams 20 [--track <name>]`, then
     `run --challenge <id>`, then `cleanup --challenge <id>`. Repeat with more teams.
  4. Remove `RATELIMIT_DISABLE` again.

  Cleanup deletes only the accounts recorded in `loadtest_state.json`.

---

## 7. Settings reference

Global DeeCTF config keys are stored in CTFd's `config` table. Container settings are stored in
the `container_config` table.

| Key                                                   | Default                                           | Set in                                                     |
| ----------------------------------------------------- | ------------------------------------------------- | ---------------------------------------------------------- |
| `tracks_mode`                                         | `choice`                                          | Admin → Tracks → Who decides a team's track?               |
| `tracks_list`                                         | empty                                             | Admin → Tracks → Email list                                |
| `bulk_categories`                                     | Web, Crypto, Pwn, Reverse, Forensics, OSINT, Misc | Bulk Upload → Form options                                 |
| `bulk_difficulties`                                   | Easy, Medium, Hard                                | Bulk Upload → Form options                                 |
| `bulk_points_min` / `bulk_points_max`                 | 10 / 1000                                         | Bulk Upload → Form options                                 |
| `bulk_limit_max_unzipped`                             | 2 GB                                              | Bulk Upload → Limits                                       |
| `bulk_limit_max_pending_per_link`                     | 25                                                | Bulk Upload → Limits                                       |
| `bulk_limit_max_subs_bytes`                           | 5 GB                                              | Bulk Upload → Limits                                       |
| `bulk_limit_max_author_request`                       | 500 MB                                            | Bulk Upload → Limits                                       |
| `bulk_limit_max_author_unzipped`                      | 500 MB                                            | Bulk Upload → Limits                                       |
| `bulk_limit_build_memory`                             | 2 GB                                              | Bulk Upload → Limits                                       |
| `bulk_limit_build_cpushares`                          | 512                                               | Bulk Upload → Limits                                       |
| `bulk_limit_build_timeout`                            | 15 min                                            | Bulk Upload → Limits                                       |
| `bulk_limit_solve_timeout`                            | 180 s                                             | Bulk Upload → Limits                                       |
| `bulk_limit_solve_concurrency`                        | 2                                                 | Bulk Upload → Limits                                       |
| `author_links`                                        | `{}`                                              | Bulk Upload → Add author link / Revoke                     |
| `author_notify_email`                                 | empty                                             | Bulk Upload → Email me on new submissions                  |
| `honeypot_flags`                                      | empty                                             | Filled from `canaries:` on Bulk Upload import (no edit UI) |
| `anticheat_fast_seconds`                              | 60                                                | Anti-cheat → Settings                                      |
| `anticheat_ip_min`                                    | 2                                                 | Anti-cheat → Settings                                      |
| `anticheat_ignore_ips`                                | empty                                             | Anti-cheat → Settings                                      |
| `anticheat_hint_min` / `anticheat_hint_minutes`       | 5 / 10                                            | Anti-cheat → Settings                                      |
| `anticheat_wrong_min_len` / `_min_accs` / `_max_accs` | 6 / 2 / 5                                         | Anti-cheat → Settings                                      |
| `twofa_require_admins`                                | off                                               | Login & 2FA                                                |
| `twofa_allow_players`                                 | on                                                | Login & 2FA                                                |
| `social_<google\|github\|ctftime>_id` / `_secret`     | empty (provider off)                              | Login & 2FA → Social login                                 |
| `reg_mode`                                            | `open`                                            | Registration → Mode                                        |
| `reg_max_users` / `reg_max_teams`                     | 0 (no cap)                                        | Registration                                               |
| `reg_autopromote`                                     | on                                                | Registration                                               |
| `blood_enabled`                                       | off                                               | First blood                                                |
| `blood_pct1` / `2` / `3`                              | 30 / 20 / 10                                      | First blood                                                |
| `blood_base`                                          | `initial`                                         | First blood → Bonus based on                               |
| `blood_announce_all` / `blood_notify`                 | off / off                                         | First blood                                                |
| `blood_discord`, `blood_tg_token`, `blood_tg_chat`    | empty                                             | First blood → Announcements                                |
| `cert_enabled`                                        | off                                               | Certificates                                               |
| `cert_title`                                          | Certificate of Achievement                        | Certificates                                               |
| `cert_sig_name` / `cert_sig_title`                    | empty                                             | Certificates                                               |
| `cert_min_score`                                      | 0                                                 | Certificates                                               |
| `cert_wording`                                        | `rank`                                            | Certificates                                               |
| `cert_winner`                                         | on                                                | Certificates                                               |
| `ops_max_concurrent_starts`                           | 8 (0 = no cap)                                    | Live ops                                                   |
| `writeups_enabled` / `writeups_public`                | off / off                                         | Writeups                                                   |
| `writeups_top_n`                                      | 0                                                 | Writeups                                                   |
| `writeups_deadline`                                   | 0 (none)                                          | Writeups                                                   |
| `writeups_scope`                                      | `challenge`                                       | Writeups → One writeup                                     |
| `writeups_formats`                                    | `both`                                            | Writeups → Formats                                         |
| `writeups_max_mb`                                     | 10 (1-500)                                        | Writeups                                                   |

Container settings (`container_config`, set at **Instances → Settings** or in the Console's Settings tab):

| Key                                                                                                        | Default                                        | UI label                                               |
| ---------------------------------------------------------------------------------------------------------- | ---------------------------------------------- | ------------------------------------------------------ |
| `docker_type`                                                                                              | `local`                                        | Docker Connection Type                                 |
| `docker_socket`                                                                                            | `tcp://docker-guard:2375` (from `DOCKER_HOST`) | set automatically                                      |
| `connection_host`                                                                                          | `localhost`                                    | Connection Hostname (for users)                        |
| `port_bind_ip`                                                                                             | empty                                          | Bind Challenge Ports To (optional)                     |
| `port_range_start` / `port_range_end`                                                                      | 30000 / 31000                                  | Port Range Start / End                                 |
| `default_timeout`                                                                                          | 60 min                                         | Default Container Timeout (minutes)                    |
| `max_renewals`                                                                                             | 3                                              | Default Max Renewals                                   |
| `renew_extension_minutes`                                                                                  | 5                                              | Renewal Extension (minutes)                            |
| `max_memory` / `max_cpu`                                                                                   | 512m / 0.5                                     | Max Memory / Max CPUs per Container                    |
| `container_max_concurrent_count`                                                                           | 3                                              | Max Concurrent Containers (per User/Team)              |
| `instances_per_team`                                                                                       | 1                                              | Instances per team per challenge (teams mode)          |
| `instances_per_team:<challenge id>`                                                                        | unset                                          | per-challenge "Instances per team (optional override)" |
| `subdomain_enabled`, `subdomain_base_domain`, `subdomain_network`, `subdomain_entrypoint`, `subdomain_tls` | false, empty, `ctfd-challenges`, `web`, false  | Subdomain Routing (Traefik)                            |
| `isolated_network`                                                                                         | `ctfd-isolated`                                | Console → Settings                                     |
| `container_discord_webhook_url`                                                                            | empty                                          | Discord Webhook URL                                    |
| `anticheat_autoban_threshold`                                                                              | 0                                              | Auto-ban Threshold                                     |
| `anticheat_log_all_attempts`                                                                               | true                                           | Log every flag submission attempt                      |
| `audit_retention_days`                                                                                     | 7                                              | Audit Retention (days)                                 |
| `background_jobs_enabled`                                                                                  | true                                           | no UI (30 s expiry sweep)                              |
| `ssh_hostname`, `ssh_port`, `ssh_user`, `ssh_key_content`, `ssh_known_hosts`                               | empty, 22, root, empty, empty                  | SSH Configuration (Docker type SSH)                    |

Environment (`docker-compose.yml`): `WORKERS=8`, `SQLALCHEMY_MAX_OVERFLOW=5`, `REVERSE_PROXY=true`,
`SESSION_COOKIE_SECURE=true`, `DOCKER_HOST=tcp://docker-guard:2375`, `DOCKER_GUARD_TOKEN`,
`REDIS_URL=redis://cache:6379`. `RATELIMIT_DISABLE` is unset (set it only for load tests).
