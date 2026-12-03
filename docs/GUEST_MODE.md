# Guest mode & deployment config

## Guest mode: what a visitor sees

AgentOS has one real `guest` backend role (read-only, no secrets, no
mutations), not a frontend accident. A visitor without an account gets:

- **Dashboard**: the demo workspace stats (agents, workflows, prompts,
  tools, artifacts) plus a "Chat with a demo agent" section. No landing
  hero, no "Select a workspace" gate with nothing to select.
- **Workspaces**: exactly one card, the public demo workspace, with a
  "Read-only demo" badge. No empty state, no dead "Load demo workspace"
  button: the button loads the demo workspace through the real backend
  (`GET /demo/workspace`, auto-seeded on first visit, under 2s).
- **Agents / Workflows / Tools / Prompts / Artifacts / Memory /
  Telemetry / Graphs**: the demo workspace's real content, read-only.
  Create buttons, publish toggles, Execute and delete controls are hidden
  for guests; agent chat runs through the capped demo endpoint.
- **Gallery**: the demo agents (seeded by `scripts/seed_public_content.py`
  and the demo service), runnable by guests via "Chat with this agent",
  never editable. Cloning needs an account.
- **Banner**: every guest-readable page shows "Guest demo - read-only,
  data resets hourly. Sign up / Log in to save your work" with a
  Sign up / Log in CTA.

## What stays behind login (with the reason shown)

These pages redirect to `/login?next=<path>&reason=...` and show the
reason on the login form:

| Page | Reason shown |
|---|---|
| Secrets | Secrets need an account |
| Providers / BYOK keys | Provider keys need an account |
| API Keys | API keys need an account |
| Budget settings | Budget settings need an account |
| Webhooks | Webhooks need an account |
| IaC | Infrastructure as code needs an account |
| Evaluations / A-B config | Evaluations / A-B test config need an account |
| Profile | Your profile needs an account |
| Workspace creation / invites / RBAC | Workspace creation needs an account |
| Publishing to Gallery | Creating agents / publishing needs an account |

## The demo workspace

One canonical public workspace, owned by a synthetic `demo-owner`,
flagged `is_demo`, seeded from the same real seed as a signed-in user's
demo workspace (`backend/app/services/demo_service.py`). First guest visit
auto-seeds it server-side. It resets hourly (background task) and via
`POST /demo/reset` (superuser only). Demo data never leaks into server
mode workspaces, and guests can never read a real workspace's Secrets,
API Keys or Budget: those routes keep their auth deps.

## Guest chat (P1)

`POST /demo/chat` lets guests chat with a published demo agent on the
operator's env-configured demo provider key (e.g. `AGENTROUTER_API_KEY`).
Capped per visitor: 5 messages a minute / 20 an hour by default, 10
messages per request, 2000 chars each, 1024 max tokens, no tools, no
execution record, no memory storage. If no demo key is configured the
endpoint answers 503 and the UI shows the honest "demo key not
configured" state instead of faking a reply. Session-only BYOK (key in
sessionStorage, sent per-request, never stored) is a follow-up, not built
yet.

## Safety rules (do not weaken)

- Guest BYOK keys are never stored anywhere (no DB, no localStorage, no
  logs).
- Guests never run shell / file-write / webhook / MCP tools. Demo chat
  runs with `tools=None`.
- Guest mode can never read real workspaces' Secrets, API Keys or Budget.

## Deployment config: what is configurable, and where

Self-hosted mode is not one hard-coded posture. Precedence, highest first:

```
explicit env var > Admin UI (DB) > agentos.yaml > built-in default
```

