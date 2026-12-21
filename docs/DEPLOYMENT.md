# Deployment - host AgentOS Studio anywhere

One container serves the whole app on a single URL: the React frontend at
`/`, the API at `/api/v1/*`, the admin console at `/admin`, and a health
check at `/health`. The root `Dockerfile` builds that single-service image
(frontend build + FastAPI backend), and `backend/entrypoint.sh` starts
uvicorn on `$PORT`. Every host below runs the same image, so pick whichever
you already pay for.

## Env vars

Copy `backend/.env.example` to `backend/.env` for local runs. On hosted
platforms set the same vars in the dashboard (or `flyctl secrets set`). Only the first group is required to boot.

| Variable | Required | What it is |
|---|---|---|
| `SECRET_KEY` | Yes | JWT signing secret. Generate one: `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `ENCRYPTION_KEY` | Yes | Key for stored secrets, 32+ bytes |
| `FIREBASE_PROJECT_ID` | Only for Firestore | Firebase project id. Required when the storage backend is Firestore (the shared-mode default); local mode and the SQLite/Postgres/MySQL/Mongo backends need no Firebase project |
| `FIREBASE_SERVICE_ACCOUNT_JSON` | Only for Firestore | Full service-account JSON (Firebase Console > Project settings > Service accounts > Generate new private key). Preferred over the individual fields below |
| `FIREBASE_CLIENT_EMAIL` / `FIREBASE_PRIVATE_KEY` | No | Service-account fields, use only if you do not set the JSON above |
| `FIREBASE_REFRESH_TOKEN` / `FIREBASE_CLIENT_ID` | No | Firebase CLI OAuth fallback, local dev only |
| `FIRST_SUPERUSER_EMAIL` | No | Email promoted to superuser on first sign-in |
| `VITE_FIREBASE_API_KEY`, `VITE_FIREBASE_AUTH_DOMAIN`, `VITE_FIREBASE_PROJECT_ID`, `VITE_FIREBASE_APP_ID` (+ storage bucket, sender id) | No | Firebase web config, only for Google Sign-In. Served at runtime via `/config.js`, so no frontend rebuild is needed to change them. Email/password auth works without them |
| `AGENTOS_PUBLIC_URL` | No | Canonical public origin of this deployment, e.g. `https://agentos.example.com`. Empty means derive it from the incoming request. `sitemap.xml` and `robots.txt` are generated from it; never put another deployment's URL here |
| `ROOT_PATH` | No | Subpath prefix, e.g. `/agentos` (uvicorn `--root-path`). Empty means root hosting. See "Subpath hosting" below |
| `AGENTROUTER_BASE_URL` | No | Your AgentRouter proxy URL. No default: when empty the AgentRouter provider is not seeded, so nothing depends on a proxy you do not control |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, ... | No | LLM provider keys. Set any to auto-register that provider. Full list in `backend/.env.example` |

## Choosing storage

Firebase is one option, not a requirement. Shared mode defaults to
Cloud Firestore, and Google Sign-In needs the Firebase web config,
but local mode (SQLite), Postgres, MySQL and Mongo all run with zero
Firebase config, and email/password auth works without it too. See
[STORAGE_BACKENDS.md](STORAGE_BACKENDS.md) for the full matrix.

The one real constraint is the filesystem: hosted-platform disks are
ephemeral, so a SQLite file on Heroku/Render/Railway/Fly is wiped on
restart and never shared between instances. On those hosts use
Firestore or an external Postgres/MySQL/Mongo. On your own server
with Docker, SQLite is fine: `docker-compose.prod.yml` keeps it (and
local-disk artifacts) in the `agentos_data` named volume, which
survives restarts and image upgrades. Only `docker compose down -v`
deletes it.

## Render

Already wired up, nothing new to add. `render.yaml` is a single-service
Blueprint: Render builds the frontend, installs backend deps, and starts
uvicorn on `$PORT`. Either **New + > Blueprint** and pick this repo, or
**New + > Web Service** and let Render auto-detect the root `Dockerfile`.
Fill in the env vars marked `sync: false` when prompted. Free web services
sleep after ~15 min idle; the first request after idle takes ~30-50 s.

## Railway

`railway.json` builds the root `Dockerfile` and health-checks `/health`.

1. Railway dashboard: **New Project > Deploy from GitHub repo**, pick this repo.
2. Set the env vars from the table above in the service **Variables** tab.
3. Deploy. Railway assigns a public domain under **Settings > Networking >
   Generate Domain**.

