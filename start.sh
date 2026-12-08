#!/usr/bin/env bash
# One-command local start. Creates a venv, installs the two dependencies, prepares the demo database, runs the app.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PYTHON:-python3}
if [ ! -d .venv ]; then "$PY" -m venv .venv; fi
# shellcheck disable=SC1091
source .venv/bin/activate
pip install -q -r requirements.txt
if [ ! -f data/followup.db ]; then
  python -m app.cli initdb
  python -m app.cli seed --password "demo-password-1234"
fi
echo "Open http://127.0.0.1:5055  (admin / reviewer / viewer, password demo-password-1234)"
exec python run.py
