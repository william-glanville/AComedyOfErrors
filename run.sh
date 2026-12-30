#!/usr/bin/env bash
# Launch The Prompt That Ate the Project locally for testing (macOS / Linux).
#
# Usage: ./run.sh [--port 8000] [--host 127.0.0.1] [--tests] [--no-browser] [--no-reload] [--content-dir DIR]
set -euo pipefail
cd "$(dirname "$0")"

PORT=8000
HOST=127.0.0.1
TESTS=0
BROWSER=1
RELOAD=1
CONTENT_DIR=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --port) PORT="$2"; shift 2 ;;
    --host) HOST="$2"; shift 2 ;;
    --tests) TESTS=1; shift ;;
    --no-browser) BROWSER=0; shift ;;
    --no-reload) RELOAD=0; shift ;;
    --content-dir) CONTENT_DIR="$2"; shift 2 ;;
    -h|--help) sed -n '2,5p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

if [[ ! -x .venv/bin/python ]]; then
  echo "Creating virtual environment (.venv)..."
  PY=$(command -v python3 || command -v python) || { echo "Python 3.15+ not found" >&2; exit 1; }
  "$PY" -m venv .venv
fi
PY=.venv/bin/python
echo "Installing promptsim (editable, with dev extras)..."
"$PY" -m pip install --quiet --upgrade pip
"$PY" -m pip install --quiet -e ".[dev]"

[[ -n "$CONTENT_DIR" ]] && export PROMPTSIM_CONTENT_DIR="$(cd "$CONTENT_DIR" && pwd)"
export PROMPTSIM_HOST="$HOST" PROMPTSIM_PORT="$PORT"

if [[ $TESTS -eq 1 ]]; then
  echo "Running pytest..."; "$PY" -m pytest -q -p no:warnings
  if command -v node >/dev/null 2>&1; then echo "Running node tests..."; node --test tests/js/; else echo "node not found; skipping browser-module tests" >&2; fi
  echo "Validating stories..."; "$PY" -m promptsim.cli validate
fi

URL="http://$HOST:$PORT/"
echo "Starting The Prompt That Ate the Project at $URL (Ctrl+C to stop)"
if [[ $BROWSER -eq 1 ]]; then
  ( sleep 2; (command -v xdg-open >/dev/null && xdg-open "$URL") || (command -v open >/dev/null && open "$URL") || true ) &
fi
RELOAD_ARGS=()
[[ $RELOAD -eq 1 ]] && RELOAD_ARGS=(--reload --reload-dir promptsim)
exec "$PY" -m uvicorn promptsim.main:app --host "$HOST" --port "$PORT" "${RELOAD_ARGS[@]}"
