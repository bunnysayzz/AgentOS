# GraphQL in AgentOS

Short answer: `/graphql` is a second, additive read/write surface next
to REST. REST stays. Nothing is removed, and anything the list at the
bottom names stays on REST on purpose.

## Endpoint

One endpoint, `POST /graphql`, on the same origin as the app. Queries
may also travel over `GET` (`?query=...`), so cacheable reads work
like any GET. There is no subscription transport in v1: run streaming
stays on REST SSE.

GraphiQL is served only when `DEBUG` is true. In production the IDE
is off and introspection is blocked: an introspection query returns an
error, not the schema. The schema itself is the contract and lives in
`backend/tests/snapshots/schema.graphql`; the frontend generates its
typed client from that file (`graphql-codegen`, `frontend/codegen.ts`),
so a schema change breaks the frontend build instead of failing at
runtime.

## Auth

The same verifier and the same workspace checks as REST. Send one of:

- `Authorization: Bearer <jwt>` (a signed-in user session), or
- `X-API-Key: <key>` (an API key from Settings > API Keys), or
- `Authorization: Bearer <key>` (an API key also works as a Bearer token).

No token means the guest user: guests can resolve exactly three roots,
`demoWorkspace`, `galleryAgents`, and `publicPrompts`. Any other root
field errors `FORBIDDEN` for a guest. Every other query and mutation
takes a `workspaceId` and checks membership first, with the same role
rules as its REST twin (viewer 0, member 1, admin 2, owner 3;
superusers bypass). Secret values and API key secrets never appear in
the schema: `createApiKey` returns the secret once, in the mutation
payload, and never again.

## Errors

GraphQL returns HTTP 200 with an `errors` array. Each error carries
`extensions.code`, matching the REST status code one for one:

| code | REST equivalent |
| --- | --- |
| `UNAUTHENTICATED` | 401 |
| `FORBIDDEN` | 403 |
| `NOT_FOUND` | 404 |
| `BAD_USER_INPUT` | 400 / 422 |

## Example queries

Dashboard numbers in one query (this is what the Dashboard page
fetches; before GraphQL it took six REST calls):

```graphql
query DashboardStats($workspaceId: ID, $days: Int) {
  dashboardStats(workspaceId: $workspaceId, days: $days) {
    workspaceCount
    callCount
    totalTokens
    totalCostUsd
    modelCount
    keyCount
    isGuest
    isDemo
  }
}
```

A list page, Relay style. Every list field returns a connection:
`edges { cursor node }`, `pageInfo { hasNextPage ... }`, and
`totalCount`. Arguments are `first` / `after` / `last` / `before`;
`first` is capped at 100. Cursors are opaque base64 page offsets in
v1, matching the REST lists, so inserting rows while walking a list
can shift pages.

```graphql
query Agents($workspaceId: ID!) {
  agents(workspaceId: $workspaceId, first: 100) {
    edges {
      node {
        id
        name
        description
        modelProvider
        modelName
        status
        published
      }
    }
    totalCount
  }
}
```

A run with its trace steps, one query instead of a run fetch plus a
trace fetch:

```graphql
query RunTrace($workspaceId: ID!, $agentId: ID!, $runId: ID!) {
  agentRun(workspaceId: $workspaceId, agentId: $agentId, runId: $runId) {
    id
    status
    totalTokens
    costUsd
    steps(first: 10) {
      edges {
        node {
          seq
          kind
          name
          status
          durationMs
          costUsd
        }
      }
    }
  }
}
```

Nested fields carry the relationships, so one query replaces several
REST calls: `Workspace.agents`, `Agent.runs`, `Run.steps`,
`Run.childRuns`, `Orchestrator.members` (resolved to `Agent` objects),
`Prompt.versions`, `Workflow.executions`, `TelemetryEvent.run`. Every
nested list is a connection with the same pagination rules.

## Example mutation

Mutations run serially in document order. Every mutation returns the
changed object, so the client can confirm the write without a refetch.

```graphql
mutation CreateAgent($workspaceId: ID!, $input: AgentCreateInput!) {
  createAgent(workspaceId: $workspaceId, input: $input) {
    id
    name
    status
  }
}
```

```json
{
  "workspaceId": "<workspace id>",
  "input": {
    "name": "Research Analyst",
    "modelProvider": "openai",
    "modelName": "gpt-4o-mini"
  }
}
```

## Limits

One endpoint, one rate-limit bucket, arbitrary nesting: the endpoint
is guarded three ways, all enforced before any resolver runs.

| Limit | Value | What happens past it |
| --- | --- | --- |
| Query depth | 10 | `'<op>' exceeds maximum operation depth of 10` |
| Query complexity | 5000 | `'<op>' exceeds maximum query complexity of 5000 (estimated N)` |
| Rate limit | 300 requests/min/IP (`RATE_LIMIT_GRAPHQL_PER_MIN`) | HTTP 429 with `Retry-After: 60` |

Complexity is an upper-bound estimate, not a prediction: every field
costs 1, and a connection field multiplies its subtree by the page
size it asks for (`first` / `last`, capped at 100; a variable or
absent page size is estimated at the max, 100). The heaviest page the
app ships today measures 1801, so the budget leaves room while still
rejecting a nested-connection fan-out. Each request logs its estimate
(`graphql query cost operation=... complexity=...` and `graphql query
depth operation=... depth=...`), so a spike is visible before it is a
problem.

## What stays on REST

Anything not in the schema belongs here. The full list, with reasons,
is in `~/agentos-graphql/ARCHITECTURE.md` section 6; the short version:

- Run start and run streaming (`POST .../runs`, `GET .../runs/{id}/stream`):
  long-running work in sync, SSE stream, and background modes. A
  GraphQL mutation is request/response only, and the Playground already
  speaks the REST SSE protocol.
- Demo chat, demo seed and reset: guest lifecycle actions on the public
  demo workspace, not data operations.
- The MCP server at `/mcp` (a protocol, not an API shape) and the MCP
  gateway chat endpoints (SSE streaming, OpenAI-compatible shapes).
- Artifact upload and download, IaC export and import: file uploads
  and downloads.
- Inbound webhooks (`POST /api/v1/webhooks/{token}`), auth flows
  (signup, signin, SSO, 2FA, refresh, logout), user export and password
  change, and the operational endpoints (`/health`, `/ready`,
  `/config.js`).
