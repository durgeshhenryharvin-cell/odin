#!/usr/bin/env bash
# Start the Odin v2 backend. Reads ../.env (via config.py). Override the port with
# ODIN_PORT. Uses the repo virtualenv at .venv if present.
set -euo pipefail
cd "$(dirname "$0")"

if [ -d .venv ]; then
  # shellcheck disable=SC1091
  . .venv/bin/activate
fi

PORT="${ODIN_PORT:-1201}"

if [ -z "${ODIN_CLI:-}" ]; then
  echo "⚠  ODIN_CLI is not set — deck generation needs a Linux 'claude' binary."
  echo "   Set it in ../.env or export it. See README.md."
fi

# --reload-dir ../engine so edits to the render engine (a sibling package) also
# trigger a reload — without it, uvicorn watches only backend/ and the server keeps
# rendering with stale engine code until manually restarted.
exec uvicorn main:app --reload --reload-dir . --reload-dir ../engine --port "$PORT"
