# Connectors

Connectors let a workspace connect an external app once, then use its
actions from the Connectors page and from agents (Playground,
orchestrator, workflows) as ordinary tools.

Shipped connectors: HTTP, GitHub, Slack, Telegram, Discord, Notion,
Google (Gmail, Calendar, Drive, Sheets) and Postgres (read-only).
All connector code is written in this repo against each provider's
public API.

## How it works

- `GET /api/v1/workspaces/{workspace_id}/connectors` returns the
  catalog: each connector's auth fields and actions, plus this
  workspace's connections.
- `POST .../connectors/{connector_id}/connect` with
  `{name?, credentials}` stores the credentials Fernet-encrypted
  (the same `ENCRYPTION_KEY` machinery as workspace secrets and
  custom MCP servers) in the `connector_connections` collection.
  It works on every storage backend (Firestore, SQL, Mongo, SQLite)
  because it uses the same document-store abstraction. Credentials
  are never returned by any endpoint.
- Connecting creates one workspace Tool per action, named like
  `github-list-repos-<connection>`. Add those tools to an agent the
  same way as any other tool. The tool rows carry only ids
  (connector, connection, action), never credentials; credentials
  are decrypted in memory at call time.
- Write actions (post message, create issue, send email, ...) go
  through the existing approval gate in agent runs and are refused
  by the direct tool-execute endpoint. They also never auto-retry,
  so a transient failure cannot double-send. Read actions retry once
  on transient failures.
- `POST .../connectors/connections/{id}/test` probes the connection
  with its stored credentials and records the status.
- `POST .../connectors/connections/{id}/actions/{action}` with
  `{params}` runs one action. Upstream failures return
  `{ok: false, detail, result: {error, status_code, retryable}}`
  with HTTP 200; unknown connections/actions and bad params are
  HTTP errors.
- `DELETE .../connectors/connections/{id}` removes the action tools
  and wipes the stored credential blob.

GraphQL: the external API at `/graphql` lists connectors with
`connectors(workspaceId)` (catalog, connection status, actions with
read/write flags, never credentials) and runs actions with
`invokeConnectorAction(workspaceId, connectionId, actionName, params)`.
Read actions run at once (Member+, write-scoped API key). Write
actions park as a pending approval binding the exact params and
return `approval_required` with an approval id; a workspace member
approves or rejects on the Connectors page (four-eyes: the
requester cannot decide when another approver exists), requests
expire after 24 hours, and `connectorApproval(workspaceId, approvalId)`
polls the outcome. The REST twins are
`GET .../connectors/approvals` and
`POST .../connectors/approvals/{id}/approve|reject`.

Roles: catalog is workspace-member readable, paste-your-own-key
connect is Admin+ (same as secrets and tool creation), one-click
OAuth connect is Member+ (your own account, your own connection),
disconnect is the connection owner or Admin+, test and run-action is
Member+. Guests cannot use connectors.

## One-click connectors (Google, GitHub, Slack)

The host sets one OAuth app per provider, once. Either env
(`AGENTOS_CONNECTOR_GOOGLE_CLIENT_ID` / `_CLIENT_SECRET`, same shape
for `GITHUB` and `SLACK`; env wins) or Connectors page > Host setup
(superuser; stored Fernet-encrypted, never returned by any API,
GraphQL query or export, only a masked client-id hint is shown).
Register this redirect URI with every provider:
`<AGENTOS_PUBLIC_URL>/api/v1/connectors/oauth/callback` (the Host
setup panel shows the exact value for your deployment).

Members then click Connect on the card and grant permission with
their own Google/GitHub/Slack account. State is random, hashed at
rest, single-use, bound to workspace + member, 10 minute expiry;
PKCE (S256) is used where the provider supports it. The member token
is stored encrypted on their connection; for Google only the refresh
token is stored and the host app credentials are injected server-side
per call, never copied onto the connection. Disconnect wipes the
token and best-effort revokes the grant at the provider. Expiring
GitHub/Slack tokens refresh before the next call when a refresh
token was issued; an expired token with no refresh path shows
"Needs reconnect", never a fake healthy state.

If the host app is not set up, the card says "Not set up" and names
the env vars for the admin. Paste-your-own-key stays as the fallback
for every connector.

Connecting does not validate credentials against the provider; use
Test right after connecting. A failed test marks the connection
`error` in the catalog but keeps it connected.

## Per-connector notes

### HTTP
Optional API key sent as a header (`X-API-Key` by default, set the
auth header name for `Authorization` style APIs) and an optional base
URL so actions can pass a path. The `request` action only calls
public targets: private, loopback, link-local (including cloud
metadata) and localhost URLs are blocked by the SSRF guard, on the
first request and on every redirect hop, and the credential header
is dropped on cross-host redirects. This applies in local mode too.
Note the guard resolves DNS before the request; like the existing
provider/MCP guard it cannot fully close DNS-rebinding races.

### GitHub / Slack / Telegram / Discord / Notion
Token auth. Use least-privilege tokens: a fine-grained GitHub PAT, a
Slack bot token with `channels:read` + `chat:write`, a BotFather
token, a Discord bot invited to the server, a Notion internal
integration with the target pages shared to it.

### Google
Bring your own OAuth client: client id, client secret and a refresh
token granted for the scopes you need (Gmail, Calendar, Drive,
Sheets). The backend exchanges the refresh token for a short-lived
access token on each call and never stores the access token. Test
only checks the refresh exchange, so a token granted for Calendar
only still tests green; Gmail actions then fail with the provider's
scope error.

### Postgres
Connection string auth, read-only enforced in code: a single
`SELECT` (or `WITH ... SELECT`) statement, write keywords and
dangerous functions rejected, comments and dollar-quoting rejected,
read-only transaction, 15s statement timeout, row cap (default 100,
max 1000). Bind values with `%s` placeholders plus the `params`
array. Still use a read-only database user: code checks are a second
line, not a substitute for database privileges.
Loopback, private-IP literal, localhost and unix-socket hosts are
blocked. Hostnames are not resolved by the guard, so a public
hostname that resolves into your private network is an operator
decision; point the connector at a database endpoint you intend to
expose to it.

## Adding a connector

1. Define the manifest and handlers in
   `backend/app/services/connectors/` (see `sdk.py`): auth fields,
   actions with JSON-schema params and a `write` flag, a test
   handler. Handlers get a context with decrypted credentials and
   must raise `ConnectorError` for failures; use the `http_json`
   helper for timeouts, error mapping and credential redaction.
2. Append it to a `CONNECTORS` list so the registry picks it up.
   Storage, routes, catalog and agent tool binding need no changes.
3. Add mocked tests in `backend/tests/test_connectors.py` style:
   success, upstream error with redaction, and the write flag.
