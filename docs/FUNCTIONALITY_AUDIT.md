# AgentOS Functionality Audit

> Historical audit. This file records the state on 2026-12-02 against
> main `0c412944`. Several findings below are fixed since: the guest demo
> workspace with capped guest chat, the Teams page and sidebar entry, the
> Workflows nav item, the canvas as the workflow editor, schedules for
> agents and teams, and public-content seeding. Do not treat it as the
> current state of the app.

Audited 2026-12-02 against main `0c412944` and a then-live deployment.
Method: read the
backend routers, services and frontend pages in the repo, probed the live
public endpoints with curl, and ran the repo test suites. Nothing here is
claimed from memory alone; every "broken" row names the file and the live
result. Signed-in flows could not be exercised end to end from here (no
AgentOS login was available to this audit), so rows that need a signed-in
user are marked "code-verified" rather than "live-verified".

Status words used below:

- **working**: code is complete and the path is exercised by tests or live
  probing.
- **partial**: the feature exists and the core path works, but a named part
  is missing, misleading or never fed.
- **broken**: the feature fails on the live app or in its main path.
- **empty**: the feature works but there is no data in it on the live app,
  so it reads as broken to a visitor.

## Summary

| Area | Status | One line |
|---|---|---|
| Agents (CRUD, templates, publish, execute) | working | Real LLM tool loop via the MCP gateway; tests pass |
| Workflows (DAG, manual + webhook trigger) | partial | DAG execution is real; demo DAG ends in a node that fails by design |
| Tools (CRUD, public list, execute) | broken on live | `/api/v1/tools/public` returns 500 (one bad Firestore row) |
| Prompts (CRUD, versions, render) | working | Render + rollback work; public list is empty on live |
| Memory (store, search, consolidate) | partial | Works, but "consolidate" only prunes, it does not summarise |
| Secrets (Fernet-encrypted CRUD) | working | Values never returned; Admin+ only |
| Artifacts (CRUD) | working | Plain CRUD; no preview/render path |
| Gallery (list, get, clone) | empty | Works, but nothing is published on live, so it shows "No agents published yet" |
| Telemetry (events, stats, audit logs) | partial | API is complete, but nothing records events automatically, so counts stay 0 |
| Execution Graphs (nodes from runs) | working | Nodes are written by the execution engine during runs |
| Evaluations (suites, runs, judge, regression) | working | Real execute path with LLM judge + heuristic fallback |
| A/B Testing (tests, variants, results) | partial | Results ledger only; starting a test routes no traffic |
| IaC (export YAML/JSON, import YAML) | working | Export/import round-trips; import assigns new ids |
| Providers / BYOK (~50 providers, seed from env) | partial | Seed exists but live shows `configured_providers: 0`; stale default URL on main |
| API Keys (`agos_*`, for /mcp) | working | Hash + prefix stored, full key shown once |
| Budget (settings + hard-limit enforcement) | working | Hard limit blocks LLM calls in `mcp_service.py` |
| Webhooks (inbound token trigger) | working | Token per workflow, 202 + background execution |
| Webhook Debugger (logs, test, retry) | working | Test and retry re-send and log |
| Dashboard (aggregate stats) | partial | Real counts; guest view shows the landing hero, not stats |
| Chat / MCP Gateway (chat, stream, models, costs) | partial | Chat + stream work; chat is disabled with no provider configured |
| Workspaces / RBAC (CRUD, members, invites) | working | Roles VIEWER < MEMBER < ADMIN < OWNER enforced in `deps.py` |
| Users / GDPR (profile, export, delete) | working | Export JSON + delete-my-data implemented in `account_service.py` |
| Auth (Firebase, Google, email/password) | partial | Works, but Google sign-in was broken on the hosted build (no Firebase config in the built bundle) |
| Demo workspace (`POST /demo/seed`) | broken for guests | Works signed in; the "Load demo workspace" button fails silently for guests |
| Team (invites API) | partial | API complete; no sidebar entry, only reachable via WorkspaceDetail Members tab |

## Not working (broken on live, with evidence)

