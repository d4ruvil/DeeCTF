# DeeCTF roadmap: gaps to close, one by one

Created 2026-12-14. Tick `[x]` when done and add the date + a one-line note.
Order: Section A first (it protects everything else), then B (P1), then C, D.

---

## A. Open items from our own reviews (platform hygiene)

- [x] **A1. Real browser test** of every new page: Tracks, Bulk Upload (zip/yml upload, Files viewer, Test with solve.py, ✅ 2026-12-17: `tests/browser/a1_flows.py` (11 pass, 3 skip: no container challenge/staged folder in preview)
      Form options, author links), author page `/submit/<token>`, 4 sample downloads, Instances; plus the player flow
      (register → team → Fetch Instance → submit flag → Extend/Stop).
- [x] **A2. Commit the code** to a new git branch (100+ changed files and new folders `guard/`, `CTFd/containers/`, ✅ 2026-12-17: all code lives in github.com/d4ruvil/DeeCTF
      `CTFd/tracks/`, `CTFd/bulk_upload/` are uncommitted on `master`).
- [ ] **A3. Docker network overlap on the laptop**: WiFi is 172.17.x.x = Docker's default bridge, so DNS inside
      containers/builds fails (`pip install` in builds). Fix: `/etc/docker/daemon.json` `bip` + `default-address-pools`,
      restart Docker (restarts other projects' containers too: needs OK).
- [ ] **A4. Load test** (`scripts/load_test.py`, never run). Measure early-event spike, 4 workers, instances.
- [x] **A5. Restore test** of `scripts/backup.sh` output into a throwaway DB; copy backups off the disk regularly. ✅ 2026-12-17: `scripts/restore_test.sh` (throwaway MariaDB; PASS on the latest backup). Off-disk copies still up to the owner.
- [ ] **A6. Email setup** (Config → Email): password reset + author-submission notifications don't work without it.
- [ ] **A7. Delete the old `CTFd/tracks/approved.csv`** (real emails, no longer used). Ask before deleting.
- [ ] **A8. Clean laptop test data** before real use (test teams/users; challenge #3 was overwritten once by a sample).
- [ ] **A9. Self-signed cert**: browsers warn. For a real domain: Let's Encrypt in `conf/nginx/certs/`.
- [x] **A10. Hardcoded limits** → admin settings: 25 pending/link, 500 MB/upload, 5 GB total, solve-check concurrency ✅ 2026-12-15: Bulk Upload → Limits card (10 settings) + solve-check slots + canary lock
      (unlimited now), 180 s solve timeout (never exercised), canary merge race on parallel imports.
- [x] **A11. Image pruning**: old challenge images pile up; add a safe prune (only `deectf-*`, not in use). ✅ 2026-12-17: `scripts/prune_images.sh` (dry-run default)
- [x] **A12. Automated tests for our features** inside the pytest suite (containers, bulk_upload, tracks, guard ✅ 2026-12-15: `tests/deectf/` 45 tests; pytest 793 passed
      currently only have separate selfchecks).
- [x] **A13. DeeCTF README / admin guide** (SERVER_SETUP_PROMPT.md is for a setup agent and still event-specific). ✅ 2026-12-15: README.md, docs/ADMIN_GUIDE.md, docs/CHALLENGE_AUTHOR_GUIDE.md
- [x] **A14. docker-guard residual risk**: a hacked web app can still run unprivileged containers and pull/build ✅ 2026-12-17: GUARD_MAX_CONTAINERS/BUILDS/PULLS
      images (resource abuse). Add global caps in the guard (max containers, max builds at once).
- [x] **A15. i18n / mobile view** not checked. ✅ 2026-12-17: player templates and JS strings wrapped for translation (mobile pass done earlier); a few x-* literals remain English
- [x] **A16. Speed follow-ups (from B3)**: nginx upstream `keepalive 32` + `expires 7d` on `/themes/` + `worker_connections 4096`; ✅ 2026-12-15: nginx keepalive/caching, tags selectinload, current-user cache
      `selectinload(Challenges.tags)` in `get_all_challenges`; cache `get_current_user()` on `g` (~3 fewer queries/request).
- [x] **A17. Small leftovers from the 2026-12-15 features**: author role sees other challenges' NAMES in the editor; ✅ 2026-12-15: all 6 fixed
      staff see an empty "DeeCTF" dropdown header; no waitlist auto-promote on user delete; blood bonus uses initial value
      (Recalculate needed after changes); login/2FA/invite includes only in the core theme; archive skips writeup files;
      anti-cheat hint-farming / same-wrong-flag thresholds hardcoded; old instance rows have no `user_id`.
- [x] **A20. First-start migration race on a brand-new DB** (seen in the 2026-12-16 fresh-clone test): ctfd's first ✅ 2026-12-17: session commit after create_all (fresh MariaDB, 8 workers: 0 errors)
      boot logged `OperationalError 1412 Table definition has changed` during migrations, restarted once (restart: always)
      and then ran fine. Likely a DeeCTF feature `load()` (create_all / ALTER) racing alembic. Make feature table setup run
      after migrations / retry on 1412.
- [x] **A18. Run the per-feature selfchecks + pytest automatically** (one `scripts/check_all.sh`) before every deploy. ✅ 2026-12-15: `scripts/check_all.sh [--pytest]`

---

## B. P1: biggest gaps vs CTF7 / Traboda / organizer post-mortems

- [x] **B1. Anti-cheat dashboard (UI)**: incidents page with severity and pending/confirmed/dismissed: ✅ 2026-12-15: `CTFd/anticheat`, Admin → DeeCTF → Anti-cheat
      same IP across teams, shared container flags, canary/honeypot hits (now CLI only: `scripts/cheat_report.py`),
      too-fast solves (AI/LLM suspicion), hint farming, flag submitted without opening the challenge/instance,
      team comparison, export. (RITSEC 2026: ~100 of ~800 teams DQ'd by hand; more slipped through.)
- [x] **B2. 2FA (TOTP) + better login**: mandatory TOTP for admins, optional for players; recovery codes; ✅ 2026-12-15: `CTFd/twofa`: TOTP+QR+recovery, Google/GitHub/CTFtime login
      Google / GitHub / CTFtime login. (CTF7 has passkeys + TOTP + social login.)
- [x] **B3. Peak-load readiness**: scoreboard/challenge-list caching, first-10-minutes spike (RITSEC: CTFd slow at start; ✅ 2026-12-15: `CTFd/ops` + cache fixes, instance start lock/cap, WORKERS=8
      conINT: too few gunicorn workers), queue for instance starts.
- [x] **B4. First-blood bonus** (e.g. 30/20/10 %) + **blood announcements** to Discord / Telegram webhooks. ✅ 2026-12-15: `CTFd/blood`: awards + Discord/Telegram
- [x] **B5. Certificates**: auto-generated PDF per participant/team after the event (rank, track, event name). ✅ 2026-12-15: `CTFd/certificates`: A4 print + verify link

## C. P2

- [-] **C1. Practice mode** (dropped by user 2026-12-15): keep challenges open after the event with a separate long-running leaderboard;
  profile stats, streaks, badges.
- [x] **C2. Roles**: author (sees/edits only own challenges), support, judge/mentor (scoped permissions). ✅ 2026-12-15: `CTFd/roles`: author/support/judge + audit log
- [x] **C3. Writeup collection** from top teams (also helps against AI cheating). ✅ 2026-12-15: `CTFd/writeups` (off by default)
- [x] **C4. Registration**: manual approval, waitlist, caps, custom questions. ✅ 2026-12-15: `CTFd/registration`: approval/invite/caps+waitlist
- [x] **C5. Post-event archive**: static export of scoreboard + challenges. ✅ 2026-12-15: `CTFd/archive`: static zip, no flags/emails
- [x] **C6. Admin ops dashboard**: live instances, CPU/RAM/disk, error rate, queue. ✅ 2026-12-15: `CTFd/ops` Live ops page

## D. P3 (large, later)

- [ ] **D1. (explained to user 2026-12-15; do later) Multi-node instances**: several Docker hosts behind docker-guard, or Swarm/Kubernetes.
- [ ] **D2. Payments / ticketing** (Razorpay, GST invoices, discount codes): only for paid public events.
- [ ] **D3. Attack-Defense and King of the Hill** formats.
- [x] **D4. Challenge library / marketplace** (reuse past events' challenges). ✅ 2026-12-15: `CTFd/library`

## E. UI, UX and speed (added 2026-12-17)

- [x] **E1. Full redesign** (player + admin, light/dark, sidebar collapse, status + category filters, setup wizard, mobile pass). ✅ 2026-12-17
- [x] **E2. Olive colour palette** (site default via theme settings `{"palette": "olive"}`, per-browser switch). ✅ 2026-12-17
- [x] **E3. Product tour + admin getting-started checklist** (disable auto-start with `{"tour": false}`). ✅ 2026-12-17
- [x] **E4. nginx compression** for CSS/JS/JSON/SVG (admin main.js 1.7 MB -> 580 KB on the wire). ✅ 2026-12-17
- [x] **E5. Split the admin JS bundle** (main.js loads Vue, CodeMirror and EasyMDE on every admin page). ✅ 2026-12-17: lazy editors/highlight, vendor chunks (list pages ~180 KB gzip)
- [x] **E6. Trusted HTTPS** (Let's Encrypt via A9, or mkcert locally): browsers do not cache files on a self-signed cert. ✅ 2026-12-17: `scripts/trust_cert.sh` local CA
- [x] **E7. Admin charts and statistics matrix follow the palette** (colours are still hard-coded). ✅ 2026-12-17
- [ ] **E8. (user declined 2026-12-17) Guided missions** (a challenge split into steps that unlock in order, built on Tracks/prerequisites; CTF7 War Zone idea, without a practice mode).
- [x] **E9. Deploy helper**: one script that syncs a release to the live folder, clears the memoized asset manifest in Redis, restarts and runs check_all. ✅ 2026-12-17: `scripts/deploy.sh`

---

## Where DeeCTF already leads (keep these strong)

- Author portal with per-author links + automatic solve test in throwaway containers (no other platform is self-serve).
- docker-guard (deny-by-default Docker API proxy), per-team container flags + sharing detection, canary flags.
- Tracks (teams + users mode), bulk upload (zip or challenge.yml) with samples and templates.
- HTTPS, secrets in `.env`, secure cookies, daily backups.

## Comparison snapshot (2026-12-14)

| Feature                         | CTFd (OSS)        | CTF7         | Traboda Arena | DeeCTF                  |
| ------------------------------- | ----------------- | ------------ | ------------- | ----------------------- |
| Per-team containers + flags     | plugin            | yes          | yes           | yes                     |
| Flag-sharing detection          | no                | 25 detectors | yes           | container + canary only |
| Anti-cheat dashboard            | no                | yes          | yes           | no (B1)                 |
| Tracks / paths                  | brackets          | no           | yes           | yes                     |
| Author self-submit + solve test | no                | no           | no            | yes                     |
| 2FA / social login              | no                | yes          | SSO           | no (B2)                 |
| First blood / blood bot         | no                | yes          | ?             | no (B4)                 |
| Certificates                    | no                | yes          | ?             | no (B5)                 |
| Payments / ticketing            | no                | yes (INR)    | no            | no (D2)                 |
| Practice mode, badges           | no                | yes          | yes           | no (C1)                 |
| Roles / RBAC                    | admin only        | yes          | yes           | no (C2)                 |
| Multi-node scaling              | no                | k8s/Swarm    | k8s           | no (D1)                 |
| A/D, KotH                       | KotH (enterprise) | managed      | yes           | no (D3)                 |
| Challenge library               | no                | no           | 1000+         | no (D4)                 |

Sources: ctf7.com (home, /features, /compare/*), arena.traboda.com, github.com/SilentProcess87/awesome-ctf-hosting,
sylvie.fyi/posts/ritsec-2026, conint.io/2021/12/2021-ctf-incident-post-mortem, kabir.au/blog/the-ctf-scene-is-dead.
Vendor pages are marketing claims (not independently verified). Reddit/X/YouTube/Instagram/Facebook threads were not
reachable through search; a deeper community survey is still open.
