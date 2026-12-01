#!/bin/bash
# ─── AgentOS Studio Backend Entrypoint ──────────────────
# Data lives in Cloud Firestore (no database migrations needed).
set -e

echo "→ Starting AgentOS Studio API server..."
# NOTE: do not pass "$@" to uvicorn. On the Heroku container stack
# the web process command is passed as arguments to the image
# ENTRYPOINT, so "$@" would be "./entrypoint.sh" and uvicorn dies
# with "Got unexpected extra argument". The command is fixed here.
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
