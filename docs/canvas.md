# Canvas

The canvas is the workflow editor. A workflow is a DAG: nodes run in topological order, left
to right. There is no separate steps editor anymore; the canvas is the only editor.

## Draft, review, publish

Canvas edits never change the live workflow directly. They autosave (2s after the last
change) to a server-side draft: nodes, edges, trigger settings, template applies and pinned
outputs all land there. Runs, triggers and Run / Test keep using the live version, and
reopening the canvas resumes the draft where you left it.

**Review & publish** shows the diff against live first, node by node and edge by edge, plus
any other drafted fields. Publishing from that panel applies the draft to live in one step
(the same validation a direct edit gets runs then; an invalid draft stays put to fix).
**Discard draft** deletes the draft and puts the live DAG back on the canvas; live was never
touched. A draft started on the workflow detail page (name, description) and canvas edits
merge into one draft, so publishing applies both.

## Node types

| Node | What it does |
| --- | --- |
| Agent | Runs an agent. Pick one in the inspector, or name it and the run resolves it by name. The model, memory and tool chips under the node are config slots, not graph nodes. Router mode returns one scenario label and the run follows the edge carrying it. |
| Orchestrator | Runs an orchestrator. Members must be agents. |
| Team | Runs an agent team. |
| Sub-workflow | Runs another workflow. Call depth is capped at 3 across orchestrators and sub-workflows. |
| Condition (IF) | True/false outputs from an expression over upstream outputs. |
| Switch | Routes to the first case whose expression matches, or the default edge. |
| Merge | Combines branch outputs: append, zip, or join on a key. |
| Loop | Runs its body once per item. |
| Tool | Calls a tool. Tool nodes that write need approval when the agent node gates them. |
| Prompt | Renders a saved prompt (pinned at run start) or an inline prompt. |
| Transform | Sets fields from templates. The only writer of flow state and workflow static state. |
| Deliver | Slack, email, webhook, artifact, or reply. |
| Approval | Parks the run until a human approves or rejects it. |
| Guardrail | Caps cost/tokens for the run, or blocks PII. |
| Wait | Pauses the run for up to 3600 seconds, or until an ISO time. |

## Edges

Connect an output dot to an input dot. A condition node has `true`/`false` outputs; a switch
has one output per case label plus `default`. A node on a branch that was not taken is skipped,
not failed. Positions never affect validation or execution; nodes without one get a layered
auto-layout position on first open.

Templates read upstream outputs as `{{node_id.field}}` (for example `{{research.response}}`)
and the trigger input as `{{trigger.field}}`. On form runs the fields arrive under
`{{trigger.form.<field>}}`; on webhook runs the posted body arrives as `{{trigger.<field>}}`.

## Triggers

A workflow has one trigger: manual, webhook, form, or schedule. The trigger badge on the
canvas shows which, with the URL or curl next to it. Webhook URLs have separate test and
production paths: the test URL fires a test execution and works for drafts too. Form triggers
have a hosted public form page. Schedules run while the service is online, checked every 60s.

## Templates

The Templates button in the top bar starts a workflow from a built-in template:

- **Manager intake**: a form request read by an agent, managers to one Slack channel, everyone
  else to another.
- **Research and write**: research, orchestrator draft, human approval, delivery.
- **Support triage**: a webhook ticket triaged by an agent and routed by topic.

A template is a starting DAG, not a finished workflow: bind your agents, swap the placeholder
Slack URLs for real ones, then review and publish. Applying a template replaces the canvas
(undo brings it back) and puts the template's trigger in the draft when it needs another one.

## Test runs

Run / Test executes the workflow for real with test input. Deliveries are stubbed on test runs:
Slack, email and webhooks never fire for real unless you confirm delivery for that run. A test
run may start from a draft workflow; a live run needs it active. Run / Test runs the live
(published) version, not an unpublished canvas draft: publish first to test new nodes.

A failed run can be debugged from the banner: fix the node, re-run it, and the run replays
upstream outputs instead of repeating side effects. Pin a node's output in the inspector to
reuse it on later test runs. A single node can be re-run from a finished execution; only that
node onward runs.

## Cost

Every model call is billed to the run and shown per node, live, as it finishes. The totals on
the canvas, the execution trace, Dashboard and Telemetry all read the same ledger, so they agree
for the same run id. A run that hits the workspace budget hard limit stops at the node where the
call was refused.

## State between nodes

Each node's output is stored under its node id. Flow-state keys a workflow wants to keep
across nodes are declared on the workflow (`dag_definition.state_keys`, a list of
`{key, type}`); a Transform node may update a declared key, never invent a new one, and
downstream templates read it as `{{state.key}}`. A template referencing an undeclared state key
is a validation warning on the canvas.

Workflow static state is one small durable key-value store per workflow (100 keys, values under
4 KB each), readable in templates as `{{static.key}}` and writable only by a Transform node
with `write_static` on. It survives across executions; a write is visible to later nodes in the
same run and to later runs.
