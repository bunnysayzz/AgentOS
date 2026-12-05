import { useMemo, useState } from 'react'
import { CheckCircleIcon, CopyIcon } from '@/components/Icons'
import { cn } from '@/utils/cn'

/** "Connect an AI agent" guide for the API Keys page.
 *
 * Pattern taken from how the big open-source projects do it (see
 * RESEARCH.md in the repo scratch dir): numbered steps, one copy-paste
 * config per client with a copy button on every snippet, the live app
 * URL filled in, and the just-created key used when one is on screen
 * (otherwise a YOUR_API_KEY placeholder). Only real transports and
 * tools are documented: the /mcp server and its 8 tools, plus the
 * /api/v1/mcp/chat/completions REST call.
 */

const TOOLS: { name: string; desc: string }[] = [
  { name: 'list_workspaces', desc: 'List workspaces (id, name, slug, description)' },
  { name: 'list_agents', desc: 'List agents in a workspace' },
  { name: 'run_agent', desc: 'Run an agent by name with input, wait for the result' },
  { name: 'list_tools', desc: 'List tools in a workspace (or all, with no workspace)' },
  { name: 'execute_tool', desc: 'Run a tool by name with params' },
  { name: 'chat', desc: 'One chat completion' },
  { name: 'memory_search', desc: 'Search workspace memory' },
  { name: 'memory_store', desc: 'Store a memory entry in a workspace' },
]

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
      <pre className="bg-surface-950 rounded-xl p-4 border border-surface-700/50 text-xs font-mono text-surface-300 overflow-x-auto whitespace-pre">
        {text}
      </pre>
    </div>
  )
}

export default function ApiKeyGuide({ createdKey }: { createdKey: string | null }) {
  const [tab, setTab] = useState<TabId>('desktop')
  const origin = typeof window !== 'undefined' ? window.location.origin : ''
  const key = createdKey ?? 'YOUR_API_KEY'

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
      curl: `curl -X POST ${origin}/api/v1/mcp/chat/completions \\
  -H "X-API-Key: ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"model": "gpt-4o", "messages": [{"role": "user", "content": "Hello"}]}'`,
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
            result = await session.call_tool("list_workspaces", {})
            print(result.content)

asyncio.run(main())`,
      prompt: `Connect to my AgentOS MCP server at ${mcpUrl} using the API key ${key} as a Bearer token. List my workspaces, then list the agents in my first workspace.`,
    }
  }, [origin, key])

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

      {/* Client tabs */}
      <div>
        <div className="flex flex-wrap gap-1.5 mb-4" role="tablist" aria-label="Agent setup guides">
          {TABS.map((t) => (
            <button
              key={t.id}
              role="tab"
              aria-selected={tab === t.id}
              onClick={() => setTab(t.id)}
              className={cn(
                'px-2.5 py-1 rounded-full text-[11px] font-medium border transition-all duration-150',
                tab === t.id
                  ? 'bg-primary-500/15 text-primary-300 border-primary-500/40'
                  : 'bg-surface-800/60 text-surface-400 border-surface-700/40 hover:text-surface-200 hover:border-surface-600/60',
              )}
            >
              {t.label}
            </button>
          ))}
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
                <code className="block mt-1 bg-surface-950 rounded-lg px-3 py-2 border border-surface-700/50 font-mono break-all text-surface-300">{`${origin}/mcp`}</code>
              </div>
              <div>
                <span className="text-surface-500">Header</span>
                <code className="block mt-1 bg-surface-950 rounded-lg px-3 py-2 border border-surface-700/50 font-mono break-all text-surface-300">Authorization: Bearer {key}</code>
              </div>
            </div>
          </div>
        )}
        {tab === 'curl' && (
          <Snippet
            title="Raw API call"
            hint="Chat completions over the REST API. Same key, sent as the X-API-Key header."
            text={snippets.curl}
          />
        )}
        {tab === 'python' && (
          <Snippet
            title="Python (MCP SDK)"
            hint="Calls list_workspaces on the MCP server. The agent discovers the rest of the tools itself."
            text={snippets.python}
          />
        )}
      </div>

      {/* Tell your agent */}
      <Snippet
        title="Tell your agent (paste into any AI agent)"
        hint="Paste this into Claude, ChatGPT, Cursor, or any coding agent and it will connect and call the tools itself."
        text={snippets.prompt}
      />

      {/* Tools the agent gets */}
      <div>
        <h4 className="text-xs font-medium text-surface-300 mb-2">What your agent can do (8 tools)</h4>
        <ul className="space-y-1">
          {TOOLS.map((t) => (
            <li key={t.name} className="flex items-baseline gap-2 text-xs">
              <code className="font-mono text-surface-300 flex-shrink-0">{t.name}</code>
              <span className="text-surface-500">{t.desc}</span>
            </li>
          ))}
        </ul>
      </div>

      <p className="text-xs text-surface-500">
        Treat the key like a password. Never commit it, and revoke it here any time a client
        stops needing access.
      </p>
    </div>
  )
}
