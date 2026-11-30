#!/usr/bin/env bash
# One-command local run:   ./run.sh         → http://localhost:8000
#                           ./run.sh test    → run the pytest suite
#                           PORT=9000 ./run.sh
set -euo pipefail
cd "$(dirname "$0")"

PY=${PYTHON:-python3}
if [ ! -d .venv ]; then
  echo "▸ creating virtualenv (.venv)"
  "$PY" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
if [ ! -f .venv/.deps-installed ] || [ requirements-dev.txt -nt .venv/.deps-installed ] || [ requirements.txt -nt .venv/.deps-installed ]; then
  echo "▸ installing dependencies"
  pip install -q --upgrade pip
  pip install -q -r requirements-dev.txt
  touch .venv/.deps-installed
fi
[ -f .env ] && set -a && source .env && set +a

if [ "${1:-}" = "test" ]; then
  exec env PRAMAAN_LLM=off python -m pytest "${@:2}"
fi

PORT=${PORT:-8000}
echo "▸ Pramaan running at http://localhost:${PORT}  (API docs: /docs)"
if [ -n "${ANTHROPIC_API_KEY:-}" ]; then echo "  intent judge: claude-haiku-5-5 (ambiguous cases only)"; else echo "  intent judge: offline heuristic (set ANTHROPIC_API_KEY to enable the LLM tier)"; fi
exec uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
