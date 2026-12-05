# Storage backends: deploy with any database

AgentOS stores everything through one document-store interface
(`backend/app/core/db.py`): collections of plain dicts with `id`,
`created_at` and `updated_at`. Every backend implements the same
interface, so services run unchanged on any of them. Pick the backend at
deploy time, with no code changes.

## Supported backends

| Backend | `STORAGE_BACKEND` | Needs | Best for |
|---|---|---|---|
| Cloud Firestore | `firestore` (default in shared mode) | Firebase project | The hosted default, zero ops |
| SQLite file | `sqlite` (default in local mode) | Nothing, stdlib only | Single-user local runs, dev |
| Postgres | `postgres` | `DATABASE_URL=postgresql://...` + `psycopg[binary]` | Production multi-user |
| MySQL / MariaDB | `mysql` | `DATABASE_URL=mysql+pymysql://...` + `PyMySQL` | Production multi-user |
| Any SQL URL | `sql` | `DATABASE_URL` (any SQLAlchemy URL) | Whatever your infra already runs |
| MongoDB | `mongo` | `MONGODB_URI=mongodb://...` + `pymongo` | Teams already on Mongo |

Postgres, MySQL and SQLite all run through one `SQLAlchemyDB` class (one
table per collection: `seq`, `id`, `doc` JSON), the Open WebUI / Langflow
pattern. MongoDB stores documents as-is with `id` as `_id`.

## How the backend is chosen

Precedence, first wins:

1. `STORAGE_BACKEND` env var.
2. `storage_backend:` key in `agentos.yaml` (copy
   `agentos.config.example.yaml` to `agentos.yaml`, or set
   `AGENTOS_CONFIG_FILE`).
3. Auto: `sqlite` in local mode, `firestore` otherwise.

Connection strings are **env-only** (`DATABASE_URL`, `MONGODB_URI`):
they hold passwords, so they never go in the config file. The Admin UI
shows the active backend read-only: it cannot change it, because the
settings document lives in the store itself, so the store cannot be
picked from the store.

Invalid values fail fast at boot with a clear error, never a silent
fallback to a different backend.

## Deploying without Firebase

Two things make a Firebase-less deploy real, and both ship together:

1. **Storage**: pick `sqlite`, `postgres`, `mysql` or `mongo` as above.
   No Firebase project is needed to boot or to serve traffic.
2. **Auth**: local email/password auth. It is on whenever no Firebase
   project is configured, or the install runs first-admin (server) mode.
   `POST /api/v1/auth/local/signup` and `/auth/local/signin` issue local
   JWTs (bcrypt hashes, never stored in plaintext); the Login and
   Register pages use them automatically when Google sign-in is
   unavailable. The first account on an empty install becomes superuser
   (first-user-is-admin, the Open WebUI / Dify pattern), which bootstraps
   a Firebase-less server. First-run setup (`/setup`) also accepts an
   `admin_password` to claim the admin without a Firebase sign-in.

Keep the same `SECRET_KEY` and `ENCRYPTION_KEY` across reinstalls, or
stored provider keys and secrets become undecryptable.

## Switching backends

Changing `STORAGE_BACKEND` never moves data (the Dify / Langflow rule).
Move it explicitly with the migration command, which copies every
collection and then verifies per-collection row counts:

```bash
# See what would move, move nothing.
python backend/scripts/migrate_storage.py --source firestore --target sql \
    --target-url postgresql://user:pass@host:5432/agentos --dry-run

# Copy everything, with a row-count check at the end.
python backend/scripts/migrate_storage.py --source firestore --target sql \
    --target-url postgresql://user:pass@host:5432/agentos

# Only some collections, or list what the source holds.
python backend/scripts/migrate_storage.py --source sqlite --target mongo \
    --target-uri mongodb://localhost:27017/agentos --collections users workspaces
python backend/scripts/migrate_storage.py --source firestore --list-collections
```

The copy is idempotent (same document ids), so a failed run can simply
be retried. Then point the install at the new backend and restart.

## Docker Compose with Postgres or MongoDB

```bash
# Postgres-backed stack (backend + frontend + postgres).
docker compose -f docker-compose.yml -f docker-compose.postgres.yml up --build

# MongoDB-backed stack instead.
docker compose -f docker-compose.yml -f docker-compose.mongo.yml up --build
```

The compose file starts the database container and sets
`STORAGE_BACKEND` + `DATABASE_URL` / `MONGODB_URI` for the backend.
Change the passwords in the compose file (or set `POSTGRES_PASSWORD`
/ `MONGO_PASSWORD` in the environment) before any real use.

## Health and readiness

- `GET /health` - liveness only: the process is up. No dependencies.
- `GET /ready` - readiness: 200 only when the storage backend answers,
  503 until it does. Point orchestrator readiness probes here.
- `GET /health/db` - database health: same ping as `/ready`, always 200
  with the result and the backend name (never the connection string).

## Proven against real servers

The backends are not only unit-tested. The `db-integration` CI job
runs `backend/tests_integration/test_db_integration.py` against real
service containers on every push and PR: Postgres 16, MySQL 8.0 and
MongoDB 7, one matrix leg per backend. Each leg proves two layers:

1. **Adapter CRUD** on the real server: set/get roundtrip (including
   explicit `None`, unicode, nested docs), add/query/count, bool vs int
   filters, overwrite/delete, `query_since` / `query_top`, aggregates,
   and provider-config rows.
2. **App boot + HTTP CRUD**: the real uvicorn server starts in local
   mode on that backend, `/ready` reports the backend as ready, then
   workspace -> agent -> memory entry are created, read and deleted
   over the API, and provider configs are listed.

Run the same suite locally (needs the servers running, e.g. via the
compose files above, or a local install):

```bash
# Postgres
TEST_STORAGE_BACKEND=postgres \
  TEST_DATABASE_URL='postgresql+psycopg://agentos:agentos-test@localhost:5432/agentos' \
  pytest backend/tests_integration/ -q

# MySQL
TEST_STORAGE_BACKEND=mysql \
  TEST_DATABASE_URL='mysql+pymysql://agentos:agentos-test@localhost:3306/agentos' \
  pytest backend/tests_integration/ -q

# MongoDB
TEST_STORAGE_BACKEND=mongo TEST_MONGODB_URI='mongodb://localhost:27017/agentos' \
  pytest backend/tests_integration/ -q
```

Without `TEST_STORAGE_BACKEND` the tests skip, so a plain `pytest`
run never needs a server.

## Notes and limits

- Table creation on the SQL backend runs under a Postgres advisory lock,
  so two replicas starting at once cannot race `CREATE TABLE` (the
  Langflow migration pattern). Migrations run once, from one replica.
- Filtering beyond one equality filter happens in Python, on every
  backend, so behaviour is identical across them. Collections are small
  in this app; if a collection grows past tens of thousands of docs,
  add a backend-native index for the filtered field.
- MongoDB document keys must be plain field names (no dots, no leading
  `$`); the app's own documents already are.
- SQLite uses WAL mode with a 5 s busy timeout; it is for single-user
  or dev use, not concurrent multi-user production (same limit as Open
  WebUI documents for SQLite).
