import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import api from '@/services/api'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { CheckCircleIcon, CopyIcon } from '@/components/Icons'
import TabBar from '@/components/TabBar'
import { keys } from '@/api/keys'

/** "Connect an AI agent" guide for the API Keys page.
 *
 * Pattern taken from how the big open-source projects do it (see
 * RESEARCH.md in the repo scratch dir): numbered steps, one copy-paste
 * config per client with a copy button on every snippet, the live app
 * URL filled in, and the just-created key used when one is on screen
 * (otherwise a YOUR_API_KEY placeholder). Only real transports are
 * documented: the /mcp server, a GraphQL call, and the AG-UI SSE
 * stream at /ag-ui (an event protocol, so it cannot ride GraphQL
 * polling). REST is internal same-origin frontend transport and
 * never accepts an API key, so no REST snippet belongs here.
 *
 * Everything on this page is live data, nothing is hardcoded:
 * - the tool list comes from GET /mcp/tools (read off the MCP server
 *   object, so adding a tool changes this guide with no code change),
 * - the configured MCP servers come from the workspace / instance
 *   server lists.
 * The client tabs (Claude Desktop, Cursor, ...) are the only fixed
 * list: those are external products, not AgentOS data.
 */

interface McpTool {
  name: string
  description: string
}

interface CustomMcpServer {
  id: string
  name: string
  transport: string
  enabled: boolean
  tool_count?: number | null
  last_error?: string | null
}

type TabId = 'desktop' | 'cursor' | 'code' | 'inspector' | 'curl' | 'python'

const TABS: { id: TabId; label: string }[] = [
  { id: 'desktop', label: 'Claude Desktop' },
  { id: 'cursor', label: 'Cursor' },
  { id: 'code', label: 'Claude Code' },
  { id: 'inspector', label: 'MCP Inspector' },
  { id: 'curl', label: 'curl' },
  { id: 'python', label: 'Python' },
]

function CopyButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false)
  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(text)
    } catch {
      // Clipboard API is unavailable in some contexts; the text is
      // still selectable in the block below.
      return
    }
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }
  return (
    <button
      onClick={handleCopy}
      className="flex-shrink-0 flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs text-surface-400 hover:text-primary-400 hover:bg-primary-500/10 transition-all"
      title={`Copy ${label}`}
    >
      {copied ? <CheckCircleIcon size={14} className="text-emerald-400" /> : <CopyIcon size={14} />}
      {copied ? 'Copied' : 'Copy'}
    </button>
  )
}

function Snippet({ title, hint, text }: { title: string; hint?: string; text: string }) {
  return (
    <div>
      <div className="flex items-center justify-between mb-2">
        <span className="text-xs font-medium text-surface-300">{title}</span>
        <CopyButton text={text} label={title} />
      </div>
      {hint && <p className="text-xs text-surface-500 mb-2">{hint}</p>}
      <pre className="bg-surface-950 rounded-xl p-4 border border-surface-700/50 text-xs font-mono text-surface-300 whitespace-pre-wrap break-words">
        {text}
      </pre>
    </div>
  )
}

