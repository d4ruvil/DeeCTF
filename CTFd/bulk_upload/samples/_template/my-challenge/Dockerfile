# CONTAINER challenges only: delete this file for file-only challenges.
# The app gets its per-team flag in the FLAG environment variable. Never put the flag here.
FROM python:3.12-slim
WORKDIR /app
COPY src/ /app/
RUN useradd --create-home --shell /usr/sbin/nologin player
USER player
EXPOSE 5000
CMD ["python", "app.py"]
