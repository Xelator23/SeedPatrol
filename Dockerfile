# syntax=docker/dockerfile:1
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    CONFIG_DIR=/config \
    DATA_ROOT=/data \
    MOVIE_ROOT=/data/media/movies \
    TORRENT_ROOT=/data/torrents \
    PORT=8090

WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && mkdir -p /config /data \
    && chown 99:100 /config
COPY linkcheck ./linkcheck

FROM base AS test
COPY tests ./tests
RUN python -m unittest discover -s tests -v

FROM base AS runtime
ARG VCS_REF=unknown
LABEL org.opencontainers.image.title="Xelavie Link Check" \
    org.opencontainers.image.description="Check Radarr and Sonarr hardlinks against qBittorrent, verify cross-seeds with Qui and compare torrent categories in SeedVault." \
    org.opencontainers.image.source="https://github.com/Xelator23/xelavie-link-check-public" \
    org.opencontainers.image.revision="${VCS_REF}"

USER 99:100
EXPOSE 8090
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8090') + '/healthz', timeout=3).close()"]
CMD ["python", "-m", "linkcheck"]