### 1. `/api/v1/tools/public` returns 500

- Evidence: `curl <your-deployment>/api/v1/tools/public`
  returns `500 Internal Server Error` (checked 2026-12-02; it was already
  500 in the Dec 1-2 testing round). Cause: `backend/app/api/tools.py`
  `list_public_tools` does `[ToolResponse.model_validate(t) for t in tools]`,
  so one legacy Firestore doc with a non-UUID id and missing
  `source`/`version`/`updated_at` fails validation and takes down the whole
  list.
- Impact: the Tools page public list is unusable, and the failure is silent
  in the UI (guests only see the workspace gate, so it looks like nothing
  is wrong until a workspace exists).
- Fix status: fixed in open PR #49 (validation-skip + repair script), not
  merged, so still broken on live. Not re-fixed here to avoid duplicating
  that PR.

### 2. "Load demo workspace" is a dead button for guests

- Evidence: `POST /api/v1/demo/seed` requires `get_current_active_user`
  (`backend/app/api/demo.py`), so a guest gets 401. The frontend
  mutations in `frontend/src/pages/Workspaces.tsx` and
  `frontend/src/pages/Dashboard.tsx` have no `onError` handler, so the
  button spins, stops, and nothing happens: no message, no redirect, no
  navigation. The browser test on 2026-12-02 confirmed it: clicked, waited,
  still "0 workspaces / No workspaces yet".
- Impact: this is the main guest dead end. Combined with the workspace
  gate on 8 pages, a guest has no way to see a working workspace at all.
- Fix status: fixed in this PR. Both mutations now show an error toast,
  and a 401 sends the guest to `/login` with the reason ("Sign in to load
  the demo workspace"). The backend stays auth-required on purpose: opening
  unauthenticated writes on a public demo would let anyone create
  workspaces and spend the operator's provider keys. The guest-mode plan
  covers a real guest demo separately (seeded read-only demo workspace).
- Overlap note: `Workspaces.tsx` and `Dashboard.tsx` are also touched by
  open PR #45 and by the guest-fix work in flight. This fix is two small
  `onError` hunks; it rebases cleanly if either lands first.

### 3. Duplicate Secrets route lets guests reach the scoped Secrets page

- Evidence: `frontend/src/App.tsx:89` defines
  `/workspaces/:workspaceId/secrets` inside the plain `ProtectedRoute`
  group, and `:111` defines the same path inside `RequireAuth`. React
  Router matches the first one, so the unguarded copy wins and a guest
  reaches the Secrets page without being redirected to `/login`. The API
  behind it still requires auth, so no secret data leaks, but the page
  itself renders for guests, which contradicts the login wall everywhere
  else.
- Fix status: fixed in this PR by deleting the unguarded copy at line 89.
  Also fixed in open PR #45 (unmerged); noted here so the merge order is
  explicit.

### 4. Google sign-in was broken on the hosted build

- Evidence: the Dockerfile builds the frontend with empty Firebase
  build-arg defaults and the container config passes no build args, so the shipped
  JS bundle contains no Firebase web config. The `VITE_FIREBASE_*` values
  are set as host env vars, but they never reach the bundle. The
  login page shows Google sign-in, but it cannot work.
- Fix status: fixed in open PR #49 (runtime `/config.js` serving the
  values from env), not merged. Not re-fixed here. After it merges, one
  console step remains for Azhar: add the deployment's OAuth redirect URI in
  Google Cloud Console, or Google returns `redirect_uri_mismatch`.

### 5. Provider seed does not visibly work on live

