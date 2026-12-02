# Seeding real content

AgentOS used to boot empty: Gallery, public tools and public prompts all
returned empty lists, and one legacy public tool 500d `/tools/public`
for everyone. This page covers what now seeds real content, and what
still needs a human.

## One-click demo workspace

`POST /api/v1/demo/seed` (signed in) creates a Demo Workspace with:

- 4 agents: Support Hero, Brief Writer, Research Analyst, Code Reviewer.
  Research Analyst and Code Reviewer run on the AgentRouter DeepSeek
  model (`agentrouter` / `deepseek/deepseek-v4-flash`), so they work with
  the provider the live app configures from the `AGENTROUTER_API_KEY`
  env var. No key is stored or hardcoded in the seed.
- Support Hero and Research Analyst are activated and published, so the
  public Gallery lists them.
- 3 workflows: Support Triage, Research Brief, Weekly Digest. The
  Support Triage workflow ends in a Slack Notify node with no webhook
  URL configured, so that node fails by design; the other two are
  agent-only and can run once a provider is configured.
- 3 workspace prompts, 3 workspace tools, conversation memory.
- 1 evaluation suite (Support Hero quality, 4 cases), 1 A/B test
  (support reply tone, warm vs concise, left in draft), a $25/month
  budget, and a YAML IaC export artifact of the workspace.

The seeder is idempotent: calling it twice returns the same workspace.

## Public content (guests, no sign-in)

`backend/app/services/demo_service.py` holds `PUBLIC_TOOLS` and
`PUBLIC_PROMPTS`: Web Search, Calculator, Current Date and Time, plus
Support Reply, Meeting Notes to Actions, and Explain Like I Am Five.
They are created with `workspace_id=None` through the normal services,
so every row validates as `ToolResponse` / `PromptResponse`.

- Seeded automatically by the demo seeder above.
- Or seeded by an operator on a fresh deploy, before anyone signs in:
  `python scripts/seed_public_content.py` (needs Firebase credentials
  in the environment, see `backend/.env.example`). Idempotent.

### Guest demo workspace

The guest-facing demo is one canonical public workspace (`is_demo: true`,
owner `demo-owner`), seeded from the same seed as above — see
[docs/GUEST_MODE.md](GUEST_MODE.md). First guest visit auto-seeds it
server-side (`GET /demo/workspace`); it resets hourly and via
`POST /demo/reset` (superuser only). Guests read it through the real
`guest` role, never through a fake frontend simulation. To seed it
manually from the command line, use the signed-in flow
(`POST /demo/seed` with a token) or run the public seeder above.

## Repairing the legacy public tool

One stored public tool predates the strict schema: non-UUID id, missing
source/version/updated_at. The list endpoints now skip rows that fail
validation and log them, so one bad row can never 500 a list again.
To fix the stored doc itself:

```
python scripts/repair_public_tools.py            # dry run, prints report
python scripts/repair_public_tools.py --apply    # writes the fixes
```

Unrepairable rows (no usable name) are deactivated, never deleted.

## Runtime Firebase config (Google sign-in)

The frontend used to read `VITE_FIREBASE_*` from build args, so a
Heroku deploy with no build args baked empty values into the bundle
and Google sign-in never worked. Now the backend serves the public
web values at `GET /config.js` as `window.__AGENTOS_ENV__`, read from
the runtime environment on every request. Set the `VITE_FIREBASE_*`
vars on the host (Heroku config vars) and redeploy; no rebuild with
secrets is needed. Only public client values are served, never
`SECRET_KEY`, `ENCRYPTION_KEY`, API keys or service-account JSON.

## What is deliberately NOT seeded

- Secrets: there is no safe placeholder value to seed. Add your own
  under Secrets in the workspace.
- Evaluation runs: a run score without running the agent would be fake.
  Run the seeded suite from Evaluations once a provider is configured.
- Live Firestore data: seeding the deployed database needs an
  authenticated operator. Sign in on the live app and call
  `POST /api/v1/demo/seed`, or run the scripts above with Firebase
  credentials from a machine you trust. Never paste credentials in chat.
