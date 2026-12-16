# DeeCTF

DeeCTF is a self-hosted Capture The Flag platform for events with hundreds of teams. It gives
every team its own Docker instance and flag for each container challenge, can split teams into
tracks, and lets challenge authors submit their work through a private link. Everything runs on one
server with Docker Compose.

DeeCTF started as a fork of CTFd 3.8.9. It is now maintained on its own.

## Features

- **Container challenges**: each team gets its own instance (Fetch Instance / Extend / Terminate)
  with its own flag (`<ran_N>` patterns). DeeCTF detects when a team submits another team's flag.
- **docker-guard**: a Docker API proxy that denies everything it does not allow. Only this service
  mounts the Docker socket.
- **Tracks**: groups of teams (e.g. Beginner / Advanced), each with its own challenges and scoreboard.
- **Bulk Upload**: import challenges from a zip or a `challenge.yml`. You get a per-author
  submission link, an automatic `solve.py` check in throwaway containers, and a challenge library
  you can reuse across events.
- **Per-team flags for static challenges** (`dynamic_formula` flag type).
- **Anti-cheat dashboard**: 7 detectors, plus case tracking and CSV export. It never bans anyone
  automatically.
- **Login & 2FA**: TOTP with recovery codes, plus Google / GitHub / CTFtime login.
- **Registration**: open, approval or invite-code mode, user/team caps and a waitlist.
- **First blood**: bonus awards, with announcements on Discord or Telegram.
- **Staff roles**: author, support and judge, with an audit log.
- **Live ops dashboard**, writeup collection, printable certificates, and a static archive of
  the event.
- HTTPS by default, secrets kept in `.env`, daily backups.

## Quick start

### Prerequisites

- Linux with Docker Engine and Docker Compose v2 (install from Docker's apt repository, not snap).
- For a large event: 8+ CPU cores (16 is better) and plenty of RAM for challenge instances.
  See the RAM math in the admin guide.
- Ports 80 and 443 for the site, plus the challenge port range (default 30000-31000).

### Fastest way

```
git clone https://github.com/d4ruvil/DeeCTF.git && cd DeeCTF
scripts/install.sh --host <server IP or hostname>
```

The script checks Docker, creates `.env` with random secrets and the host's docker group id,
generates a self-signed certificate, builds the images, starts the database first and then the
rest, and prints the `/setup` URL. Set `HTTP_PORT` / `HTTPS_PORT` to use other ports. Running it
again keeps existing secrets and certificates. The manual steps below do the same by hand.

### 1. Secrets

Create `.env` in the repository root and set its permissions to `chmod 600`. `docker-compose.yml`
refuses to start if any of these values is missing:

```
SECRET_KEY=<python3 -c "import secrets;print(secrets.token_hex(32))">
MARIADB_ROOT_PASSWORD=<python3 -c "import secrets;print(secrets.token_urlsafe(24))">
MARIADB_PASSWORD=<another random value>
DOCKER_GUARD_TOKEN=<another random value>
```

MariaDB reads its passwords only the first time it starts. To change them later, see the
admin guide.

### 2. TLS certificate

```
scripts/gen_cert.sh <server hostname or IP>
```

This writes a self-signed certificate to `conf/nginx/certs/`. For a real domain, put a
Let's Encrypt certificate at the same paths (`cert.pem`, `key.pem`).

For local HTTPS without browser warnings, use `scripts/trust_cert.sh` and follow the
[client trust instructions](docs/ADMIN_GUIDE.md#https-without-warnings). To deploy committed
updates safely, see [`scripts/deploy.sh`](docs/ADMIN_GUIDE.md#deploying-updates).

### 3. Docker group id for docker-guard

docker-guard runs as an unprivileged user and needs the host's `docker` group to reach the socket.
Run `getent group docker` and put the number it prints into `.env` as `DOCKER_GID=<number>`
(`docker-compose.yml` falls back to `128`). If this number is wrong, instances
fail to start and you see "permission denied" in `docker compose logs docker-guard`.

### 4. Start

```
docker compose up -d --build
```

On a brand-new database, starting `db` and `cache` first and waiting for MariaDB to finish its
first initialisation avoids a migration race. See "Install and secure" in the admin guide.

### 5. First-run setup

Open `https://<your host>/`. You are redirected to `/setup`, where you create the admin account
and set the event name, user mode (Teams or Users) and times. Choose the user mode before anyone
registers. Then go through the "Before the event" checklist in the admin guide.

## Main scripts

| Script                                                                          | What it does                                                                                      |
| ------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| `scripts/gen_cert.sh [host]`                                                    | Self-signed TLS certificate for nginx                                                             |
| `scripts/backup.sh [--install-cron \| --remove-cron]`                           | Saves a DB dump and the uploads to `~/deectf-backups`. `--install-cron` adds a daily run at 03:00 |
| `scripts/check_all.sh [--pytest]`                                               | Pre-deploy check: services, HTTPS, every self-check, logs, disk, backup age                       |
| `scripts/deploy_challenges.py <folder> [--dry-run] [--check] [--state visible]` | Deploys `challenge.yml` folders through the API                                                   |
| `scripts/form_to_yml.py responses.csv --out <folder>`                           | Google Form answers (`scripts/challenge_form.gs`) to `challenge.yml`                              |
| `scripts/cheat_report.py`                                                       | Read-only cheat report from the command line                                                      |
| `scripts/load_test.py setup\|run\|cleanup`                                      | Load test: fake teams all fetching an instance                                                    |

## Documentation

- [docs/ADMIN_GUIDE.md](docs/ADMIN_GUIDE.md): the organiser's manual (install, before, during and
  after the event, troubleshooting, settings reference).
- [docs/CHALLENGE_AUTHOR_GUIDE.md](docs/CHALLENGE_AUTHOR_GUIDE.md): the `challenge.yml` format and
  how to submit a challenge.
- `CTFd/bulk_upload/samples/`: sample challenges and `challenge-format.yml`. The same files can be
  downloaded from the Bulk Upload page and from the author page.

## Credits and licence

DeeCTF is based on [CTFd](https://github.com/CTFd/CTFd) (Apache-2.0, see `LICENSE`).
`CTFd/containers/` started from CTFd-Docker-Plugin (MIT, see `CTFd/containers/LICENSE`).
`CTFd/dynamic_flag/` has its own `LICENSE`.
