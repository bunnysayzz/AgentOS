# Deployment - host AgentOS Studio anywhere

One container serves the whole app on a single URL: the React frontend at
`/`, the API at `/api/v1/*`, the admin console at `/admin`, and a health
check at `/health`. The root `Dockerfile` builds that single-service image
(frontend build + FastAPI backend), and `backend/entrypoint.sh` starts
uvicorn on `$PORT`. Every host below runs the same image, so pick whichever
you already pay for.

## Env vars

Copy `backend/.env.example` to `backend/.env` for local runs. On hosted
platforms set the same vars in the dashboard (or `flyctl secrets set` /
`heroku config:set`). Only the first group is required to boot.

| Variable | Required | What it is |
|---|---|---|
| `SECRET_KEY` | Yes | JWT signing secret. Generate one: `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `ENCRYPTION_KEY` | Yes | Key for stored secrets, 32+ bytes |
| `FIREBASE_PROJECT_ID` | Yes | Firebase project id. Firestore is the data store |
| `FIREBASE_SERVICE_ACCOUNT_JSON` | Yes | Full service-account JSON (Firebase Console > Project settings > Service accounts > Generate new private key). Preferred over the individual fields below |
| `FIREBASE_CLIENT_EMAIL` / `FIREBASE_PRIVATE_KEY` | No | Service-account fields, use only if you do not set the JSON above |
| `FIREBASE_REFRESH_TOKEN` / `FIREBASE_CLIENT_ID` | No | Firebase CLI OAuth fallback, local dev only |
| `FIRST_SUPERUSER_EMAIL` | No | Email promoted to superuser on first sign-in |
| `VITE_FIREBASE_API_KEY`, `VITE_FIREBASE_AUTH_DOMAIN`, `VITE_FIREBASE_PROJECT_ID`, `VITE_FIREBASE_APP_ID` (+ storage bucket, sender id) | No | Firebase web config, only for Google Sign-In. These are baked in at frontend build time, so on hosted platforms they only take effect if passed as Docker build args. Email/password auth works without them |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, ... | No | LLM provider keys. Set any to auto-register that provider. Full list in `backend/.env.example` |

## Firestore vs SQLite

Production deploys use Cloud Firestore. SQLite / local mode is for local
dev only: Heroku, Railway, and Fly.io filesystems are ephemeral, so a
SQLite file written on a dyno or machine is wiped on restart or redeploy
and never shared between instances. Do not set `STORAGE_BACKEND=sqlite`
(or `LOCAL_MODE=1`) on a hosted deploy or your data will vanish.

## Render

Already wired up, nothing new to add. `render.yaml` is a single-service
Blueprint: Render builds the frontend, installs backend deps, and starts
uvicorn on `$PORT`. Either **New + > Blueprint** and pick this repo, or
**New + > Web Service** and let Render auto-detect the root `Dockerfile`.
Fill in the env vars marked `sync: false` when prompted. Free web services
sleep after ~15 min idle; the first request after idle takes ~30-50 s.

## Heroku

`heroku.yml` (container stack) + `app.json` (one-click button) are in the
repo root. There is no Procfile on purpose: the container stack ignores it,
and the image ENTRYPOINT already starts the server.

```bash
heroku create <app-name>
heroku stack:set container -a <app-name>
heroku config:set SECRET_KEY=... ENCRYPTION_KEY=... FIREBASE_PROJECT_ID=... \
  FIREBASE_SERVICE_ACCOUNT_JSON='...' FIRST_SUPERUSER_EMAIL=you@example.com
git push heroku feature/host-everywhere:main
```

Or click the Deploy to Heroku button in the README. Heroku has no free
dyno tier; the cheapest paid dyno runs about $5/month and does not sleep.
Heroku dyno filesystems are ephemeral, so use Firestore (see above).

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

```bash
# Build and run the single-service image
docker build -t agentos .
docker run -p 8000:8000 --env-file backend/.env agentos
# -> http://localhost:8000  (health: /health)
```

Or with compose (same single-service image):

```bash
cp backend/.env.example backend/.env   # fill in the secrets
docker compose -f docker-compose.prod.yml up --build -d
```

`docker-compose.yml` is the separate two-service local dev setup (backend
on :8000, frontend on :3000). Use `docker-compose.prod.yml` for real
self-hosting. Set `PORT=9000` to run on a different host port.

## Vercel / Netlify

Honest note: these host static frontends only, not this app. The frontend
alone is browse-only with no API, no auth, and no data. Deploying the
frontend to Vercel or Netlify and pointing `VITE_API_URL` at a backend
hosted elsewhere (Render, Railway, Fly.io, or your own server) works, but
there is no config in this repo for that split setup because the
single-container deploy above is simpler and keeps everything on one URL.

## Checklist before you share the URL

1. `SECRET_KEY` and `ENCRYPTION_KEY` are random and not the example values.
2. `FIREBASE_SERVICE_ACCOUNT_JSON` is set, not the local OAuth fallback.
3. `FIRST_SUPERUSER_EMAIL` is your email, so you own the first workspace.
4. `/health` returns OK.
