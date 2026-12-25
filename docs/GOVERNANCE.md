# Governance: MCP firewall, policy simulator, cost truth, interop, incident mode, identity

Batch 10 (v0.4.51) shipped the core slices of issues #409 to #414.
The panel lives on the Budget page (workspace view) and on the agent
Publish tab (agent view). GraphQL is the external surface, REST under
`/api/v1/workspaces/{id}/governance` is the internal twin.

## MCP firewall (#409)

On connect and refresh, each MCP tool is pinned by a hash of name,
description, and JSON schema. If a server changes a tool after that,
the tool is marked changed, runs using it are blocked with the diff
shown, and an admin re-approves the new version from the panel or
the `reapproveMcpTool` mutation. Guests cannot re-approve: the route
needs workspace admin.

Per-tool argument policy (allowlist, numeric range, regex) is set
with `PUT .../governance/mcp-servers/{server}/tools/{tool}/arg-policy`
and rejects before any approval card is created. Pin, change,
re-approve, and reject all write audit entries. The approval
fingerprint still applies on top.

## Policy simulator (#410)

`simulatePolicy` replays decisions over the last N runs with a
candidate policy (budget cap for the replayed window, approval mode,
tool allow/deny lists). No model or tool calls happen. The report
gives would-block, would-approve, and would-park counts, money that
would have been saved, per-agent splits, and the runs that flip,
linked to their trace. `promotePolicy` applies the policy with a
version note (budget cap to workspace budget, approval mode and tool
lists to agent guardrails, enforced before approval parking).
`rollbackPolicy` restores the previous version.

## Cost truth (#411)

Cache read, cache write, and reasoning tokens price at their own
rates where the provider reports them (OpenAI cached/reasoning
details, Anthropic cache buckets, Google cached/thoughts tokens).
Costs keep sub-cent precision and the UI never rounds a real cost
to $0.00.

`reconcileCosts` compares our settled ledger for a day and model
against a provider total. Supply the total from the provider bill
for the manual path. Without one, a provider with no usage API
AgentOS can read reports unknown, never zero. Variance over the
threshold (default 5 percent) flags. Runs costing far above their
agent p90 (3x, 5 or more runs) are flagged in the trace and on the
Budget page.

## Interop (#412)

Shipped in this batch: an A2A-shaped agent card per agent
(`agentCard`), delegated tasks with an API key through
`delegateA2aTask` under the same budget and approval gate as UI
runs, polling with `a2aTask`, and OTel GenAI trace ingest with
`ingestExternalTrace` (API-key scoped, spans land as an external run
in the same trace view, marked external).

Importing an external agent by card URL shipped in batch 11:
paste a card URL (or a bare origin, the
`/.well-known/agent-card.json` path is added) in the governance
panel, the card is fetched through the SSRF guard, both the 1.0
`supportedInterfaces` shape and the legacy top-level `url` shape
are accepted, and a draft agent is created with the card's skills
in its config. Importing the same card again returns the existing
draft. Nothing runs until a person reviews and activates it.

Not shipped, stated plainly: AG-UI event streaming. External
access stays GraphQL and MCP only. A2A is Apache-2.0 and AG-UI is
MIT; the shapes here are implemented from the public specs, no
code was copied.

## Incident mode (#413)

Kill switch per agent, tool, connector, or API key
(`killTarget`, admin). It takes effect on the next call and parked
approvals for the target expire instead of running. Quarantine
state shows who killed it and when, with one-click restore.
`evidencePack` exports agent inventory, policy versions, approvals,
the audit slice, and run traces for a date range, secrets redacted,
with a SHA-256 checksum. The pack is labelled records, not legal
advice.

## Per-agent identity (#414)

Each run mints a short-lived signed identity for the agent, audience
bound to the tool surface, scopes attenuated from the starter and
never wider. The delegation chain (user, agent, tool) is recorded
on the run trace, each step attenuating. Revoking an identity
(`revokeAgentIdentity`, admin) makes the next call fail and writes
an audit entry. The agent page shows identity, scopes, expiry, and
last used. The token value itself is never returned by the API,
shown in the UI, logged, or exported; only metadata is.