export default function ApiKeyGuide({ createdKey }: { createdKey: string | null }) {
  const [tab, setTab] = useState<TabId>('desktop')
  const origin = typeof window !== 'undefined' ? window.location.origin : ''
  const key = createdKey ?? 'YOUR_API_KEY'
  const selectedWorkspaceId = useWorkspaceStore((s) => s.selectedWorkspaceId)

  // Live tool list from the MCP server itself - never hardcoded.
  const { data: tools, isLoading: toolsLoading, isError: toolsError } = useQuery({
    queryKey: keys.mcpTools(),
    queryFn: () => api.get<McpTool[]>('/mcp/tools').then((r) => r.data),
    retry: false,
    staleTime: 60_000,
  })
  const toolList: McpTool[] = Array.isArray(tools) ? tools : []

  // Configured MCP servers, live: the selected workspace's servers
  // (which already include instance-level ones), or the instance list
  // when no workspace is selected. A 403 (not a superuser, no
  // workspace) just means this section stays hidden.
  const { data: servers } = useQuery({
    queryKey: keys.guideMcpServers(selectedWorkspaceId ?? 'instance'),
    queryFn: () =>
      api
        .get<CustomMcpServer[]>(
          selectedWorkspaceId ? `/workspaces/${selectedWorkspaceId}/mcp-servers` : '/mcp/servers',
        )
        .then((r) => r.data),
    retry: false,
    staleTime: 60_000,
  })
  const serverList: CustomMcpServer[] = Array.isArray(servers) ? servers : []

  // The Python example calls a no-argument tool: list_workspaces when
  // the server exposes it, otherwise the first tool on the live list.
  const exampleTool = toolList.some((t) => t.name === 'list_workspaces')
    ? 'list_workspaces'
    : (toolList[0]?.name ?? 'list_workspaces')

  const snippets = useMemo(() => {
    const mcpUrl = `${origin}/mcp`
    return {
      desktop: JSON.stringify(
        {
          mcpServers: {
            agentos: {
              type: 'http',
              url: mcpUrl,
              headers: { Authorization: `Bearer ${key}` },
            },
          },
        },
        null,
        2,
      ),
      cursor: JSON.stringify(
        {
          mcpServers: {
            agentos: {
              url: mcpUrl,
              headers: { Authorization: `Bearer ${key}` },
            },
          },
        },
        null,
        2,
      ),
      code: `claude mcp add-json agentos '{"type":"http","url":"${mcpUrl}","headers":{"Authorization":"Bearer ${key}"}}'`,
      inspector: `npx @modelcontextprotocol/inspector`,
      curl: `curl -X POST ${origin}/graphql \\
  -H "X-API-Key: ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"query": "{ viewer { id email } workspaces { totalCount } }"}'`,
      python: `import asyncio

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

URL = "${mcpUrl}"
KEY = "${key}"  # an AgentOS API key (agos_...)

# pip install mcp httpx

async def main():
    client = httpx.AsyncClient(headers={"Authorization": f"Bearer {KEY}"})
    async with streamable_http_client(URL, http_client=client) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print([t.name for t in tools.tools])
            result = await session.call_tool("${exampleTool}", {})
            print(result.content)

asyncio.run(main())`,
      prompt: `Connect to my AgentOS MCP server at ${mcpUrl} using the API key ${key} as a Bearer token. List my workspaces, then list the agents in my first workspace.`,
      agui: `curl -N -X POST ${origin}/ag-ui/${selectedWorkspaceId ?? 'YOUR_WORKSPACE_ID'}/YOUR_AGENT_ID \
  -H "X-API-Key: ${key}" \
  -H "Content-Type: application/json" \
  -H "Accept: text/event-stream" \
  -d '{
    "threadId": "thread-1",
    "runId": "run-1",
    "messages": [
      { "role": "user", "content": "Summarize the latest run for me." }
    ]
  }'`,
    }
  }, [origin, key, exampleTool, selectedWorkspaceId])

  return (
    <div className="glass-panel p-5 space-y-5">
      <div>
        <h3 className="text-sm font-semibold text-surface-200">Connect an AI agent</h3>
        <p className="text-xs text-surface-500 mt-1">
          Your key gives any AI agent access to this AgentOS instance over MCP. Three steps:
        </p>
        <ol className="text-xs text-surface-400 mt-2 space-y-1 list-decimal list-inside">
          <li>Create a key above. It is shown once, copy it now.</li>
          <li>Copy a config below for your agent. The snippets already use this app&apos;s URL{createdKey ? ' and the key you just created' : ''}.</li>
          <li>Paste it into your agent, restart the client, then ask it to list your workspaces.</li>
        </ol>
        {!createdKey && (
          <p className="text-xs text-amber-400/80 mt-2">
            No key on screen right now. The snippets below use YOUR_API_KEY as a placeholder, paste your key over it, or create a new key above and the snippets will fill in automatically.
          </p>
        )}
      </div>

      {/* Client tabs - the app's one reusable tab bar */}
      <div>
        <div className="mb-4">
          <TabBar tabs={TABS} active={tab} onChange={setTab} ariaLabel="Agent setup guides" />
        </div>

        {tab === 'desktop' && (
          <Snippet
            title="Claude Desktop config"
            hint="Paste into claude_desktop_config.json (macOS: ~/Library/Application Support/Claude, Windows: %APPDATA%\Claude), then restart Claude Desktop."
            text={snippets.desktop}
          />
        )}
        {tab === 'cursor' && (
          <Snippet
            title="Cursor config"
            hint="Paste into .cursor/mcp.json in your project root, then enable the server under Cursor Settings > MCP."
            text={snippets.cursor}
          />
        )}
        {tab === 'code' && (
          <Snippet
            title="Claude Code (one command)"
            hint="Run this in your terminal. It registers AgentOS as an HTTP MCP server."
            text={snippets.code}
          />
        )}
        {tab === 'inspector' && (
          <div className="space-y-4">
            <Snippet
              title="MCP Inspector"
              hint="Run the command, then in the Inspector pick Transport: Streamable HTTP and fill in the URL and header below."
              text={snippets.inspector}
            />
            <div className="grid sm:grid-cols-2 gap-3 text-xs">
              <div>
                <span className="text-surface-500">URL</span>
                <code className="block mt-1 bg-surface-950 rounded-lg px-3 py-2 border border-surface-700/50 font-mono break-words text-surface-300">{`${origin}/mcp`}</code>
              </div>
              <div>
                <span className="text-surface-500">Header</span>
                <code className="block mt-1 bg-surface-950 rounded-lg px-3 py-2 border border-surface-700/50 font-mono break-words text-surface-300">Authorization: Bearer {key}</code>
              </div>
            </div>
          </div>
        )}
        {tab === 'curl' && (
          <Snippet
            title="Raw API call"
            hint="GraphQL is the external API. Same key, sent as the X-API-Key header. Swap the query for runAgent, runTeam or invokeMcpTool to invoke your agents."
            text={snippets.curl}
          />
        )}
        {tab === 'python' && (
          <Snippet
            title="Python (MCP SDK)"
            hint={`Calls ${exampleTool} on the MCP server. The agent discovers the rest of the tools itself.`}
            text={snippets.python}
          />
        )}
      </div>

      {/* AG-UI stream: run one agent and stream its events as SSE.
          Endpoint, headers and payload mirror backend/app/api/agui.py. */}
      <div className="space-y-3">
        <div>
          <h4 className="text-xs font-medium text-surface-300">Stream an agent with AG-UI (SSE)</h4>
          <p className="text-xs text-surface-500 mt-1">
            POST to <code className="font-mono text-surface-300">/ag-ui/&#123;workspace_id&#125;/&#123;agent_id&#125;</code> and
            the run streams back as server-sent events, one <code className="font-mono text-surface-300">data:</code> JSON
            object per event. The key needs write scope and its owner must be a Member or above in that
            workspace (Viewers cannot run agents). Send the key as the X-API-Key header, or as
            Authorization: Bearer. The body carries threadId, runId and messages; the last user message
            is the prompt{selectedWorkspaceId ? ', and the snippet already uses your selected workspace' : ''}.
            Swap in the agent id from the Agents page.
          </p>
          <p className="text-xs text-surface-500 mt-1">
            Events you get back: TEXT_MESSAGE_START, TEXT_MESSAGE_CONTENT and TEXT_MESSAGE_END for the
            reply text, RUN_STARTED and RUN_FINISHED around the run, TOOL_CALL_START, TOOL_CALL_ARGS,
            TOOL_CALL_END and TOOL_CALL_RESULT for tool calls, and RUN_ERROR if the run fails. If the run
            parks on an approval, the stream ends with a CUSTOM agentos.approval_required event naming the
            run: approve or reject it in AgentOS, AG-UI clients cannot approve writes. The same budget
            and approval gates as a UI run apply.
          </p>
        </div>
        <Snippet
          title="AG-UI run (curl)"
          hint="curl -N keeps the stream open so events print as they arrive."
          text={snippets.agui}
        />
      </div>

      {/* Tell your agent */}
      <Snippet
        title="Tell your agent (paste into any AI agent)"
        hint="Paste this into Claude, ChatGPT, Cursor, or any coding agent and it will connect and call the tools itself."
        text={snippets.prompt}
      />

      {/* Tools the agent gets - live from the MCP server. Collapsed
          by default so the connect steps stay short; the list is
          reference material, not something to scroll past. */}
      <details>
        <summary className="cursor-pointer text-xs font-medium text-surface-300">
          What your agent can do{toolList.length > 0 ? ` (${toolList.length} tools)` : ''}
        </summary>
        <div className="mt-2">
        {toolsLoading ? (
          <p className="text-xs text-surface-500">Loading the live tool list…</p>
        ) : toolsError ? (
          <p className="text-xs text-surface-500">
            Could not load the live tool list right now. The agent still discovers the tools
            itself over MCP once it connects.
          </p>
        ) : toolList.length === 0 ? (
          <p className="text-xs text-surface-500">The MCP server exposes no tools right now.</p>
        ) : (
          <ul className="space-y-1">
            {toolList.map((t) => (
              <li key={t.name} className="grid grid-cols-[11rem_minmax(0,1fr)] gap-2 text-xs">
                <code className="font-mono text-surface-300 break-words">{t.name}</code>
                <span className="text-surface-500">{t.description}</span>
              </li>
            ))}
          </ul>
        )}
        </div>
      </details>

      {/* Configured MCP servers - live, so the guide matches the instance */}
      {servers !== undefined && (
        <div>
          <h4 className="text-xs font-medium text-surface-300 mb-2">Your configured MCP servers</h4>
          {serverList.length === 0 ? (
            <p className="text-xs text-surface-500">
              No custom MCP servers configured yet.{' '}
              <Link to="/mcp" className="text-primary-400 hover:text-primary-300">
                Add one on the MCP page.
              </Link>
            </p>
          ) : (
            <ul className="space-y-1">
              {serverList.map((s) => (
                <li key={s.id} className="grid grid-cols-[11rem_minmax(0,1fr)] gap-2 text-xs">
                  <code className="font-mono text-surface-300 break-words">{s.name}</code>
                  <span className="text-surface-500">
                    {s.transport}
                    {s.enabled ? '' : ' · disabled'}
                    {typeof s.tool_count === 'number' ? ` · ${s.tool_count} tools` : ''}
                    {s.last_error ? ` · last error: ${s.last_error}` : ''}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      <p className="text-xs text-surface-500">
        Treat the key like a password. Never commit it, and revoke it here any time a client
        stops needing access.
      </p>
    </div>
  )
}
