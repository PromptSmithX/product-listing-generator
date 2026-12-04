#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
plg_python=""
for candidate in python3.14 python3.13 python3.12 python3; do
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; assert sys.version_info >= (3,12)' 2>/dev/null; then
        plg_python="$candidate"
        break
    fi
done
if [[ -z "$plg_python" ]]; then
    echo 'Install Python >=3.12, including venv and pip, then run ./start.sh.' >&2
    exit 1
fi
if [[ ! -x .venv/bin/python ]]; then "$plg_python" -m venv .venv; fi
.venv/bin/python -c 'import sys; assert sys.version_info >= (3,12)'
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m app.launcher prepare
.venv/bin/python -m app.cli migrate
.venv/bin/python -m app.launcher admin
read -r APP_HOST APP_PORT < <(.venv/bin/python -m app.launcher address)
.venv/bin/python -m app.launcher browser &
exec .venv/bin/python -m uvicorn app.main:app --host "$APP_HOST" --port "$APP_PORT" --workers 1
