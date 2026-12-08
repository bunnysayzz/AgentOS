import { Link } from 'react-router-dom'
import { GlobeIcon, KeyIcon, ServerIcon, CpuIcon } from '@/components/Icons'
import PageHeader from '@/components/PageHeader'
import ApiKeysTab from '@/components/settings/ApiKeysTab'

/** One page that says which key is for what. Nothing moved: provider
 * keys still live on the Providers page, workspace secrets on the
 * Secrets page, MCP server keys on the MCP page. This page labels the
 * four kinds and links to each home, and embeds the AgentOS API keys
 * (plus the MCP server instructions, which live with those keys) so
 * the account-level half is usable right here. */
export default function KeysSecrets() {
  return (
    <div className="space-y-6">
      <PageHeader
        title="Keys & Secrets"
        subtitle="Four kinds of keys, four different jobs. Pick the right one and go to its home."
      />

      <div className="grid gap-3 md:grid-cols-2">
        <div className="card">
          <div className="flex items-center gap-2 mb-2">
            <GlobeIcon size={16} className="text-sky-400" />
            <h2 className="font-medium">Provider keys</h2>
          </div>
          <p className="text-sm text-surface-400">
            API keys for the AI providers your agents run on: OpenAI, Anthropic, Groq, and the rest.
            Paste one key and the provider is detected for you.
          </p>
          <Link to="/providers" className="btn-secondary text-sm mt-3 inline-flex">Manage providers</Link>
        </div>

        <div className="card">
          <div className="flex items-center gap-2 mb-2">
            <KeyIcon size={16} className="text-amber-400" />
            <h2 className="font-medium">Workspace secrets</h2>
          </div>
          <p className="text-sm text-surface-400">
            Encrypted values your tools and agents reference as <code className="font-mono text-surface-300">{'{{secrets.NAME}}'}</code>:
            tool auth tokens, MCP server headers, anything a run needs that should never sit in plain text.
          </p>
          <Link to="/secrets" className="btn-secondary text-sm mt-3 inline-flex">Manage secrets</Link>
        </div>

        <div className="card">
          <div className="flex items-center gap-2 mb-2">
            <ServerIcon size={16} className="text-primary-400" />
            <h2 className="font-medium">MCP server keys</h2>
          </div>
          <p className="text-sm text-surface-400">
            Credentials for the external MCP servers you connect to: a token or header the server asks for,
            stored with the server itself.
          </p>
          <Link to="/mcp" className="btn-secondary text-sm mt-3 inline-flex">Manage MCP servers</Link>
        </div>

        <div className="card">
          <div className="flex items-center gap-2 mb-2">
            <CpuIcon size={16} className="text-emerald-400" />
            <h2 className="font-medium">AgentOS API keys</h2>
          </div>
          <p className="text-sm text-surface-400">
            Keys for anything calling AgentOS from outside: your own scripts, CI, and MCP clients
            connecting to this instance. Scoped read, write, or admin. Managed below.
          </p>
        </div>
      </div>

      <div className="space-y-6">
        <h2 className="font-medium flex items-center gap-2">
          <KeyIcon size={16} className="text-primary-400" />
          AgentOS API keys
        </h2>
        <ApiKeysTab />
      </div>
    </div>
  )
}