- Evidence: `GET /api/v1/dashboard/stats` on live returns
  `configured_providers: 0`, `model_count: 0`, even though
  `AGENTROUTER_API_KEY` is set as a host env var. The seed in
  `backend/app/main.py` (`_seed_agentrouter_sync`) runs at startup through
  `FirestoreDB()` and is skipped silently when Firestore is unreachable
  (it only prints "seed skipped"). It also carried a stale default
  base URL on main at the time (since removed). Consequence: in-app chat is impossible on live ("Configure a
  provider first"), even though a direct call to AgentRouter with the same
  key answers.
- Fix status: the stale default is fixed in open PR #49. The
  "seed silently skipped" part is not fixed anywhere yet: the seed should
  log at warning level with the reason, and the dashboard should surface
  "provider seed failed" instead of a silent 0. Left as a follow-up in
  this report rather than a half fix here, because it needs a redeploy to
  verify and the deploy job is owned elsewhere.

## Used less (low value, duplicate, or nobody would use them as built)

These are not deleted. Each one is either wired into a use case, given a
clearer place in the UI, or marked here with the reason it is low value.

### A/B Testing: a results ledger, not an experiment runner

- Evidence: `backend/app/api/ab_testing.py` has create/start/stop/results,
  but `start_test` only flips a status. Nothing assigns traffic between
  variants and nothing routes a request to variant A or B. Results only
  appear if someone records them by hand
  (`POST /workspaces/{id}/ab-tests/{test_id}/results`).
- Verdict: keep, but do not present it as running experiments. It is
  useful as a manual comparison log for prompt variants (see UC6 note),
  and it becomes real only when a router is added. Marked as
  "candidate for a traffic router, or for demotion to a comparison log"
  in the UI copy, not silently removed.

### Telemetry: a complete API that nobody feeds

- Evidence: `backend/app/api/telemetry.py` and `telemetry_service.py`
  are complete (events, stats, audit logs), and the dashboard counts
  telemetry events from the `telemetry_events` collection. But no code
  path calls `create_event`: the execution engine, the MCP gateway and
  the workflow runner never record anything. The Telemetry page and the
  dashboard telemetry counts are therefore always empty in practice.
- Verdict: keep, and fix the feeding, not the page. This PR wires the
  execution engine to record an event on every agent and workflow
  execution (success and failure, with tokens, cost and duration), so
  the page becomes real data instead of an empty table. See "Fixed in
  this PR" below.

### Team invites: complete API, hidden from the UI

- Evidence: `backend/app/api/team.py` has invites (list, create, cancel,
  accept) and member-role lookup. There is no Team entry in the sidebar
  (`frontend/src/components/Sidebar.tsx`); invites are only reachable
  through the Members tab of WorkspaceDetail.
- Verdict: keep. Low discoverability is the problem, not the feature.
  No code change in this PR; the audit recommends a sidebar link under
  Workspaces or a Members entry, as a one-line follow-up.

### Memory "consolidate": the name promises more than it does

- Evidence: `POST /workspaces/{id}/memory/consolidate` calls
  `consolidate_session_memory`, whose docstring says "Delete the oldest
  entries once a session exceeds max_entries". It prunes; it does not
  summarise or compress anything. The endpoint docstring already says
  "Trims old entries", so the code is honest, but the name "consolidate"
  reads as LLM summarisation to a user.
- Verdict: keep the behaviour, fix the naming in docs (this file and
  UC2). A rename to "prune" is a follow-up, not done here, because it
  would change the public API path.

### Two provider surfaces that look like one

- Evidence: the Providers page uses `/mcp/providers` (from
  `backend/app/api/provider_configs.py`, whose router prefix is
  `/mcp/providers`), while chat/models/costs live in
  `backend/app/api/mcp.py`. They are complementary, not duplicates, but
  the split across two files with overlapping names is confusing to a
  contributor. No user-facing problem; noted for maintainers only.

### Execution Graphs vs Telemetry vs Dashboard stats

- Evidence: three observe surfaces. Graphs is fed (the execution engine
  writes graph nodes on every run), Telemetry was not fed until this PR,
  and Dashboard stats aggregate counts. They overlap in purpose but not
  in data, so none is deleted. Once telemetry is fed, the three read as
  one story (run -> graph -> events -> stats) instead of three empty
  pages.

## Partially working (named gaps, not failures)

- **Workflows**: DAG execution, topological order, approval gates and
  webhook triggers are real. Gap: the demo DAG's Slack node has no webhook
  URL, so it fails by design (UC1). Also, workflow creation in the UI has
  no steps editor and success does not navigate; fixed in open PR #45.
- **Agent creation**: the create form hardcodes `model_name: 'gpt-4o'`
  (`frontend/src/pages/Agents.tsx:42`) with no provider/model picker.
  Fixed in open PR #45.
- **Dashboard for guests**: shows the landing hero instead of stats.
  By design for guests, but it reads as a broken dashboard. The
  guest-mode plan covers showing demo workspace stats instead.
- **Artifacts**: CRUD works, but the empty state ("No artifacts yet")
  has no call to action. The IaC export registers an artifact, which
  gives the page its first real content once a workspace is exported.
- **Chat**: ChatInterface works in Agents and MCP Gateway, but with no
  provider configured the input is disabled with "Configure a provider
  first to start chatting" and no link to Providers. Open PR #45 adds
  the link.
- **Smoke test coverage**: `scripts/smoke_live.py` only probed health,
  templates, marketplace, models and gallery. It never probed
  `/api/v1/tools/public` or `/api/v1/prompts/public`, which is how the
  tools 500 shipped undetected. Fixed in this PR (see below).

## Fixed in this PR

1. **Telemetry is now fed by real runs.** `run_agent_execution` and
   `run_workflow_execution` in `backend/app/services/execution_engine.py`
   record a telemetry event on completion and on failure (event names
   `agent_execution_completed` / `agent_execution_failed` /
   `workflow_execution_completed` / `workflow_execution_failed`, with
   agent/workflow id, provider, model, tokens, cost and duration in
   attributes). Recording is wrapped so a telemetry failure can never
   fail an execution. Tests in
   `backend/tests/test_telemetry_auto_record.py` cover success, failure
   and workflow completion using the existing fake-gateway pattern.
2. **Demo button fails loudly instead of silently.**
   `frontend/src/pages/Workspaces.tsx` and
   `frontend/src/pages/Dashboard.tsx`: the demo-seed mutations now have
   `onError` handlers that show an error toast, and a 401 redirects to
   `/login` with the reason. A frontend test covers the 401 path.
3. **Duplicate Secrets route removed.** The unguarded
   `/workspaces/:workspaceId/secrets` route in `frontend/src/App.tsx`
   is deleted; the `RequireAuth` copy is the only one left.
4. **Smoke test now covers the public endpoints that 500'd.**
   `scripts/smoke_live.py` now also probes `/api/v1/tools/public`,
   `/api/v1/prompts/public` and `/api/v1/gallery/` (in addition to the
   existing checks), so a repeat of the tools 500 fails the smoke test
   instead of shipping silently.
5. **Use cases + this audit.** `docs/USE_CASES.md` (6 runnable scenarios)
   and this file. No fake data was seeded: telemetry events, eval runs
   and A/B results are only recorded when a real run happens.

## Not fixed here (owned elsewhere or needs Azhar)

- `/api/v1/tools/public` 500: fixed in PR #49, needs merge + redeploy.
- Google sign-in bundle config: fixed in PR #49, needs merge + redeploy
  + the OAuth redirect URI console step (Azhar only).
- Provider seed silent skip: needs a redeploy + a log check; see item 5
  under "Not working".
- A/B traffic routing, scheduled workflow triggers, guest chat, and
  session-only BYOK: no comparator-grade design exists in the repo yet;
  the guest-mode and dynamic-config plans cover them.
- E2E was red on main (Playwright) when this audit was written; fixed
  later by PR #55 (runs in local mode) and green on main since. The repo
  test suite below is backend pytest + frontend vitest only.

## Test results (this branch)

- Backend pytest: run locally on this branch, exact counts in the PR
  body. Baseline on main `0c412944` was 358 passed, 1 failed
  (`test_hung_warmup_does_not_block_startup`, a timing flake that also
  fails on main).
- Frontend: `tsc --noEmit`, `vite build`, vitest. Exact counts in the PR
  body. Baseline on main was 119 passed.
- E2E (Playwright): not run, not claimed green here. Fixed by PR #55
  and green on main since.
