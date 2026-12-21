# MCP in AgentOS: server and gateway

Short answer: `/mcp` is a real MCP **server**. The REST routes under
`/api/v1/mcp/*` are a separate **gateway** for LLM chat, the model
registry, and cost tracking. They share the name but are different
things.

## The server: `POST /mcp`

A FastMCP server (Model Context Protocol, Streamable HTTP transport),
mounted by `backend/app/main.py` at `/mcp` when `MCP_ENABLED` is true
(the default). Any MCP client can connect: Claude Desktop, Cursor,
Claude Code, MCP Inspector.

### Auth

One of these, as a `Bearer` token:

- An AgentOS API key (`agos_...`, created in Settings > API Keys), or
- `MCP_ACCESS_TOKEN` (a shared secret set in the server env).

No token returns 401. There is no anonymous access.

### Opening /mcp in a browser

Opening the URL in a browser is not a protocol call, so it does not
show the 401 a machine client gets. A browser GET returns a small
landing page explaining the endpoint, with a Claude Desktop config
snippet and a link back to this doc. A non-browser GET returns 405
with a JSON-RPC error and an `Allow: POST, OPTIONS` header, per the
MCP spec (a server MUST answer 405 when it offers no GET SSE stream).
Protocol calls (POST) without a token still return 401, with a message
saying where to create a key.

### Tools

Every tool takes a `workspace_id`; `chat` and `list_tools` take an
optional one. List workspaces first to discover IDs.

| Tool | What it does |
| --- | --- |
| `list_workspaces` | List workspaces (id, name, slug, description) |
| `list_agents` | List agents in a workspace (id, name, model, status) |
| `run_agent` | Run an agent by name with input, wait for the result (status, response, tokens, cost) |
| `list_tools` | List tools in a workspace (or public tools only, with no `workspace_id`) |
| `execute_tool` | Run a tool by name with params |
| `chat` | One chat completion (`message`, `model` default `gpt-4o-mini`, optional `system_prompt`, optional `workspace_id`) |
| `memory_search` | Search workspace memory |
| `memory_store` | Store a memory entry in a workspace |

### Worked example (MCP Inspector)

```bash
# Point the Inspector at a running server with a token:
npx @modelcontextprotocol/inspector
# Transport: Streamable HTTP, URL: http://localhost:8000/mcp
# (local dev - on your own deployment use your deployment's origin,
# e.g. https://your-host/mcp; the API Keys page shows your own URL)
# Header: Authorization: Bearer <your agos_ key or MCP_ACCESS_TOKEN>
```

Then call `list_workspaces`, pick an id, and call `list_agents` with
that `workspace_id`.

In local mode the tools read the local SQLite store, so they work with
no Firebase project configured.

### stdio transport

The same server also runs over stdio for desktop clients:

```bash
python -m app.services.mcp_server
```

### Claude Desktop config

```json
{
  "mcpServers": {
    "agentos": {
      "type": "http",
      "url": "http://localhost:8000/mcp",
      "headers": { "Authorization": "Bearer <your agos_ key>" }
    }
  }
}
```

The URL above is local dev. On your own deployment replace the origin
with your deployment's origin (`https://your-host/mcp`); the API Keys
page in the app ("Connect an AI agent") shows the config with your own
URL filled in, so copy it from there instead of from this doc.

## The gateway: `/api/v1/mcp/*`

Internal REST routes in `backend/app/api/mcp.py` (tag "MCP Gateway").
These are not the MCP protocol and not an external API: they are the
frontend's own same-origin transport for chat and model management.
API keys and cross-origin requests to them are refused 403; external
clients use the MCP server above or GraphQL.

- `GET /api/v1/mcp/marketplace` — curated MCP servers for one-click discovery
- `POST /api/v1/mcp/chat/completions` — chat completion (signed in, workspace scoped)
- `POST /api/v1/mcp/chat/stream` — streaming chat completion
- `GET /api/v1/mcp/models` — model registry
- `POST /api/v1/mcp/models/seed` — seed default models
- `GET /api/v1/mcp/costs` — cost dashboard
- `GET /api/v1/mcp/calls` — recent LLM calls

Gateway routes use the normal signed-in session, same-origin, never
an API key.

## Which one do I need?

- Connecting an external AI client (Claude Desktop, Cursor,
  Inspector) to use your agents and tools: the **server** at `/mcp`.
- Building on the app from your own code: **GraphQL** at `/graphql`
  with an API key. The gateway under `/api/v1/mcp/*` is internal
  frontend transport only.
