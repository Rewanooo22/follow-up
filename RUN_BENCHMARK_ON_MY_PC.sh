#!/usr/bin/env bash
# Same as the .bat for macOS/Linux.
set -euo pipefail
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
pip install -q -r requirements.txt -r requirements-ai.txt
python scripts/fetch_models.py
python benchmark/laptop_benchmark.py "$@"
