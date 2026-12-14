FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    EFG_LOG_LEVEL=WARNING

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Official Younit SDK, vendored and pinned (0.2.x-dev @ b9944a9, the revision that ran on Fly).
COPY vendor /app/vendor
RUN pip install --no-cache-dir /app/vendor/younit-sdk

COPY . /app

EXPOSE 8765

# First boot: seed the persistent volume with the bundled history database.
CMD ["sh", "-c", "mkdir -p /app/state && [ -f /app/state/egx33.db ] || cp /app/data/egx33.db /app/state/egx33.db; exec python -m egx33bot.cli serve --no-scan --interval 300"]
