#!/usr/bin/env bash
# Build and run The Prompt That Ate the Project in a Docker container (macOS / Linux).
#
# Usage: ./run-docker.sh [--port 8000] [--tag promptsim:latest] [--mount] [--detach] [--no-build] [--no-browser]
#   --mount   bind-mount ./dialogs so stories prepared/published from the UI persist on the host
#   --detach  run in the background (docker logs -f promptsim / docker rm -f promptsim)
set -euo pipefail
cd "$(dirname "$0")"

PORT=8000; TAG=promptsim:latest; MOUNT=0; DETACH=0; BUILD=1; BROWSER=1; NAME=promptsim
while [[ $# -gt 0 ]]; do
  case "$1" in
    --port) PORT="$2"; shift 2 ;;
    --tag) TAG="$2"; shift 2 ;;
    --mount) MOUNT=1; shift ;;
    --detach) DETACH=1; shift ;;
    --no-build) BUILD=0; shift ;;
    --no-browser) BROWSER=0; shift ;;
    -h|--help) sed -n '2,6p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

command -v docker >/dev/null || { echo "docker not found" >&2; exit 1; }
[[ $BUILD -eq 1 ]] && { echo "Building image $TAG..."; docker build -t "$TAG" .; }
docker rm -f "$NAME" >/dev/null 2>&1 || true

ARGS=(run --name "$NAME" -p "$PORT:8000")
[[ $MOUNT -eq 1 ]] && ARGS+=(-v "$(pwd)/dialogs:/app/dialogs")
if [[ $DETACH -eq 1 ]]; then ARGS+=(-d); else ARGS+=(--rm -it); fi
ARGS+=("$TAG")

URL="http://127.0.0.1:$PORT/"
echo "Starting container $NAME at $URL"
if [[ $BROWSER -eq 1 ]]; then
  ( sleep 3; (command -v xdg-open >/dev/null && xdg-open "$URL") || (command -v open >/dev/null && open "$URL") || true ) &
fi
docker "${ARGS[@]}"
[[ $DETACH -eq 1 ]] && echo "Running in the background. Logs: docker logs -f $NAME   Stop: docker rm -f $NAME"
