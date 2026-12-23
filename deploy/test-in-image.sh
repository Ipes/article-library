#!/bin/sh
# Runs the tests inside the server's image, against its SQLite and libraries (the Mac's differ:
# SQLite 3.53 there accepted triggers that the image's 3.40 refuses). Run before deploying:
#   docker build -t articledb . && deploy/test-in-image.sh
set -eu
cd "$(dirname "$0")/.."
docker run --rm -u root -v "$PWD":/src:ro --entrypoint sh "${IMAGE:-articledb}" -c '
  mkdir /tmp/w && cd /src && tar --exclude=./.venv --exclude=./data -cf - . | tar -xf - -C /tmp/w && cd /tmp/w
  UV_PYTHON_DOWNLOADS=never uv sync --frozen -q
  .venv/bin/python -c "import sqlite3; print(\"SQLite\", sqlite3.sqlite_version)"
  .venv/bin/python -m pytest -q -p no:cacheprovider'
