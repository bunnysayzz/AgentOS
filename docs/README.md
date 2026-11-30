# AgentOS Studio docs

Start here. The repo root [README](../README.md) is the overview;
[ARCHITECTURE](../ARCHITECTURE.md) is the full walkthrough of the API map,
data model, and auth flow.

## Install and run

- Local dev (shared mode, Firebase): [README: Quick start](../README.md#quick-start-local-dev)
- Local mode, no Firebase and no account: [README: Run locally with no Firebase / no account](../README.md#run-locally-with-no-firebase--no-account)
- Deploy on Render: [README: Deploy on Render](../README.md#deploy-on-render-one-service-one-url)
- Contributing, checks, and PR process: [CONTRIBUTING](../CONTRIBUTING.md)

## Auth modes

| Mode | How you sign in | Storage | Firebase needed? |
|---|---|---|---|
| Local (`LOCAL_MODE=1` or `AGENTOS_MODE=local`, frontend `VITE_LOCAL_MODE=1`) | None: you are automatically the local user (`local@agentos.local`, superuser) with a default `local` workspace | SQLite (default) | No |
| Shared (default) | Firebase Auth (email/password or Google Sign-In) | Cloud Firestore | Yes |

The public demo's guest mode is browse-only: it lets visitors look around
without an account. Full use without an account is what local mode is for.

## Infrastructure as Code (YAML)

Agents, workflows, prompts, and tools can be exported and imported as YAML
manifests per workspace:

- `GET /api/v1/workspaces/{workspace_id}/iac/export`: YAML manifest
- `GET /api/v1/workspaces/{workspace_id}/iac/export/json`: same, as JSON
- `POST /api/v1/workspaces/{workspace_id}/iac/import/yaml`: import a YAML manifest
- `POST /api/v1/workspaces/{workspace_id}/iac/import`: import as JSON

See [ARCHITECTURE](../ARCHITECTURE.md) for the data model behind the manifests.

## API reference

Run the backend and open the interactive docs (Swagger UI) at
`http://localhost:8000/docs` (or `/admin`, which redirects there). The full
route map is in [ARCHITECTURE](../ARCHITECTURE.md#-api-route-map).
