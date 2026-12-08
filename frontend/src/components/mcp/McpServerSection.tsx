import { useState } from 'react'
import { Link } from 'react-router-dom'
import ApiKeyGuide from '@/components/ApiKeyGuide'
import { CheckCircleIcon, CopyIcon, GlobeIcon, KeyIcon } from '@/components/Icons'

/** The "MCP Server" tab of the MCP page: this instance's own MCP server.
 *
 * Everything here is derived from the current deployment, never hardcoded:
 * the server URL comes from window.location.origin, the client configs and
 * the tool list come from ApiKeyGuide, which reads them live from
 * GET /mcp/tools and GET /mcp/models. A self-hosted instance shows its
 * own URL, not the public demo's.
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
            <h3 className="text-sm font-semibold text-surface-100">MCP Server</h3>
            <p className="text-xs text-surface-400 mt-1 leading-relaxed">
              Any MCP client can connect to this AgentOS instance over Streamable HTTP
              and call its agents, tools, chat, and memory. Auth is a Bearer API key.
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
          </p>
        </div>

        <div className="flex flex-wrap gap-2">
          <Link to="/settings?tab=api-keys" className="btn-primary flex items-center gap-2 text-sm">
            <KeyIcon size={14} />
            Create an API key
          </Link>
          <a href={mcpUrl} target="_blank" rel="noreferrer" className="btn-secondary flex items-center gap-2 text-sm">
            <GlobeIcon size={14} />
            Open the /mcp landing page
          </a>
        </div>
      </div>

      <ApiKeyGuide createdKey={createdKey} />
    </div>
  )
}
