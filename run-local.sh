#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -x .venv/bin/python ]]; then
  "${PYTHON_BIN:-python3}" -m venv .venv
  .venv/bin/python -m pip install -r requirements.txt
fi
if [[ ! -d frontend/dist ]]; then
  (cd frontend && npm ci && npm run build)
fi
export PYTHONPATH="$PWD:$PWD/mcp-servers"
exec .venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port "${PORT:-8080}" --no-access-log
