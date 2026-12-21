# AgentOS Studio docs

Start here. The repo root [README](../README.md) is the overview;
[ARCHITECTURE](../ARCHITECTURE.md) is the full walkthrough of the API map,
data model, and auth flow.

## Install and run

- Local mode, no Firebase and no account: [README: Quick start](../README.md#fastest-path-local-mode-no-firebase-no-account)
- Shared mode, multi-user with Firebase: [README: Quick start](../README.md#shared-mode-multi-user-with-firebase)
- Deploy (Render, Docker, Railway, Fly.io): [README: Deploy](../README.md#deploy) and [DEPLOYMENT.md](DEPLOYMENT.md)
- Storage backends (Firestore, SQLite, Postgres, MySQL, MongoDB): [STORAGE_BACKENDS.md](STORAGE_BACKENDS.md)
- Updating, update notices, offline installs: [UPDATING.md](UPDATING.md)
- Backup, restore and encryption key recovery: [BACKUP.md](BACKUP.md)
- Contributing, checks, and PR process: [CONTRIBUTING](../CONTRIBUTING.md)

## Auth modes

| Mode | How you sign in | Storage | Firebase needed? |
|---|---|---|---|
| Local (`LOCAL_MODE=1` or `AGENTOS_MODE=local`, frontend `VITE_LOCAL_MODE=1`) | None: you are automatically the local user (`local@agentos.local`, superuser) with a default `local` workspace | SQLite (default) | No |
| Shared (default) | Firebase Auth (email/password or Google Sign-In) | Cloud Firestore | Yes |
| Server (`AGENTOS_MODE=server`) | Firebase Auth; first admin via the gated `/setup` wizard (setup token), registration closed by default | Cloud Firestore | Yes |
| Demo (`AGENTOS_MODE=demo`) | Firebase Auth; guests browse the seeded demo workspace and chat with demo agents | Cloud Firestore | Yes |

Local mode binds `127.0.0.1` by default and refuses `0.0.0.0` without auth unless
`AGENTOS_PUBLIC_UNAUTHENTICATED_I_UNDERSTAND_THE_RISK=true` is set (see
[Open WebUI's `WEBUI_AUTH=False` warning](https://docs.openwebui.com/reference/env-configuration/):
single-user mode only works on a fresh install and is an open door on a public URL).

The public demo's guest mode is browse-only: it lets visitors look around
without an account. Full use without an account is what local mode is for.
Guest mode, the demo workspace, and the whole deployment config (env /
`agentos.yaml` / Admin Settings, first-run setup) are documented in
[GUEST_MODE.md](GUEST_MODE.md).

The MCP server at `/mcp` and the MCP gateway under `/api/v1/mcp/*` are
documented in [MCP.md](MCP.md).

## Infrastructure as Code (YAML)

Agents, workflows, prompts, and tools can be exported and imported as YAML
manifests per workspace. These routes are internal same-origin
frontend transport (session auth only, no API keys, no cross-origin);
the same export/import is available to external clients over
GraphQL with an API key:

- `GET /api/v1/workspaces/{workspace_id}/iac/export`: YAML manifest
- `GET /api/v1/workspaces/{workspace_id}/iac/export/json`: same, as JSON
- `POST /api/v1/workspaces/{workspace_id}/iac/import/yaml`: import a YAML manifest
- `POST /api/v1/workspaces/{workspace_id}/iac/import`: import as JSON

See [ARCHITECTURE](../ARCHITECTURE.md) for the data model behind the manifests.

## API reference

REST (`/api/v1/*`) is internal only: same-origin frontend session
or guest demo, API keys and cross-origin requests refused 403. The
external surfaces are GraphQL (`/graphql`, [GRAPHQL.md](GRAPHQL.md))
and MCP (`/mcp`, [MCP.md](MCP.md)), both with an API key. For local
development only, run the backend with `DEBUG=true` and open the
interactive docs (Swagger UI) at `http://localhost:8000/docs` (or
`/admin`, which redirects there). The full route map is in
[ARCHITECTURE](../ARCHITECTURE.md#-api-route-map).

## Workflows and the canvas

- The canvas editor: node types, edges, triggers, templates, test runs, cost and state:
  [canvas.md](canvas.md). The same content ships in the app as the "How this works" tab in the
  canvas inspector.
