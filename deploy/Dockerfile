# Star Fleet ground segment: status, ingestor and swarm under deploy/supervisor.py, one replica.
# Build context is the clean stage that deploy.sh creates (code only: no .env, no *.db, no logs).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 APP_DIR=/app DATA_DIR=/data STATUS_PORT=1212

RUN pip install --no-cache-dir "httpx>=0.27" "websockets>=13" "anthropic>=0.70" \
 && useradd --uid 1000 --create-home fleet

WORKDIR /app
COPY --chown=fleet:fleet . /app

# Refuse to build an image that carries secrets or match data.
RUN if find /app \( -name '.env*' -o -name '*.db' -o -name '*.db-wal' -o -name '*.token' -o -name '.mcp.json' \) | grep -q .; then \
      echo "secret or database file in build context" >&2; exit 1; fi \
 && mkdir -p /data && chown fleet:fleet /data

USER fleet
EXPOSE 1212
CMD ["python3", "/app/deploy/supervisor.py"]