| Layer | What lives there | Who writes it | Restart? |
|---|---|---|---|
| Env / `.env` | Secrets and infra only: keys, DB URL, storage backend, public URL, port/host, `AGENTOS_MODE`, `AGENTOS_AUTH_MODE`, `AGENTOS_SETUP_TOKEN` / `AGENTOS_INIT_PASSWORD`, `AGENTOS_ADMIN_EMAIL`, `AGENTOS_ENABLE_PERSISTENT_CONFIG`, `AGENTOS_RESET_SETTINGS_ON_START` | Operator / deploy tooling | Yes |
| `agentos.yaml` | Non-secret structural defaults: guest/demo/registration/gallery toggles, default provider/model, budget caps, guest chat caps. Copy `agentos.config.example.yaml` to `agentos.yaml` (or set `AGENTOS_CONFIG_FILE`). | Operator (file) | Yes |
| DB `instance_settings` | Everything changeable after install, edited in Admin Settings (`/admin/settings`, `GET`/`PATCH /api/v1/admin/settings`): the same toggles, defaults and caps | Admin UI | No |
| `user_settings` | Per-user preferences (theme, default model) | Each user | No |

Env/file-locked keys show as read-only in the Admin UI with their source
badge (`env` / `file` / `saved` / `default`). `AGENTOS_ENABLE_PERSISTENT_CONFIG=false`
makes env authoritative again (Admin UI edits are NOT saved - the Open
WebUI escape hatch). `AGENTOS_RESET_SETTINGS_ON_START=true` wipes the
stored settings once at boot (lock-out recovery; unset it after).

## Modes

| Mode | Auth | Storage | Guest | Registration |
|---|---|---|---|---|
| `local` (`AGENTOS_MODE=local` or `LOCAL_MODE=1`) | None: synthetic local user, superuser | SQLite | Off (no anonymous state) | Off |
| `server` (`AGENTOS_MODE=server`) | Firebase Auth; first admin via `/setup` | Firestore | Off by default | Closed by default |
| `demo` (`AGENTOS_MODE=demo`) | Firebase Auth | Firestore | On | Open |
| `shared` (default) | Firebase Auth | Firestore | On | Open |

Local mode binds `127.0.0.1` by default and refuses `0.0.0.0` without
auth unless `AGENTOS_PUBLIC_UNAUTHENTICATED_I_UNDERSTAND_THE_RISK=true`
is set. Local mode is never the Heroku/demo mode.

Mode is chosen in the first-run wizard and stored in the DB
(`instance.mode`); `AGENTOS_MODE` env pre-sets it and wins when set.
Changing mode after setup is a confirmed one-way migration and does not
migrate data: switching storage never moves stored data. Demo mode is
resettable by design. Auth provider `sso` is not implemented: setting
`AGENTOS_AUTH_MODE=sso` fails startup loudly instead of faking it.

## First run (`/setup`)

1. **Mode** - Local / Server / Demo. Pre-selected from `AGENTOS_MODE`.
2. **Admin account** - name + email. Firebase owns the password; setup
   nominates the email and the admin is promoted on first sign-in of that
   email (or immediately when a valid Firebase ID token is passed).
3. **Access** - guest / demo / registration / gallery toggles.
4. **Provider defaults & caps** - default provider/model, demo budget
   caps, guest chat caps. Keys are never entered here.

`/setup` is gated by a setup token: generated on first boot, printed in
the startup logs, persisted to `backend/data/.setup-token`, or
`AGENTOS_SETUP_TOKEN` / `AGENTOS_INIT_PASSWORD` when set. The first
visitor without the token sees "setup locked", not an admin-creation
form. After setup the token is invalidated and `/setup` answers 403.

Headless installs skip the wizard: set `AGENTOS_ADMIN_EMAIL` (plus
optional `AGENTOS_ADMIN_NAME`) and first boot nominates that email as
admin, closes signup and marks setup complete. There is deliberately no
`AGENTOS_ADMIN_PASSWORD`: passwords live in Firebase, and setting that
var refuses startup with an explanation instead of silently ignoring it.

In first-admin (server) mode with setup incomplete, the API answers
`409 SETUP_REQUIRED` for everything except the setup endpoints, and the
SPA redirects to `/setup`. Local/demo/shared modes are unaffected.
Setup sets `setup_completed` in the DB and never reappears on refresh.

The full 7-step wizard (auth provider choice, storage/DB, provider
test-connection, workspace/budget/retention, review) and the full Admin
Settings sections (Auth & SSO, Providers/BYOK, Storage, Retention,
Branding, per-workspace overrides) are a follow-up; this PR ships the
single-page setup and the Admin Settings skeleton with the wired toggles.
