# The Harbourmaster's Manifest

DeeCTF · Web · Easy · Track: All · author: Your Name

> **This README is for ORGANIZERS, not players.** Players only see what's in
> `challenge.yml` (description, hints) and the files in `dist/`.

## What it is

A one-step IDOR: change `/manifest/<your id>` to `/manifest/1`.
Per-team container (each team gets its own copy and its own flag).

## Files

| Path                          | Shipped to players?           | Purpose                                                         |
| ----------------------------- | ----------------------------- | --------------------------------------------------------------- |
| `challenge.yml`               | description/hints only        | CTFd metadata (name, points, image, flag pattern, hints, files) |
| `Dockerfile`                  | no                            | builds the image CTFd starts per team                           |
| `docker-compose.yml`          | no                            | local testing only                                              |
| `requirements.txt`            | no                            | pinned Python packages                                          |
| `src/`                        | no (runs on the server)       | the challenge app: `app.py`, `templates/`, `static/`            |
| `dist/`                       | **yes**, downloaded from CTFd | `harbour_notice.txt`                                            |
| `solution/`                   | **never**                     | `solve.py` (auto-solver / health check), `writeup.md`           |
| `.env.example`                | no                            | copy to `.env` for local testing                                |
| `.dockerignore`, `.gitignore` | no                            | keep secrets and solutions out of images and git                |

## Deploy on the CTF server

```bash
docker build -t deectf-web-harbour-manifest .
```

Then create the challenge: `ctf challenge install` (ctfcli), or by hand in
CTFd with type **container** and the values from `challenge.yml`:

- Image `deectf-web-harbour-manifest:latest`, Internal Port `5000`, Connect type `Web (HTTP)`
- Flag Pattern `DeeCTF{1d0r_m4n1f3st_<ran_12>}` (the preview must say **Random mode**)
- Popup after Create: leave the Flag box **empty**, attach `dist/harbour_notice.txt`, State Visible
- Module tab → the track's module (none = all teams)

## Test locally

```bash
cp .env.example .env
docker compose up -d --build
python3 solution/solve.py http://127.0.0.1:8080     # prints the flag, exit code 0
docker compose down
```

## Resources (per team instance)

About 40 MB RAM idle, under 256 MB under load. Starts in about 2 seconds. Needs no internet.

## Canary flags

None. AUTHOR: if your challenge has fake or decoy flags, list them here, so
organizers can add them to the cheat report's honeypot list.
