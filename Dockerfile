# The library's web app, Claude connector and command line. See DEPLOY.md.
FROM python:3.12-slim-bookworm

# rclone copies the backups to Cloudflare R2 (the "backup" service in compose.yaml).
RUN apt-get update \
    && apt-get install -y --no-install-recommends rclone ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.11.16 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# Dependencies first, so changing the code doesn't reinstall them.
COPY pyproject.toml uv.lock .python-version README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

COPY --chmod=755 deploy/backup.sh /usr/local/bin/articledb-backup
COPY --chmod=755 deploy/restore.sh /usr/local/bin/articledb-restore

RUN useradd --uid 1000 --create-home app && mkdir /data && chown app /data
USER app
RUN mkdir -p ~/.config/rclone && touch ~/.config/rclone/rclone.conf  # settings come from the environment
ENV PATH=/app/.venv/bin:$PATH ARTICLEDB_DATA=/data ARTICLEDB_HOST=0.0.0.0
VOLUME /data
EXPOSE 8484
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8484/login', timeout=4)"
CMD ["articledb", "serve"]
