# The image CTFd starts once per team (containers plugin, challenge type "container").
# Build it ON THE CTF SERVER with the name used in challenge.yml (extra.image):
#   docker build -t deectf-web-harbour-manifest .

# AUTHOR: use a small, pinned base image. slim is ~50 MB; avoid full "python:3.12"
# (~1 GB). 350 teams × your image = real disk and RAM.
FROM python:3.12-slim

WORKDIR /app

# Copy requirements alone first so Docker caches the pip layer: changing app.py
# doesn't reinstall Flask on every rebuild.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && useradd --create-home --shell /usr/sbin/nologin sailor

# Copy ONLY src/. Never copy solution/, .env or dist/ into the image: players who
# get a shell (or read the image) would find the answer. .dockerignore blocks them too.
COPY src/ /app/

# Run as a normal user, not root. If your bug gives a shell, players land as
# "sailor". AUTHOR: only run as root if "become root" is part of the challenge.
USER sailor

# The port the app listens on INSIDE the container. In CTFd this is the
# "Internal Port(s)" value (extra.internal_ports in challenge.yml). CTFd maps
# it to a random public port (30000-33000) for each team.
EXPOSE 5000

# DO NOT set the flag here (no "ENV FLAG=..."). Anything in the Dockerfile is
# baked into the image and visible with `docker history`. CTFd passes each
# team's flag at run time in the FLAG env var.

# gunicorn = a production web server (Flask's built-in one is for development).
# -w 1: one worker, because the app keeps state in memory; 4 threads handle a few
# players of the SAME team at once (each team has its own container).
CMD ["gunicorn", "-w", "1", "--threads", "4", "-b", "0.0.0.0:5000", "app:app"]