Railway sets `$PORT` for you. Hobby plan is usage-based (about $5/month
credit included); the free trial credit runs out, so this is not free
forever.

## Fly.io

`fly.toml` builds the root `Dockerfile`, serves on internal port 8000,
and keeps one shared-cpu machine running so the app does not sleep.

```bash
# rename `app` in fly.toml to your own name first (agentos-studio is a placeholder)
flyctl launch --no-deploy
flyctl secrets set SECRET_KEY=... ENCRYPTION_KEY=... FIREBASE_PROJECT_ID=... \
  FIREBASE_SERVICE_ACCOUNT_JSON='...' FIRST_SUPERUSER_EMAIL=you@example.com
flyctl deploy
```

A 1x shared-cpu machine with 1 GB RAM is about $5-6/month. Fly gives a
small free allowance for new accounts; past that it is pay-as-you-go.

## Docker / self-host

Released images are published to GHCR on each release tag by the
Release image workflow, with the image digest and a checksum file
as a workflow artifact:

```bash
docker pull ghcr.io/bunnysayzz/agentos:<version>
# Exact bytes, for deploys and rollbacks: pin the digest instead.
docker pull ghcr.io/bunnysayzz/agentos@sha256:<digest-from-the-artifact>
```

First publish note for the repo owner: a new GHCR package starts
private. Make it public once under the package settings (Package
settings > Change visibility) so self-hosters can pull without a
token. No extra secret is needed to publish; the workflow uses its
own `GITHUB_TOKEN` with `packages: write`.

Or build the single-service image yourself:

```bash
docker build -t agentos .
docker run -p 8000:8000 --env-file backend/.env \
  -v agentos_data:/srv/backend/data agentos
# -> http://localhost:8000  (health: /health)
```

The volume mount matters when storage is SQLite or artifacts live
on local disk; without it that data dies with the container. With
Firestore or an external database it is harmless to keep.

Or with compose (same single-service image, volume included):

```bash
cp backend/.env.example backend/.env   # fill in the secrets
docker compose -f docker-compose.prod.yml up --build -d
```

`docker-compose.yml` is the separate two-service local dev setup (backend
on :8000, frontend on :3000). Use `docker-compose.prod.yml` for real
self-hosting. Set `PORT=9000` to run on a different host port.
Backend dependencies in the image come from the pinned
`backend/requirements.lock`, so rebuilding a commit installs the
same package versions every time.

## Subpath hosting

Set `ROOT_PATH` to a prefix (e.g. `/agentos`) to serve the app under
`https://your-host/agentos`. The backend honors it via uvicorn
`--root-path` (passed by `backend/entrypoint.sh` and `render.yaml`):
the API, `/docs`, `/health`, `/config.js`, `/sitemap.xml` and
`/robots.txt` all work under the prefix. Honest limit: the SPA itself
uses absolute asset paths (`/config.js`, `/favicon.svg`), so the
frontend does not fully load under a subpath yet - it needs a matching
frontend base at build time. Root hosting (the default) is unaffected.

## Firebase Authorized domains (Google Sign-In)

Google Sign-In only works after your deployment's domain is allowed in
Firebase: Firebase Console > Authentication > Settings > Authorized
domains > Add domain, then add your host (e.g. `agentos.example.com`).
Without this step the Google popup fails with an unauthorized-domain
error even when every env var is correct. Local dev needs
`localhost` there too (Firebase includes it by default).

## Vercel / Netlify

Honest note: these host static frontends only, not this app. The frontend
alone is browse-only with no API, no auth, and no data. A split-origin
frontend (static host here, backend elsewhere) does not work: REST is
internal same-origin only and refuses cross-origin requests, so the
frontend must be served by the backend itself, as in the
single-container deploy above. External clients use GraphQL or MCP
with an API key, not REST.

## Checklist before you share the URL

1. `SECRET_KEY` and `ENCRYPTION_KEY` are random and not the example values.
2. If you use Firestore: `FIREBASE_SERVICE_ACCOUNT_JSON` is set, not the local OAuth fallback. If you use another backend, its connection string is set and a backup exists.
3. `FIRST_SUPERUSER_EMAIL` is your email, so you own the first workspace.
4. `/health` returns OK.
5. Your domain is in Firebase Authorized domains (see above), or Google Sign-In will fail.
6. `AGENTROUTER_BASE_URL` points at your own proxy (or is empty) - the app ships no default proxy.
