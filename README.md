# <img src="docs/assets/logo.png" width="44" height="44" align="absmiddle" alt="AgentOS Studio logo"> AgentOS Studio

[![CI](https://github.com/bunnysayzz/AgentOS/actions/workflows/ci.yml/badge.svg)](https://github.com/bunnysayzz/AgentOS/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Self-hosted, bring-your-own-key control plane for AI agents. Workspaces
with roles, versioned agents and prompts, a ReAct run loop you can call
from outside the UI, tools resolved fresh on every run, enforcing
guardrails, and traces with tokens and cost on every run. Your keys,
your data, your infrastructure. No per-seat pricing, no inference markup.

**[Live demo](https://agentosstudio.eu.cc)** (guest, no signup, data
resets on restart) · **[Website](https://agentos-studio.pages.dev)**

<img src="docs/assets/demo.gif" width="960" alt="AgentOS Studio demo: dashboard, opening an agent, click-to-map on the canvas, then a Playground run with live trace, tokens and cost">

| Dashboard | Agent chat with trace |
|---|---|
| ![Dashboard](docs/assets/dashboard.png) | ![Playground run with tool call, trace, tokens and cost](docs/assets/chat-trace.png) |
| Canvas | Knowledge with citations |
| ![Workflow canvas](docs/assets/canvas.png) | ![Knowledge search with citation chunks](docs/assets/knowledge.png) |

## What it does

- **Agents and teams.** Configurable models, prompts, tool bindings,
  lifecycle (draft, activate, pause, cancel). Supervisor teams delegate
  with real tool calls; each delegation is a sub-run with its own tokens
  and cost. Orchestrators and cron schedules included.
- **Workflows.** DAG canvas with manual, webhook, form, and schedule
  triggers, typed state, approval pauses.
- **Tools.** Versioned registry, per-agent binding, design report on
  every tool, duplicate with secrets stripped, Not configured labelling.
  Python code tools run in a Monty sandbox on the same server, no
  external key. One-click connectors for Google, GitHub, Slack, plus
  HTTP, Telegram, Discord, Notion, Postgres, WhatsApp.
- **MCP.** Server at `/mcp` (Streamable HTTP) for Claude Desktop,
  Cursor, and other MCP clients with an API key. Gateway for your own
  MCP servers with SSRF guard and tool pins.
- **Guardrails that enforce.** Input rail (injection, PII), pre-call
  budget reservation, approval pause on write tools, SSRF guard, output
  validation, audit trail. Approvals inbox collects every pending
  decision in one place.
- **Traces and cost.** Node-level tracing, answer receipts (tools,
  citations, model, tokens, cost, duration), budget caps that stop
  before the call, cost reconcile against the provider bill.
- **Memory and knowledge.** Session memory with temporal facts and
  search. Documents (text, Markdown, CSV, JSON, PDF) with parse preview
  and chunk-level citations.
- **Workspaces.** Multi-tenant isolation, Owner/Admin/Member/Viewer
  roles, invites, guest demo mode, Personal workspace per user.
- **Pluggable storage and auth.** Firestore, SQLite, Postgres, MySQL,
  or MongoDB; local disk or any S3-compatible storage. Firebase,
  local email/password, generic OIDC, or no-auth. Zero Firebase needed.
- **Also in the box.** Prompt versioning with staging/production
  promotion labels and rollback, evaluations and A/B testing,
  annotation queue, online eval sampling, alert rules, trace to
  dataset, YAML export/import, community gallery, logs with
  redaction and owner-configured sinks, AG-UI streaming, audit hash
  chain, offsite backup, key rotation, starter pack.

External clients use GraphQL (`/graphql`) or MCP with an API key. REST
is internal, same-origin only, by design. Details:
[docs/GRAPHQL.md](docs/GRAPHQL.md), [docs/GOVERNANCE.md](docs/GOVERNANCE.md),
[docs/LOGS.md](docs/LOGS.md), [ARCHITECTURE.md](ARCHITECTURE.md).

## Quick start

Python 3.12 and Node 22 (3.11+ and 20+ work). No database to install;
tables and collections are created on first use.

Local mode, no account, no Firebase, SQLite on disk:

```bash
# Backend (terminal 1)
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
LOCAL_MODE=1 STORAGE_BACKEND=sqlite uvicorn app.main:app --reload --port 8000

# Frontend (terminal 2)
cd frontend
npm install
VITE_LOCAL_MODE=1 npm run dev   # http://localhost:5173
```

Or `./start.sh` from the repo root for both. Multi-user shared mode
(Firebase or local auth): copy `backend/.env.example` and
`frontend/.env.example`, fill in keys, run the same commands without
the local-mode env vars. Auth modes compared in
[docs/README.md](docs/README.md#auth-modes).

## Deploy

One Docker image serves everything: backend plus built frontend on a
single URL (`/` app, `/gallery`, `/graphql`, `/mcp`, `/health`).

- Render: Blueprint from `render.yaml`, or Web Service from the root
  `Dockerfile`
- Railway (`railway.json`), Fly.io (`fly.toml`)
- Docker: `ghcr.io/bunnysayzz/agentos:<version>`, or
  `docker compose -f docker-compose.prod.yml up --build -d`

Set `SECRET_KEY`, `ENCRYPTION_KEY`, your storage config, and provider
keys. Full steps and env vars: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md),
[docs/STORAGE_BACKENDS.md](docs/STORAGE_BACKENDS.md).

## Architecture

FastAPI backend, React frontend, one service. Runs, traces, budget,
and history are one synced record, not four views that drift. Agent
code tools run in-process via Monty; connectors run with encrypted
credentials and write actions behind approval. Tenant boundary is the
workspace; everything is workspace-scoped, sharing is clone/export
without secrets.

## Testing

```bash
cd backend && python -m pytest          # coverage gate 80%
cd frontend && npm test && npm run build
```

CI runs backend, frontend, three database backends, secret scan,
workflow lint, dependency review, migration roundtrip, contract diff,
and Playwright e2e with accessibility checks. One aggregator check,
`CI OK`, gates merges to main.

## Contributing

Issues and PRs welcome. Claim an issue before starting big work, keep
changes small, add tests for changed code. Maintainers can drive PRs
with slash commands in comments: `/test`, `/hold`, `/label <name>`,
`/assign`, `/close`, and friends. Full list and setup:
[CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
