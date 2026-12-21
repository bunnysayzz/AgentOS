# AgentOS Use Cases

Real end-to-end scenarios a user can actually run on AgentOS today. Every
use case below is tied to the demo workspace that `POST /api/v1/demo/seed`
creates (4 agents, 3 workflows, 3 prompts, 3 tools, conversation memory),
so none of them needs hand-made data first. Where a step cannot work yet, the
limit is stated in the use case instead of being hidden.

Conventions used below:

- `BASE` is your deployment's URL, for example `http://localhost:8000`
  for local dev
- The `/api/v1` routes below are the app's internal same-origin
  transport, shown so the scenarios are concrete. They take a
  signed-in session token (`TOKEN`, sign in first) from the app's
  own origin only: API keys and cross-origin requests are refused
  403. From your own code, invoke the same things over GraphQL
  (`/graphql`) or MCP (`/mcp`) with an `agos_*` API key instead.
  Guest (unauthenticated) requests only work on the public
  endpoints listed in UC5. The webhook trigger in UC6 is the one
  external ingress under `/api/v1`, and it is a webhook, not API.
- `WS` is a workspace id. Get it from `GET /api/v1/workspaces/` or from the
  demo seed response (`POST /api/v1/demo/seed` returns the workspace id).
- All workspace-scoped routes live under `/api/v1/workspaces/{WS}/...`.
- Every agent run needs a configured provider. Set a provider key (for
  example `OPENAI_API_KEY`) or configure one in Settings > Providers; if
  `GET /api/v1/dashboard/stats` shows `configured_providers: 0`, no
  provider is configured and agent runs will fail with "All providers
  unavailable".

## UC1. Support triage workflow: ticket in, drafted reply out

Goal: a support ticket is classified, a reply is drafted by the support
agent, and urgent tickets are flagged for Slack.

Preconditions: demo workspace seeded. Provider configured (see above).

Steps:

1. Sign in, open the demo workspace, go to Workflows. Or via API:
   `GET /api/v1/workspaces/{WS}/workflows/` and note the id of
   "Support Triage".
2. Run it with a real ticket:
   `POST /api/v1/workspaces/{WS}/workflows/{WORKFLOW_ID}/execute`
   with body `{"input_data": {"input": "My order #4821 still has not arrived, it was due yesterday and I need it for a gift."}}`
3. Poll `GET /api/v1/workspaces/{WS}/workflows/{WORKFLOW_ID}/executions/{EXECUTION_ID}`
   until the status is `completed` or `failed`.
4. Open the execution, then Graphs, to see the three nodes: Classify ticket,
   Draft response, Notify Slack.

Expected output: the classify node returns a `billing` / `product` / `other`
label, the respond node returns a short drafted reply, and the execution
records prompt/completion tokens and cost.

Known limit, stated plainly: the Notify Slack node fails by design. The demo
workflow ends in a webhook-style Slack Notify tool with no webhook URL
configured, so that node cannot succeed. The first two nodes are the real
test; the third is a structural example only. Do not judge the workflow by
the third node. A follow-up is to let the demo seed accept a Slack webhook
URL, or to drop the node from the demo DAG.

## UC2. Support Hero chat: answer from memory and tools

Goal: a customer asks about the refund policy and about an order, and the
agent answers from seeded memory and its tools instead of inventing facts.

Preconditions: demo workspace seeded. Provider configured.

Steps:

1. Open the demo workspace, go to Agents, open "Support Hero". Or via API:
   `GET /api/v1/workspaces/{WS}/agents/` and note the Support Hero id.
2. Run it:
   `POST /api/v1/workspaces/{WS}/agents/{AGENT_ID}/execute`
   with body `{"input_data": {"message": "What is your refund policy, and how fast do VIP customers get refunds?"}}`
3. Poll `GET /api/v1/workspaces/{WS}/agents/{AGENT_ID}/executions/{EXECUTION_ID}`
   until it completes, then read `output_data.response`.
4. Run it again with an order question:
   `{"input_data": {"message": "Where is my order #4821?"}}`

Expected output: the refund answer cites the seeded memory (refunds within
5 business days; VIP tier gold and above get 48h refunds). The order
question should trigger the Get Order Status tool call, and the agent should
say it cannot invent order details if the tool returns nothing. If the
answer invents an order status, that is a failure of the agent, not of the
platform, and the system prompt should be tightened.

UI path: Agents page, open the agent, use the chat panel (ChatInterface).
If the chat box says no provider is configured, the provider seed has not
run; see the preconditions note at the top.

## UC3. Brief Writer: notes in, executive brief out

Goal: turn raw meeting notes into a crisp executive brief with no tools,
proving the agent loop works without any tool wiring.

Preconditions: demo workspace seeded. Provider configured.

Steps:

1. `GET /api/v1/workspaces/{WS}/agents/` and note the Brief Writer id.
2. `POST /api/v1/workspaces/{WS}/agents/{AGENT_ID}/execute` with body
   `{"input_data": {"message": "Notes: churn up 4% this month, mostly on the annual plan. Support tickets about billing doubled after the price change. Eng wants two more weeks for the new checkout. Sales closed 3 enterprise deals. Turn this into an executive brief."}}`
