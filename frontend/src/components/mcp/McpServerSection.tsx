import { useState } from 'react'
import ApiKeyGuide from '@/components/ApiKeyGuide'
import { CheckCircleIcon, CopyIcon, GlobeIcon } from '@/components/Icons'

/** "Connect a client" section under the API keys list.
 *
 * Explains in place what /mcp is, so nobody has to open the raw
 * endpoint to find out: it is this instance's MCP server over
 * Streamable HTTP, and an MCP client (Claude, Cursor, and similar)
 * connects to it with one of the API keys above as a Bearer token.
 * There is deliberately no create-key button and no link to the
 * /mcp endpoint here. Creating keys happens once, at the top of
 * the tab, and the endpoint itself is for clients, not browsers.
 *
 * The server URL comes from window.location.origin, never hardcoded,
 * so a self-hosted instance shows its own URL. The copy-ready client
 * configs and the live tool list live in ApiKeyGuide below.
 */
export default function McpServerSection({ createdKey = null }: { createdKey?: string | null }) {
  const origin = typeof window !== 'undefined' ? window.location.origin : ''
  const mcpUrl = `${origin}/mcp`
  const [copied, setCopied] = useState(false)

  const copyUrl = async () => {
    try {
      await navigator.clipboard.writeText(mcpUrl)
    } catch {
      // Clipboard API is unavailable in some contexts; the URL is
      // still selectable in the block below.
      return
    }
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  return (
    <div className="space-y-4">
      <div className="glass-panel p-5 space-y-4">
        <div className="flex items-start gap-3">
          <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-primary-500 to-primary-600 flex items-center justify-center shadow-lg shadow-black/20 flex-shrink-0">
            <GlobeIcon size={18} className="text-white" />
          </div>
          <div className="min-w-0">
            <h3 className="text-sm font-semibold text-surface-100">MCP server</h3>
            <p className="text-xs text-surface-400 mt-1 leading-relaxed">
              This instance exposes an MCP server at the URL below. An MCP client like
              Claude or Cursor connects to it over Streamable HTTP and can then call your
              agents, tools, chat, and memory. It signs in with one of your API keys
              above, sent as a Bearer token. You do not open this URL in a browser, you
              paste it into the client config.
            </p>
          </div>
        </div>

        <div>
          <span className="text-xs font-medium text-surface-300">Server URL</span>
          <div className="flex items-center gap-2 mt-1.5">
            <code className="flex-1 min-w-0 bg-surface-950 rounded-xl px-3 py-2.5 border border-surface-700/50 font-mono text-xs text-surface-300 break-all">
              {mcpUrl}
            </code>
            <button
              onClick={copyUrl}
              className="flex-shrink-0 flex items-center gap-1.5 px-3 py-2.5 rounded-xl text-xs bg-surface-700/30 border border-surface-600/20 text-surface-300 hover:bg-surface-700/50 hover:text-surface-100 active:scale-[0.98] transition-all"
            >
              {copied ? <CheckCircleIcon size={14} className="text-emerald-400" /> : <CopyIcon size={14} />}
              {copied ? 'Copied' : 'Copy'}
            </button>
          </div>
          <p className="text-xs text-surface-500 mt-2">
            Transport: Streamable HTTP · Auth: Bearer <code className="font-mono">agos_</code> API key
            (or the <code className="font-mono">MCP_ACCESS_TOKEN</code> shared secret on the server).
            The same key also works for the GraphQL and REST APIs.
          </p>
        </div>

        <ol className="text-xs text-surface-400 space-y-1 list-decimal list-inside">
          <li>Create a key at the top of this tab and copy it. It is shown once.</li>
          <li>Copy a ready-made config below for your client. Replace YOUR_API_KEY with your key.</li>
          <li>Restart the client and ask it to list your workspaces to check the connection.</li>
        </ol>
      </div>

      <ApiKeyGuide createdKey={createdKey} />
    </div>
  )
}
