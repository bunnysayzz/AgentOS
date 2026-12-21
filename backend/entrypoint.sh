#!/bin/bash
# ─── AgentOS Studio Backend Entrypoint ──────────────────
# Storage is pluggable (Firestore, SQLite, Postgres, MySQL, Mongo).
# The schema version gate runs at boot in the app, not here.
set -e

echo "→ Starting AgentOS Studio API server..."

# Bind host: AGENTOS_HOST wins; otherwise 127.0.0.1 in local mode and
# 0.0.0.0 elsewhere (Heroku/Render need 0.0.0.0 - $PORT only binds there).
# Local mode has no login at all, so a public bind without auth is refused
# unless the operator sets AGENTOS_PUBLIC_UNAUTHENTICATED_I_UNDERSTAND_THE_RISK=true.
# The app itself re-checks this at startup (settings.validate_local_mode_bind),
# so a direct `uvicorn app.main:app --host 0.0.0.0` in local mode fails too.
HOST="${AGENTOS_HOST:-}"
if [ -z "$HOST" ]; then
  if [ "${AGENTOS_MODE:-}" = "local" ] || [ "${LOCAL_MODE:-}" = "1" ]; then
    HOST="127.0.0.1"
  else
    HOST="0.0.0.0"
  fi
fi
if { [ "${AGENTOS_MODE:-}" = "local" ] || [ "${LOCAL_MODE:-}" = "1" ]; } \
   && [ "$HOST" = "0.0.0.0" ] \
   && [ "${AGENTOS_PUBLIC_UNAUTHENTICATED_I_UNDERSTAND_THE_RISK:-}" != "true" ]; then
  echo "❌ Refusing to run local mode on 0.0.0.0 without auth: local mode has no login, so anyone on the network could use it." >&2
  echo "   Bind 127.0.0.1 (the default), or set AGENTOS_PUBLIC_UNAUTHENTICATED_I_UNDERSTAND_THE_RISK=true if you really mean to expose it." >&2
  exit 1
fi

# NOTE: do not pass "$@" to uvicorn. On the Heroku container stack
# the web process command is passed as arguments to the image
# ENTRYPOINT, so "$@" would be "./entrypoint.sh" and uvicorn dies
# with "Got unexpected extra argument". The command is fixed here.
#
# Subpath hosting: ROOT_PATH (e.g. /agentos) is passed to uvicorn as
# --root-path. FastAPI reads root_path from the server; hardcoding it
# in FastAPI() is deprecated as of FastAPI 0.146. See docs/DEPLOYMENT.md.
ROOT_PATH_ARGS=()
if [ -n "${ROOT_PATH:-}" ]; then
  ROOT_PATH_ARGS=(--root-path "$ROOT_PATH")
fi
# --no-proxy-headers: uvicorn must not rewrite the client address from
# X-Forwarded-For (its default trusts the leftmost, client-supplied
# entry). The app resolves the client itself from the trusted proxy
# hop, TRUSTED_PROXY_HOPS in app/core/rate_limit.py.
exec uvicorn app.main:app --host "$HOST" --port "${PORT:-8000}" --no-proxy-headers "${ROOT_PATH_ARGS[@]}"