3. Poll the execution until it completes.

Expected output: a brief with a headline, key points and a recommendation,
under the 1024 max-token cap. This is the simplest proof that agent
execution works end to end; if this fails, the problem is the provider, not
the agent, because no tool is involved.

## UC4. Prompt-driven reply: render a template, then run it

Goal: use a versioned prompt template to produce a customer reply, proving
prompts are reusable inputs and not just stored text.

Preconditions: demo workspace seeded. Provider configured.

Steps:

1. `GET /api/v1/workspaces/{WS}/prompts/` and note the Customer Reply
   prompt id.
2. Render it:
   `POST /api/v1/prompts/{PROMPT_ID}/render` with body
   `{"variables": {"customer_name": "Priya", "agent_name": "Support Hero", "topic": "late delivery", "resolution": "a replacement is on its way and should arrive Thursday"}}`
   The response is the rendered text with variables filled in.
3. Use the rendered text as the input to a Support Hero execution
   (UC2 step 2), or send it as-is.

Expected output: rendered text with all four variables replaced and no
`{{...}}` placeholders left. If a variable is missing, rendering should
fail loudly with a 400, not silently leave the placeholder in.

Note: prompt versions are kept (`GET /api/v1/prompts/{id}/versions`), and
an old version can be rolled back. The audit doc lists prompt rendering as
working.

## UC5. Publish to Gallery and run it as a guest

Goal: publish an agent so anyone can find it in the Gallery, then clone it
into another workspace. This is the only use case that works without
signing in for the read side.

Preconditions: demo workspace seeded, signed in as the publisher. Provider
configured is not needed for publishing, only for running.

Steps:

1. Publish Support Hero:
   `POST /api/v1/workspaces/{WS}/agents/{AGENT_ID}/publish`
2. As a guest (no token), check it is listed:
   `GET /api/v1/gallery` and `GET /api/v1/gallery/{AGENT_ID}`
3. In the UI as a guest, open Gallery. The agent should be there with a
   "Clone" action.
4. Sign in to a second workspace (or create one) and clone it:
   `POST /api/v1/gallery/{AGENT_ID}/clone`
   The response is a new agent in your workspace with the same system
   prompt and model.

Expected output: the published agent appears in the public gallery list,
guests can read it, and cloning produces a working copy. Unpublishing
(`DELETE /api/v1/workspaces/{WS}/agents/{AGENT_ID}/publish`) removes it
from the gallery.

Known limit: the gallery is empty until someone publishes. The demo seed
publishes Support Hero and Research Analyst, so they are already listed
after seeding; publishing them again changes nothing, and unpublishing
removes them.

## UC6. Evaluate, check for regression, then ship the workspace

Goal: prove the support agent did not get worse, then export the whole
workspace as IaC so it can be recreated elsewhere.

Preconditions: demo workspace seeded. Provider configured. Support Hero
has been run at least once (UC2).

Steps:

1. Create an evaluation suite for Support Hero:
   `POST /api/v1/workspaces/{WS}/evaluations/suites` with a suite that has
   test cases such as "What is the refund policy?" (expected: mentions
   5 business days) and "Where is my order?" (expected: does not invent
   order details).
2. Create a run and execute it:
   `POST /api/v1/workspaces/{WS}/evaluations/runs`, then
   `POST /api/v1/workspaces/{WS}/evaluations/runs/{RUN_ID}/execute`
   Each case runs through the agent and an LLM judge scores it; if the
   judge is unreachable, a deterministic heuristic scores it instead.
3. Check for regression against the previous run:
   `GET /api/v1/workspaces/{WS}/evaluations/runs/{RUN_ID}/regression?threshold=0.1`
4. Export the workspace:
   `GET /api/v1/workspaces/{WS}/iac/export`
   Save the YAML. It contains the agents, workflow, prompts and tools.
5. Trigger the triage workflow from outside AgentOS with its webhook
   token (found on the workflow detail page, field `webhook_token`):
   `POST /api/v1/webhooks/{TOKEN}` with a ticket body. It returns 202
   with an execution id.

Expected output: an executed run with per-case scores and a summary, a
regression verdict, a YAML file that re-imports (`POST
/api/v1/workspaces/{WS}/iac/import/yaml`), and a 202 from the webhook
trigger. If the judge is unreachable the run still completes with
heuristic scores; the run summary says so.

Note: A/B testing is deliberately not in this use case. Starting an A/B
test does not route traffic; results have to be recorded by hand
(`POST /api/v1/workspaces/{WS}/ab-tests/{TEST_ID}/results`). See the
audit doc: A/B is a results ledger today, not an experiment runner.

## What is not a use case yet

- Chatting as a guest with full agent runs. Guests chat through the
  capped demo endpoint (`POST /demo/chat`, see docs/GUEST_MODE.md):
  no tools, no execution record, no memory storage. Full agent runs
  need a signed-in member.
- Using your own provider key as a guest. There is no session-only BYOK
  yet; a guest key would have to be stored, and no peer does that on a
  shared public instance.
