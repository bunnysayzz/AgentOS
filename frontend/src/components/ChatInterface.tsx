import { formatDurationMs } from '@/utils/duration'
import { useState, useRef, useEffect, useMemo } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { apiErrorMessage, type ModelListResponse } from '@/types/api'
import { useIsGuest } from '@/utils/guest'
import { cn } from '@/utils/cn'
import { SendIcon, StopIcon, BotIcon, UserIcon, Trash2Icon, CopyIcon, CheckIcon } from '@/components/Icons'
import { toast } from '@/stores/toastStore'
import Markdown from 'react-markdown'
import { buildMcpStreamUrl, buildRunCancelPath, buildRunContinuePath, buildRunPath, buildRunStreamUrl, openStream, type RunChatKind } from '@/api/streaming'
import { keys } from '@/api/keys'
import { invalidateSpend as invalidateSpendQueries } from '@/api/invalidateSpend'
import { formatCostUsd } from '../utils/cost'

// Message ids must be unique even for two sends in the same
// millisecond (#533): a fast Retry reused the pending bubble's
// resp-<ms> id, and the sync-fallback cleanup filtered the new
// reply out with the pending one.
let messageSeq = 0
function messageId(prefix: string): string {
  messageSeq += 1
  return `${prefix}-${Date.now()}-${messageSeq}`
}

interface RunUsage {
  prompt_tokens?: number
  completion_tokens?: number
  total_tokens?: number
  cost_usd?: number
  duration_ms?: number | null
}

interface Message {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  created_at?: string
  is_error?: boolean
  /** Receipt (#431): what this reply cost, from the terminal run
      payload. Stored on the message itself so the line renders with
      no onRunEvent consumer (AgentDetail passes none). */
  runId?: string
  usage?: RunUsage
  durationMs?: number | null
  /** Stopped by the reader mid-stream (#451): the partial reply
      stays, labelled Stopped, with a Retry that resends
      ``retryContent`` (the last user message). */
  stopped?: boolean
  retryContent?: string
}

/** Sub-cent cost, same precision rule as Budget: a real cost never
 * rounds to $0.00, and $0.02 does not grow fake trailing zeros. */
function formatReceiptCost(n: number): string {
  return formatCostUsd(n, '$0.00')
}

const formatReceiptDuration = formatDurationMs

/** The receipt line under an assistant bubble, matching DemoChat:
 * duration, tokens, cost, run id. Null when the run reported none
 * of them, so plain replies grow no empty line. */
function receiptText(msg: Message): string | null {
  const usage = msg.usage
  const durationMs = msg.durationMs ?? usage?.duration_ms
  const tokens =
    usage?.total_tokens ??
    (usage?.prompt_tokens != null || usage?.completion_tokens != null
      ? (usage?.prompt_tokens ?? 0) + (usage?.completion_tokens ?? 0)
      : undefined)
  const parts: string[] = []
  if (durationMs != null) parts.push(formatReceiptDuration(durationMs))
  if (tokens != null) parts.push(`${tokens.toLocaleString()} tokens`)
  if (usage?.cost_usd != null) parts.push(formatReceiptCost(usage.cost_usd))
  if (msg.runId) parts.push(`run ${msg.runId.slice(0, 8)}`)
  return parts.length ? `Receipt · ${parts.join(' · ')}` : null
}

// Chat history persistence (#533): there is no server transcript
// API for a chat, so the transcript (and the run session id, so the
// next turn continues the same session) is kept in localStorage
// keyed by workspace and chat target, same keying as the draft.
// Reloading or switching back to the agent restores it; Clear chat
// removes it. Capped so a long chat cannot fill storage.
export const CHAT_HISTORY_MAX_MESSAGES = 100

interface StoredChatHistory {
  messages: Message[]
  sessionId: string | null
}

export function readChatHistory(key: string): StoredChatHistory {
  try {
    const raw = window.localStorage.getItem(key)
    if (!raw) return { messages: [], sessionId: null }
    const parsed = JSON.parse(raw) as Partial<StoredChatHistory>
    const messages = Array.isArray(parsed.messages)
      ? parsed.messages.filter(
          (m): m is Message =>
            !!m && typeof m.id === 'string' && typeof m.content === 'string' &&
            (m.role === 'user' || m.role === 'assistant' || m.role === 'system'),
        )
      : []
    return {
      messages: messages.slice(-CHAT_HISTORY_MAX_MESSAGES),
      sessionId: typeof parsed.sessionId === 'string' ? parsed.sessionId : null,
    }
  } catch {
    return { messages: [], sessionId: null }
  }
}

export function writeChatHistory(key: string, history: StoredChatHistory): void {
  try {
    const messages = history.messages
      .filter((m) => m.id !== 'welcome')
      .slice(-CHAT_HISTORY_MAX_MESSAGES)
    if (messages.length === 0) {
      window.localStorage.removeItem(key)
      return
    }
    window.localStorage.setItem(key, JSON.stringify({ messages, sessionId: history.sessionId }))
  } catch {
    // Storage full or blocked: history just does not persist.
  }
}

interface ProviderConfig {
  provider: string
  default_model: string | null
  is_configured: boolean
  base_url: string | null
  created_at: string
}

export interface RunEvent {
  type: string
  run_id?: string
  session_id?: string
  tool?: string
  args?: Record<string, unknown>
  ok?: boolean
  attempts?: number
  output?: string | null
  content?: string
  model?: string
  usage?: RunUsage
  duration_ms?: number | null
  error?: string
  status?: string
  pending_approval?: { tool?: string; tool_call_id?: string; args?: Record<string, unknown>; args_redacted?: Record<string, unknown>; reason?: string; requested_at?: string; expires_at?: string } | null
}

/** What a continue decision returns: the resumed run's envelope. */
export interface RunDecisionResult {
  status?: string
  output?: string | null
  error?: string | null
  usage?: RunEvent['usage']
  duration_ms?: number | null
}

/** Terminal run statuses: the stored run row only ever ends in one of these. */
const TERMINAL_RUN_STATUSES = ['completed', 'failed', 'cancelled', 'paused', 'awaiting_approval']

function approvalDetail(p?: RunEvent['pending_approval']): string | undefined {
  if (!p) return undefined
  const lines: string[] = []
  if (p.reason) lines.push(`Why: ${p.reason}`)
  const args = p.args_redacted ?? p.args
  if (args && Object.keys(args).length > 0) {
    lines.push(`It will run with:\n${JSON.stringify(args, null, 2)}`)
  }
  if (p.expires_at) lines.push(`Approval expires ${new Date(p.expires_at).toLocaleString()}. After that the write will not run.`)
  return lines.length ? lines.join('\n') : undefined
}

/** How often the stream-end reconcile re-reads the stored run, and for
 * how long: a long orchestrator or team run outlives the 60s stream
 * window by minutes, not hours, so 2s x 150 covers it and then gives
 * up quietly instead of polling forever. */
const RUN_TERMINAL_POLL_MS = 2000
const RUN_TERMINAL_POLL_ATTEMPTS = 150

/** The stored run row once it reaches a terminal state, as the
 * GET .../runs/{runId} endpoint returns it. */
interface StoredRunTerminal {
  status: string
  output?: string | null
  error_message?: string | null
  session_id?: string | null
  usage?: RunEvent['usage']
  duration_ms?: number | null
  pending_approval?: RunEvent['pending_approval']
}

/** Poll the stored run until it reaches a terminal state, then return
 * it. Returns null when the run never lands (still running after the
 * attempts run out, aborted, or the stored row is unreadable): the
 * caller leaves the inspector as it is instead of failing the chat. */
async function fetchRunTerminal(
  runUrl: string,
  shouldStop: () => boolean,
): Promise<StoredRunTerminal | null> {
  for (let attempt = 0; attempt < RUN_TERMINAL_POLL_ATTEMPTS; attempt++) {
    if (shouldStop()) return null
    try {
      const { data } = await api.get(runUrl)
      const status = (data as StoredRunTerminal | null)?.status
      if (status && TERMINAL_RUN_STATUSES.includes(status)) {
        return data as StoredRunTerminal
      }
    } catch {
      // The stored run is unreadable: nothing to reconcile with.
      return null
    }
    if (attempt + 1 < RUN_TERMINAL_POLL_ATTEMPTS) {
      await new Promise((resolve) => setTimeout(resolve, RUN_TERMINAL_POLL_MS))
    }
  }
  return null
}

interface ChatInterfaceProps {
  systemPrompt?: string
  defaultModel?: string
  workspaceId?: string
  agentId?: string
  /** Team chat: streams POST /workspaces/{ws}/teams/{teamId}/runs instead
      of the single-agent runs API. A team only supervises: it delegates
      to member agents through one supervisor. */
  teamId?: string
  /** Orchestrator chat: streams POST /workspaces/{ws}/orchestrators/{id}/runs.
      Same event names as the agent and team runs APIs, so the inspector
      reads all three the same way. An orchestrator runs supervisor,
      sequential, or parallel strategies across its members. */
  orchestratorId?: string
  /** Called with every runs-API SSE payload (agent, team, or orchestrator
      chat), plus a synthetic run_completed when the sync fallback answers
      instead of the stream. The Playground feeds its live run inspector
      from this; absent, the chat behaves exactly as before. */
  onRunEvent?: (event: RunEvent) => void
  /** Decide on a paused run (approve/reject) from the chat bubble. The
      Playground passes its own handler so the inspector and the bubble
      share one decision; absent, the chat posts to the runs continue
      endpoint itself. Returns the continued run's envelope so the
      bubble can show what happened next. */
  onRunDecision?: (decision: 'approve' | 'reject', runId: string) => Promise<RunDecisionResult | void>
  /** The Playground's current run status, when the chat is embedded
      there: if a decision taken in the inspector moves the run on,
      the bubble's Approve/Reject buttons clear instead of going
      stale. Absent (AgentDetail), the bubble manages itself. */
  runStatus?: string | null
  showProviderSelector?: boolean
  /** Agent lifecycle status (#441): a paused/draft agent must not
   * show a green Ready dot. Absent means no status to report. */
  agentStatus?: string | null
  height?: string
  title?: string
  placeholder?: string
}

// Provider labels for the picker. The model list is live (see below):
// a static provider to model map went stale before, Groq retired
// models it still listed.
const PROVIDER_LABELS: Record<string, string> = {
  openai: 'OpenAI', anthropic: 'Anthropic', google: 'Google Gemini',
  groq: 'Groq', mistral: 'Mistral', deepseek: 'DeepSeek',
  openrouter: 'OpenRouter', cerebras: 'Cerebras', huggingface: 'HuggingFace',
  nvidia_nim: 'NVIDIA NIM', togetherai: 'Together AI', ollama: 'Ollama',
  agentrouter: 'AgentRouter', xai: 'xAI', fireworks: 'Fireworks',
  deepinfra: 'DeepInfra', novita: 'Novita AI', perplexity: 'Perplexity',
  moonshotai: 'Moonshot AI', upstage: 'Upstage', nebius: 'Nebius',
  github_models: 'GitHub Models', llmapi: 'LLM API', hyperbolic: 'Hyperbolic',
  sambanova: 'SambaNova',
}

function getProviderLabel(provider: string): string {
  return PROVIDER_LABELS[provider] || provider.replace(/_/g, ' ').replace(/\b\w/g, (l) => l.toUpperCase())
}

// ─── Finished-markdown renderer ──────────────────────────────────────
// Tokens stream in as plain text for speed; once the stream ends, the full
// reply is formatted here with styled code blocks (copy button) and
// horizontally-scrollable tables.

function CodeBlock({ children }: { children?: React.ReactNode }) {
  const ref = useRef<HTMLPreElement>(null)
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    const text = ref.current?.innerText ?? ''
    try { await navigator.clipboard.writeText(text) } catch { return }
    setCopied(true)
    setTimeout(() => setCopied(false), 1500)
  }
  return (
    <div className="group/code relative my-3 rounded-xl overflow-hidden border border-surface-700/40 bg-surface-950">
      <div className="flex items-center justify-between px-3 py-1.5 bg-surface-900/80 border-b border-surface-700/30">
        <span className="flex items-center gap-1.5">
          <span className="w-2 h-2 rounded-full bg-red-500/60" />
          <span className="w-2 h-2 rounded-full bg-amber-500/60" />
          <span className="w-2 h-2 rounded-full bg-emerald-500/60" />
        </span>
        <button
          onClick={copy}
          title="Copy code"
          className="flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider text-surface-500 hover:text-surface-200 transition-colors"
        >
          {copied ? <CheckIcon size={11} className="text-emerald-400" /> : <CopyIcon size={11} />}
          {copied ? 'Copied' : 'Copy'}
        </button>
      </div>
      <pre ref={ref} className="overflow-x-auto overscroll-contain touch-pan-x p-3.5 text-[12.5px] leading-relaxed font-mono text-surface-100">
        {children}
      </pre>
    </div>
  )
}

function MarkdownView({ content }: { content: string }) {
  return (
    <div className="chat-md prose prose-invert prose-sm max-w-none break-words prose-headings:text-surface-100 prose-p:text-surface-200 prose-li:text-surface-200 prose-strong:text-surface-100 prose-em:text-surface-200 prose-code:text-primary-300 prose-code:bg-surface-700/50 prose-code:px-1 prose-code:py-0.5 prose-code:rounded prose-code:text-[0.85em] prose-a:text-primary-400 prose-a:no-underline hover:prose-a:underline prose-li:marker:text-primary-400 prose-th:border-surface-700/60 prose-td:border-surface-700/40 prose-th:text-surface-200 prose-th:bg-surface-800/60 prose-td:text-surface-300 prose-table:text-sm prose-hr:border-surface-700/50 prose-blockquote:border-primary-500/40 prose-blockquote:text-surface-400">
      <Markdown
        components={{
          a: ({ href, children }: React.ComponentPropsWithoutRef<'a'>) => {
            const safe = href && /^(https?:|mailto:)/i.test(href) ? href : undefined
            return safe ? (
              <a href={safe} target="_blank" rel="noopener noreferrer nofollow">
                {children}
              </a>
            ) : (
              <span>{children}</span>
            )
          },
          pre: ({ children }: { children?: React.ReactNode }) => <CodeBlock>{children}</CodeBlock>,
          table: (props: React.ComponentPropsWithoutRef<'table'>) => (
            <div className="overflow-x-auto my-2 rounded-lg border border-surface-700/30">
              <table {...props} className="w-full" />
            </div>
          ),
        }}
      >
        {content}
      </Markdown>
    </div>
  )
}

export default function ChatInterface({
  systemPrompt,
  defaultModel = 'gpt-4o-mini',
  workspaceId,
  agentId,
  teamId,
  orchestratorId,
  onRunEvent,
  onRunDecision,
  runStatus,
  agentStatus,
  showProviderSelector = true,
  height = '500px',
  title = 'Chat',
  placeholder = 'Type a message...',
}: ChatInterfaceProps) {
  // Draft persistence (#451): unsent text survives tab switches and
  // reloads, keyed per workspace and chat target so one agent's
  // half-typed message never lands in another agent's box. Cleared
  // on send and on clearChat. History (#533) shares the keying.
  const draftTarget = agentId
    ? `agent:${agentId}`
    : teamId
      ? `team:${teamId}`
      : orchestratorId
        ? `orchestrator:${orchestratorId}`
        : 'plain'
  const draftKey = `agentos:chat-draft:${workspaceId ?? 'no-workspace'}:${draftTarget}`
  const historyKey = `agentos:chat-history:${workspaceId ?? 'no-workspace'}:${draftTarget}`
  const welcomeMessage = (): Message => ({
    id: 'welcome',
    role: 'assistant',
    content: systemPrompt
      ? `Ready! I'll use the system prompt you configured. Ask me anything.`
      : `Hello! I'm an AI assistant. Send me a message and I'll respond using the configured model.`,
  })
  const [restoredHistory] = useState(() => readChatHistory(historyKey))
  const [messages, setMessages] = useState<Message[]>(() =>
    restoredHistory.messages.length > 0 ? restoredHistory.messages : [welcomeMessage()],
  )
  const readDraft = (key: string): string => {
    try {
      return window.localStorage.getItem(key) ?? ''
    } catch {
      return ''
    }
  }
  const writeDraft = (key: string, value: string) => {
    try {
      if (value) window.localStorage.setItem(key, value)
      else window.localStorage.removeItem(key)
    } catch {
      // Storage full or blocked: the draft just does not persist.
    }
  }
  const [input, setInput] = useState(() => readDraft(draftKey))
  // Target switched under a mounted chat (tab switch): load that
  // target's draft. The previous one is already stored by onChange.
  const draftKeyRef = useRef(draftKey)
  useEffect(() => {
    if (draftKeyRef.current === draftKey) return
    draftKeyRef.current = draftKey
    setInput(readDraft(draftKey))
  }, [draftKey])
  // Target switched under a mounted chat: load that target's
  // history and session, never the previous agent's (#533).
  const historyKeyRef = useRef(historyKey)
  useEffect(() => {
    if (historyKeyRef.current === historyKey) return
    historyKeyRef.current = historyKey
    const restored = readChatHistory(historyKey)
    sessionIdRef.current = restored.sessionId
    setMessages(restored.messages.length > 0 ? restored.messages : [welcomeMessage()])
    // welcomeMessage reads systemPrompt only; the key change is the trigger.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [historyKey])
  const [selectedProvider, setSelectedProvider] = useState<string>('')
  const [selectedModel, setSelectedModel] = useState(defaultModel)
  // The reader picked a model by hand (select or free text): the
  // auto-pick below must not clobber it when the live list lands.
  const userPickedModel = useRef(false)
  const listRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLTextAreaElement>(null)
  // Stick-to-bottom: true only when the reader is already at the latest
  // message (they just sent one, or they scrolled down themselves). The
  // list used to force-scroll to the bottom on every render including
  // mount, so opening a chat with a long reply landed mid-message with
  // its start sliced off behind the header. Now the list never yanks on
  // mount, and stops following the stream the moment the reader scrolls
  // up to read.
  const stickRef = useRef(false)
  // assistant bubble currently being generated: pendingId drives the typing
  // dots (no tokens yet) and then the live caret-while-streaming render. A ref
  // mirrors it so async stream handlers never read a stale closure.
  const [pendingId, setPendingId] = useState<string | null>(null)
  const pendingRef = useRef<string | null>(null)
  const controllerRef = useRef<AbortController | null>(null)
  const [copiedId, setCopiedId] = useState<string | null>(null)
  // Persist the transcript as it settles (#533): the pending bubble
  // is not history yet, everything else is, receipt included, so a
  // reload shows the same conversation with its View trace links.
  useEffect(() => {
    writeChatHistory(historyKey, {
      messages: messages.filter((m) => m.id !== pendingId),
      sessionId: sessionIdRef.current,
    })
  }, [messages, pendingId, historyKey])
  // Agent chat goes through the runs API (same runner + trace store as the
  // execute endpoint), not the MCP gateway: one code path for every run.
  // The session id carries over between turns so history stays continuous.
  // Team and orchestrator chat are the same shape on their runs APIs,
  // which also accept a session id and return it on run_started, so
  // multi-turn team and orchestrator chat keep their session too.
  const isAgentChat = !!agentId && !!workspaceId
  const isTeamChat = !!teamId && !!workspaceId
  const isOrchestratorChat = !!orchestratorId && !!workspaceId
  const isRunChat = isAgentChat || isTeamChat || isOrchestratorChat
  const runKind: RunChatKind | null = isAgentChat
    ? 'agent'
    : isTeamChat
    ? 'team'
    : isOrchestratorChat
    ? 'orchestrator'
    : null
  const runTargetId = isAgentChat ? agentId : isTeamChat ? teamId : orchestratorId
  const sessionIdRef = useRef<string | null>(restoredHistory.sessionId)
  // The run currently streaming (or sync-falling-back) in this chat:
  // Stop posts its cancel, so the server run ends instead of the UI
  // only going quiet while the run keeps spending. Set on run_started
  // (or the sync fallback's run id), cleared on the terminal event or
  // when the send settles.
  const currentRunIdRef = useRef<string | null>(null)
  // A run parked at an approval gate: the bubble shows Approve /
  // Reject instead of an error, and the decision resumes the run
  // from its checkpoint through the runs continue endpoint.
  const [paused, setPaused] = useState<{ runId: string; msgId: string; tool?: string; detail?: string } | null>(null)
  const [deciding, setDeciding] = useState(false)
  const queryClient = useQueryClient()

  // A finished run moved the ledger (#431): budget, its breakdown
  // and the dashboard stats all read that ledger, so all three are
  // stale the moment a run ends. Prefix keys match the auth-scoped
  // budget and dashboard entries.
  const invalidateSpend = () => {
    invalidateSpendQueries(queryClient, workspaceId)
    // The finished chat run is also a new execution/run row (#523):
    // without this the Executions tab kept its pre-chat cache and
    // said "No runs yet" right after a successful chat.
    if (agentId) {
      queryClient.invalidateQueries({ queryKey: keys.agentExecutions(agentId) })
      if (workspaceId) queryClient.invalidateQueries({ queryKey: keys.agentRuns(workspaceId, agentId) })
    }
  }

  // The inspector can move the run on (its own Approve/Reject): if
  // the run is no longer paused out there, drop the bubble's buttons.
  useEffect(() => {
    if (paused && runStatus && runStatus !== 'paused' && runStatus !== 'awaiting_approval') {
      setPaused(null)
    }
  }, [runStatus, paused])

  const decidePausedRun = async (decision: 'approve' | 'reject') => {
    if (!paused || !runKind || !workspaceId || !runTargetId) return
    const { runId } = paused
    setDeciding(true)
    try {
      const result: RunDecisionResult | void = onRunDecision
        ? await onRunDecision(decision, runId)
        : await api
            .post(buildRunContinuePath(runKind, workspaceId, runTargetId, runId), { decision })
            .then((r) => r.data as RunDecisionResult)
      // A second approval gate parks the run again: keep the buttons.
      // Anything else clears them; the run moved on.
      if (!result || (result.status !== 'paused' && result.status !== 'awaiting_approval')) {
        setPaused(null)
      }
      if (result?.output) {
        setMessages((prev) => [...prev, { id: messageId('resp'), role: 'assistant', content: result.output as string, created_at: new Date().toISOString(), runId, usage: result.usage, durationMs: result.duration_ms ?? result.usage?.duration_ms }])
        onRunEvent?.({ type: 'run_completed', run_id: runId, status: result.status || 'completed', output: result.output, usage: result.usage, duration_ms: result.duration_ms })
      } else if (result?.error) {
        setMessages((prev) => [...prev, { id: messageId('err'), role: 'assistant', content: `Error: ${result.error}`, is_error: true, runId, usage: result.usage, durationMs: result.duration_ms ?? result.usage?.duration_ms }])
        onRunEvent?.({ type: 'run_failed', run_id: runId, status: result.status || 'failed', error: result.error, usage: result.usage, duration_ms: result.duration_ms })
      } else if (result?.status) {
        onRunEvent?.({
          type: result.status === 'completed' ? 'run_completed' : result.status === 'failed' ? 'run_failed' : 'run_paused',
          run_id: runId, status: result.status, usage: result.usage, duration_ms: result.duration_ms,
        })
      }
      invalidateSpend()
    } catch (err: unknown) {
      toast.error('Approval failed', apiErrorMessage(err))
    } finally {
      setDeciding(false)
    }
  }

  // If the chat unmounts mid-stream (tab switch), stop the request instead of
  // letting it mutate state that is no longer on screen.
  useEffect(() => () => controllerRef.current?.abort(), [])

  const {
    data: providers,
    isLoading: providersLoading,
    isError: providersError,
    refetch: refetchProviders,
  } = useQuery({
    queryKey: keys.providerConfigs,
    queryFn: () => api.get('/mcp/providers').then((r) => r.data),
    enabled: showProviderSelector,
  })

  // A workspace can carry its own provider keys (BYOK overrides), and
  // chat routes through those first. Merge them into the provider list
  // so chat is enabled when the workspace has a key even if the instance
  // list is empty, matching what the backend actually routes through.
  const {
    data: workspaceProviders,
    isError: workspaceProvidersError,
    refetch: refetchWorkspaceProviders,
  } = useQuery({
    queryKey: keys.workspaceProviders(workspaceId),
    queryFn: () => api.get(`/workspaces/${workspaceId}/providers`).then((r) => r.data),
    enabled: !!workspaceId && showProviderSelector,
    staleTime: 60_000,
  })

  const providerList: ProviderConfig[] = useMemo(() => {
    const byProvider = new Map<string, ProviderConfig>()
    const instanceList: ProviderConfig[] = Array.isArray(providers) ? providers : []
    for (const p of instanceList) byProvider.set(p.provider, p)
    const overrideList: { provider: string; is_active: boolean; default_model?: string | null; base_url?: string | null }[] =
      Array.isArray(workspaceProviders) ? workspaceProviders : []
    for (const o of overrideList) {
      const prev = byProvider.get(o.provider)
      byProvider.set(o.provider, {
        provider: o.provider,
        default_model: o.default_model ?? prev?.default_model ?? null,
        is_configured: o.is_active,
        base_url: o.base_url ?? prev?.base_url ?? null,
        created_at: prev?.created_at ?? '',
      })
    }
    return [...byProvider.values()].filter((p) => p.is_configured)
  }, [providers, workspaceProviders])

  // Model picker: the live /mcp/models list for the selected provider,
  // the same source the agent create form uses. No static map.
  const { data: modelList } = useQuery({
    queryKey: keys.mcpModels(selectedProvider),
    queryFn: () => api.get<ModelListResponse>('/mcp/models', { params: { provider: selectedProvider } }).then((r) => r.data),
    enabled: showProviderSelector && !!selectedProvider,
    staleTime: 5 * 60_000,
  })
  const apiModels: string[] = Array.isArray(modelList?.models)
    ? modelList.models.map((m) => m.model_name).filter(Boolean)
    : []

  // A failed fetch used to render exactly like "no provider configured",
  // so a blip during sign-in (or a cold dyno timeout) left the chat
  // dead with a message blaming the user's setup. Keep the three states
  // apart: loading, failed (retryable), and genuinely empty.
  const providersFailed = providersError || workspaceProvidersError
  const retryProviders = () => {
    void refetchProviders()
    if (workspaceId) void refetchWorkspaceProviders()
  }

  useEffect(() => {
    if (providerList.length > 0 && !selectedProvider) {
      const first = providerList[0]
      setSelectedProvider(first.provider)
      if (first.default_model) setSelectedModel(first.default_model)
      // No default: the auto-pick below takes the first live model
      // once /mcp/models answers for this provider.
    }
  }, [providerList, selectedProvider])

  // First live model wins when the provider names no default and the
  // reader has not picked one: the picker never offers a model the
  // provider cannot serve. A stale default once posted gpt-4o-mini
  // to Google, which rejected it and left a 0-token row in the ledger.
  useEffect(() => {
    if (!selectedProvider || apiModels.length === 0) return
    if (userPickedModel.current) return
    const config = providerList.find((p) => p.provider === selectedProvider)
    if (config?.default_model) return
    if (!apiModels.includes(selectedModel)) setSelectedModel(apiModels[0])
  }, [apiModels, selectedProvider, providerList, selectedModel])

  const handleProviderChange = (provider: string) => {
    setSelectedProvider(provider)
    userPickedModel.current = false
    const config = providerList.find((p) => p.provider === provider)
    if (config?.default_model) {
      setSelectedModel(config.default_model)
    }
    // No default: the auto-pick above takes the first live model once
    // the list for the new provider loads.
  }

  const handleListScroll = () => {
    const el = listRef.current
    if (!el) return
    // Within 80px of the bottom counts as "reading the latest".
    stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
  }

  useEffect(() => {
    // Follow new messages and the live stream only while pinned to the
    // bottom. Never scroll on mount: the first paint shows the top of
    // the conversation, not the middle of a long reply.
    if (!stickRef.current) return
    const el = listRef.current
    if (!el) return
    // scrollTo with options is missing in some test envs (jsdom) and
    // very old browsers; fall back to a plain scrollTop assignment.
    if (typeof el.scrollTo === 'function') {
      el.scrollTo({ top: el.scrollHeight, behavior: pendingId ? 'auto' : 'smooth' })
    } else {
      el.scrollTop = el.scrollHeight
    }
  }, [messages, pendingId])

  const sendMutation = useMutation({
    mutationFn: async (content: string) => {
      const chatMessages: { role: string; content: string }[] = []
      if (systemPrompt) chatMessages.push({ role: 'system', content: systemPrompt })
      for (const msg of messages) {
        // A stopped partial reply is shown to the reader, not fed
        // back as if the assistant had finished saying it.
        if (msg.id !== 'welcome' && !msg.is_error && !msg.stopped && msg.content) {
          chatMessages.push({ role: msg.role, content: msg.content })
        }
      }
      chatMessages.push({ role: 'user', content })

      const body: { model: string; messages: { role: string; content: string }[]; temperature: number; max_tokens: number; stream: boolean; workspace_id?: string } = {
        model: selectedModel,
        messages: chatMessages,
        temperature: 0.7,
        max_tokens: 2048,
        stream: true,
        ...(workspaceId ? { workspace_id: workspaceId } : {}),
      }

      const assistantId = messageId('resp')
      pendingRef.current = assistantId
      setPendingId(assistantId)
      setMessages((prev) => [...prev, { id: assistantId, role: 'assistant', content: '' }])

      // Stop-generation support: aborting this controller cancels the fetch
      // (the reader throws) and we finalize with whatever streamed so far.
      const controller = new AbortController()
      controllerRef.current = controller

      // Agent, team, and orchestrator chat stream from the runs APIs; the
      // plain chat keeps the MCP gateway stream. Same URL/body shape on
      // all of them, so the read loop below only branches on the event names.
      // The URL comes from the one streaming helper (api/streaming): no
      // page builds a stream URL by hand, so the /api/v1 prefix can never
      // double again the way it did before T2.
      const streamUrl = runKind
        ? buildRunStreamUrl(runKind, workspaceId!, runTargetId!)
        : buildMcpStreamUrl()
      const streamBody = isRunChat
        ? { input: content, mode: 'stream', ...(sessionIdRef.current ? { session_id: sessionIdRef.current } : {}) }
        : body

      // A failed fetch leaves response null, same as before.
      const response = await openStream(streamUrl, streamBody, controller.signal)

      if (!response?.ok || !response.body) {
        if (!controller.signal.aborted) {
          // Non-stream fallback only when the server path failed for real -
          // never when the user pressed Stop while connecting. Agent, team,
          // and orchestrator chat fall back to a sync run on the same API,
          // never the gateway. The fallback still reports the run to the inspector
          // as synthetic started/completed events, so a run that answered
          // without streaming still shows up with its id and usage.
          if (isRunChat) {
            const fallback = await api.post(buildRunPath(runKind!, workspaceId!, runTargetId!), { input: content, mode: 'sync', ...(sessionIdRef.current ? { session_id: sessionIdRef.current } : {}) })
            const data = fallback.data
            if (data.session_id) sessionIdRef.current = data.session_id
            if (data.run_id) currentRunIdRef.current = data.run_id
            const isPaused = data.status === 'paused' || data.status === 'awaiting_approval'
            if (onRunEvent && data.run_id) {
              onRunEvent({ type: 'run_started', run_id: data.run_id, session_id: data.session_id })
              onRunEvent({
                type: isPaused ? 'run_paused' : data.error ? 'run_failed' : 'run_completed',
                run_id: data.run_id, session_id: data.session_id,
                status: data.status || (data.error ? 'failed' : 'completed'),
                output: data.output, error: data.error, usage: data.usage,
              })
            }
            const respId = messageId('resp')
            const responseContent = isPaused
              ? 'Run paused — waiting for your approval.'
              : data.output || (data.error ? `Error: ${data.error}` : '(empty response)')
            if (isPaused && data.run_id) setPaused({ runId: data.run_id, msgId: respId })
            setMessages((prev) => [...prev, { id: respId, role: 'assistant', content: responseContent, created_at: new Date().toISOString(), runId: data.run_id ?? undefined, usage: data.usage, durationMs: data.duration_ms ?? data.usage?.duration_ms }])
          } else {
            const fallback = await api.post('/mcp/chat/completions', { ...body, stream: false })
            const data = fallback.data
            const responseContent = data.choices?.[0]?.message?.content || '(empty response)'
            setMessages((prev) => [...prev, { id: messageId('resp'), role: 'assistant', content: responseContent, created_at: new Date().toISOString(), usage: data.usage }])
          }
          invalidateSpend()
          setMessages((prev) => prev.filter((m) => m.id !== assistantId))
        } else {
          // Stopped while connecting, before any token (#451): keep
          // a Stopped bubble with Retry instead of dropping it.
          setMessages((prev) => prev.map((m) => m.id === assistantId ? { ...m, stopped: true, retryContent: content } : m))
        }
        pendingRef.current = null
        setPendingId(null)
        controllerRef.current = null
        currentRunIdRef.current = null
        return null
      }

      const reader = response.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''
      let streamError: string | null = null
      let pausedInfo: { runId: string; tool?: string; detail?: string } | null = null
      // A terminal event that arrived on the stream: when one did, the
      // inspector already moved on and there is nothing to reconcile.
      let terminalEventSeen = false
      // Final text from run_completed, when the run sends one. The
      // streamed deltas paint the bubble live, but the completed
      // output is authoritative: if a delta was lost or truncated,
      // the bubble ends up short with no recovery unless it is
      // reconciled with this.
      let completedOutput: string | null = null
      // Receipt from the terminal payload (#431), applied to the
      // bubble once the stream settles.
      let terminalReceipt: { runId?: string; usage?: RunUsage; durationMs?: number | null } | null = null

      const appendNow = (text: string) => {
        if (!text) return
        setMessages((prev) => prev.map((m) => m.id === assistantId ? { ...m, content: m.content + text } : m))
      }

      // Paint at most once per animation frame: incoming tokens accumulate in
      // a queue and flush together on the next rAF, so even very fast
      // providers render smoothly at 60fps instead of one React render per
      // token.
      let rafId: number | null = null
      let tokenQueue = ''
      const scheduleFlush = () => {
        if (rafId != null) return
        rafId = requestAnimationFrame(() => {
          rafId = null
          const chunk = tokenQueue
          tokenQueue = ''
          appendNow(chunk)
        })
      }
      const flushNow = () => {
        if (rafId != null) { cancelAnimationFrame(rafId); rafId = null }
        const chunk = tokenQueue
        tokenQueue = ''
        appendNow(chunk)
      }

      try {
        while (true) {
          const { done, value } = await reader.read()
          if (done) break
          buffer += decoder.decode(value, { stream: true })
          const frames = buffer.split('\n\n')
          buffer = frames.pop() ?? ''
          for (const frame of frames) {
            const line = frame.split('\n').find((l) => l.startsWith('data:'))
            if (!line) continue
            const payloadStr = line.slice(5).trim()
            if (!payloadStr) continue
            try {
              const payload = JSON.parse(payloadStr)
              if (isRunChat) {
                // Runs API events: RunStarted / ModelDelta / ToolCallStarted
                // / ToolCallCompleted / RunCompleted | RunFailed | RunPaused.
                // Every payload also goes to the inspector, which is what
                // turns the stream into a visible run: tool calls, tokens,
                // cost, and the run id. Team and orchestrator streams carry
                // the same event names (handoffs arrive as tool_call_completed).
                onRunEvent?.(payload as RunEvent)
                // Track the live run so Stop can cancel it server-side.
                if (payload.type === 'run_started' && payload.run_id) {
                  currentRunIdRef.current = payload.run_id
                } else if (
                  payload.type === 'run_completed' ||
                  payload.type === 'run_failed' ||
                  payload.type === 'run_paused'
                ) {
                  terminalEventSeen = true
                  currentRunIdRef.current = null
                  terminalReceipt = {
                    runId: payload.run_id ?? undefined,
                    usage: payload.usage,
                    durationMs: payload.duration_ms ?? payload.usage?.duration_ms,
                  }
                }
                if (payload.type === 'run_started' || payload.type === 'run_completed') {
                  if (payload.session_id) sessionIdRef.current = payload.session_id
                }
                if (payload.type === 'run_completed' && typeof payload.output === 'string' && payload.output) {
                  completedOutput = payload.output
                } else if (payload.type === 'model_delta') {
                  tokenQueue += payload.content || ''
                  scheduleFlush()
                } else if (payload.type === 'tool_call_completed' && payload.ok === false) {
                  streamError = `Tool ${payload.tool || 'call'} failed`
                } else if (payload.type === 'run_failed') {
                  streamError = payload.error || 'Run failed'
                } else if (payload.type === 'run_paused') {
                  // A paused run is not an error: it waits for an
                  // approval decision, answered in the bubble below.
                  // No error toast, no "Error:" bubble.
                  pausedInfo = {
                    runId: payload.run_id ?? '',
                    tool: payload.pending_approval?.tool,
                    detail: approvalDetail(payload.pending_approval),
                  }
                }
              } else if (payload.type === 'delta') {
                tokenQueue += payload.content
                scheduleFlush()
              } else if (payload.type === 'error') {
                streamError = payload.message
              }
            } catch { /* ignore malformed SSE lines */ }
          }
        }
      } catch (e: unknown) {
        if (controller.signal.aborted) {
          // User pressed Stop: keep whatever already streamed, no error.
        } else {
          streamError = apiErrorMessage(e, 'Stream interrupted')
        }
      }
      flushNow()

      // The runs API replays stored steps and waits at most 60s for a
      // live run to finish; a long orchestrator or team run outlives
      // that window, so the stream can end with no terminal event
      // while the run is still going. The chat already showed the
      // failure from a failed handoff, but the inspector only moves
      // on a terminal event, so it sat on Running for minutes after
      // the run had failed. Reconcile with the stored run instead:
      // poll the run row until it reaches a terminal state, then
      // report it exactly as if the event had streamed, so the
      // inspector, the bubble and the stored trace all agree. A stop,
      // or a terminal event that did arrive, skips this: the run is
      // either still the user's to watch or already reported.
      if (isRunChat && !terminalEventSeen && !controller.signal.aborted) {
        const runId = currentRunIdRef.current
        if (runId && runKind && workspaceId && runTargetId) {
          const runUrl = `${buildRunPath(runKind, workspaceId, runTargetId)}/${runId}`
          const terminal = await fetchRunTerminal(
            runUrl,
            () => controller.signal.aborted || currentRunIdRef.current !== runId,
          )
          if (terminal) {
            terminalReceipt = {
              runId,
              usage: terminal.usage,
              durationMs: terminal.duration_ms ?? terminal.usage?.duration_ms,
            }
            const status = terminal.status
            if (terminal.session_id) sessionIdRef.current = terminal.session_id
            if (status === 'completed') {
              if (typeof terminal.output === 'string' && terminal.output) {
                completedOutput = terminal.output
              }
              onRunEvent?.({
                type: 'run_completed', run_id: runId,
                session_id: terminal.session_id ?? undefined, status,
                output: terminal.output ?? undefined, usage: terminal.usage,
              })
            } else if (status === 'failed' || status === 'cancelled') {
              // The run-level error is the accurate one: it replaces
              // the handoff error the bubble already showed, if any.
              streamError = terminal.error_message || 'Run failed'
              onRunEvent?.({
                type: 'run_failed', run_id: runId,
                session_id: terminal.session_id ?? undefined, status,
                error: terminal.error_message ?? undefined, usage: terminal.usage,
              })
            } else if (status === 'paused' || status === 'awaiting_approval') {
              pausedInfo = { runId, tool: terminal.pending_approval?.tool, detail: approvalDetail(terminal.pending_approval) }
              onRunEvent?.({
                type: 'run_paused', run_id: runId,
                session_id: terminal.session_id ?? undefined, status,
                pending_approval: terminal.pending_approval ?? undefined,
                usage: terminal.usage,
              })
            }
            currentRunIdRef.current = null
          }
        }
      }

      if (completedOutput != null && !pausedInfo?.runId) {
        // Reconcile the bubble with the run's final output. The
        // streamed text stays as-is when the run sends no output
        // (or pauses for approval, which overwrites the bubble
        // with the pause notice below instead).
        const finalText = completedOutput
        setMessages((prev) => prev.map((m) => m.id === assistantId ? { ...m, content: finalText } : m))
      }

      if (pausedInfo?.runId) {
        const tool = pausedInfo.tool
        setPaused({ runId: pausedInfo.runId, msgId: assistantId, tool, detail: pausedInfo.detail })
        setMessages((prev) => prev.map((m) => m.id === assistantId ? {
          ...m,
          content: tool
            ? `Run paused. "${tool}" needs your approval before it runs.${pausedInfo.detail ? `\n\n${pausedInfo.detail}` : ''}`
            : 'Run paused. Waiting for your approval.',
        } : m))
      }

      if (controller.signal.aborted && !pausedInfo?.runId) {
        // Stopped (#451): keep whatever streamed, labelled Stopped
        // with a Retry. Before the first token the bubble is empty
        // but still stays, so the stop is visible and retryable
        // instead of the reply silently vanishing.
        setMessages((prev) => prev.map((m) => m.id === assistantId ? { ...m, stopped: true, retryContent: content } : m))
      }

      if (terminalReceipt) {
        const receipt = terminalReceipt
        setMessages((prev) => prev.map((m) => m.id === assistantId ? { ...m, runId: receipt.runId ?? m.runId, usage: receipt.usage ?? m.usage, durationMs: receipt.durationMs ?? m.durationMs } : m))
      }
      invalidateSpend()

      if (streamError) {
        // Provider failure (#493): same Retry/trace affordances as a
        // stopped message, not just a receipt and Copy.
        setMessages((prev) => prev.map((m) => m.id === assistantId ? { ...m, content: m.content || `Error: ${streamError}`, is_error: true, retryContent: content } : m))
        toast.error('Chat error', streamError)
      }
      pendingRef.current = null
      setPendingId(null)
      controllerRef.current = null
      currentRunIdRef.current = null
      return null
    },
    onSuccess: () => {
      pendingRef.current = null
      setPendingId(null)
    },
    onError: (err: unknown, content: string) => {
      invalidateSpend()
      const pid = pendingRef.current
      pendingRef.current = null
      setPendingId(null)
      currentRunIdRef.current = null
      const errorMsg = apiErrorMessage(err, 'Request failed')
      // A request that never reached the runs API still failed a run as
      // far as the inspector is concerned: report it, without a run id.
      if (isRunChat) onRunEvent?.({ type: 'run_failed', error: errorMsg })
      if (pid) {
        setMessages((prev) => prev.map((m) => m.id === pid ? { ...m, content: m.content || `Error: ${errorMsg}`, is_error: true, retryContent: content } : m))
      } else {
        setMessages((prev) => [...prev, { id: messageId('err'), role: 'assistant', content: `Error: ${errorMsg}`, is_error: true, retryContent: content }])
      }
      toast.error('Chat error', errorMsg)
    },
  })

  const sendContent = (content: string) => {
    if (!content || sendMutation.isPending) return
    stickRef.current = true
    setMessages((prev) => [...prev, { id: messageId('user'), role: 'user', content }])
    sendMutation.mutate(content)
  }

  const handleSend = () => {
    const content = input.trim()
    if (!content || sendMutation.isPending) return
    setInput('')
    writeDraft(draftKey, '')
    // A cleared input keeps a stale horizontal scroll offset in some
    // browsers, which shifts the placeholder left. Reset it so typed
    // text and the placeholder always start at the left padding.
    if (inputRef.current) { inputRef.current.scrollLeft = 0; inputRef.current.scrollTop = 0 }
    sendContent(content)
  }

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); handleSend() }
  }

  const stopGenerating = () => {
    controllerRef.current?.abort()
    // Aborting only stops the fetch: a team or orchestrator run keeps
    // going (and spending) on the server, and a sync-fallback run is
    // not on this controller at all. Cancel the server run too, for
    // the run kind in play. Best-effort: a run that already ended
    // answers 400, and the abort above already stopped the stream.
    const runId = currentRunIdRef.current
    if (runKind && workspaceId && runTargetId && runId) {
      currentRunIdRef.current = null
      // The inspector only moves on a run event, and an aborted
      // stream sends no terminal one (the reconcile poll skips
      // aborted streams), so it sat on Running after Stop while the
      // bubble said Stopped. Report the stop as the terminal event
      // it is, with the stored status when the cancel answer (or a
      // re-read after a 400) names one: a run that finished a beat
      // before the click stays completed, not cancelled.
      const reportStopped = (stored?: StoredRunTerminal | null) => {
        const status = stored?.status
        if (status === 'completed') {
          onRunEvent?.({ type: 'run_completed', run_id: runId, status, output: stored?.output ?? undefined, usage: stored?.usage, duration_ms: stored?.duration_ms })
        } else if (status === 'paused' || status === 'awaiting_approval') {
          onRunEvent?.({ type: 'run_paused', run_id: runId, status, pending_approval: stored?.pending_approval ?? undefined, usage: stored?.usage, duration_ms: stored?.duration_ms })
        } else {
          onRunEvent?.({
            type: 'run_failed', run_id: runId,
            status: status === 'failed' ? 'failed' : 'cancelled',
            error: stored?.error_message ?? undefined,
            usage: stored?.usage, duration_ms: stored?.duration_ms,
          })
        }
      }
      api
        .post(buildRunCancelPath(runKind, workspaceId, runTargetId, runId))
        .then((r) => reportStopped(r.data as StoredRunTerminal))
        .catch(async () => {
          // Already ended (400) or unreachable: re-read the stored
          // run once, and still report cancelled when even that
          // fails, so the inspector never stays on Running.
          try {
            const { data } = await api.get(`${buildRunPath(runKind, workspaceId, runTargetId)}/${runId}`)
            reportStopped(data as StoredRunTerminal)
          } catch {
            reportStopped(null)
          }
        })
    }
  }

  const clearChat = () => {
    setMessages([{ id: 'welcome', role: 'assistant', content: systemPrompt ? `Chat cleared! I'll still use your system prompt.` : `Chat cleared! Send a new message to start.` }])
    setInput('')
    writeDraft(draftKey, '')
    sessionIdRef.current = null
    writeChatHistory(historyKey, { messages: [], sessionId: null })
  }

  const handleCopy = (msgId: string, content: string) => {
    navigator.clipboard.writeText(content)
    setCopiedId(msgId)
    setTimeout(() => setCopiedId(null), 2000)
  }

  const hasProviders = providerList.length > 0
  // Agent, team, and orchestrator chat run on the agent's (or the
  // supervisor's) own provider/model, so the picker is hidden and the
  // input never waits on the provider list.
  const chatReady = isRunChat || hasProviders
  const currentConfig = providerList.find((p) => p.provider === selectedProvider)
  // Live models first; the configured default and the current pick stay
  // in the list so a selection never vanishes from its own dropdown.
  const availableModels = Array.from(new Set(
    [...apiModels, currentConfig?.default_model, selectedModel].filter((m): m is string => !!m),
  ))
  const isResponding = pendingId !== null
  const isGuest = useIsGuest()

  return (
    <div className={cn(
      'flex flex-col rounded-2xl overflow-hidden overscroll-contain max-h-[100dvh]',
      'bg-gradient-to-b from-surface-900/90 to-surface-900/70',
      'border border-surface-700/30',
      'shadow-[0_8px_40px_-12px_rgba(0,0,0,0.6),0_0_0_1px_rgba(255,255,255,0.03)]'
    )} style={{ height }}>
      {/* Header - compact: identity left, routing controls + clear right */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 sm:px-5 py-2.5 border-b border-surface-700/20 bg-surface-800/20">
        <div className="flex items-center gap-2.5 min-w-0 flex-1">
          <div className="w-8 h-8 rounded-xl bg-primary-500 text-[#111111] flex items-center justify-center flex-shrink-0">
            <BotIcon size={15} className="text-white" />
          </div>
          <div className="flex items-center gap-2 min-w-0">
            <span className="text-sm font-semibold text-surface-100 truncate">{title}</span>
            <span className="hidden md:flex items-center gap-1.5 text-[10px] font-medium text-surface-500">
              <span className={cn('w-1.5 h-1.5 rounded-full flex-shrink-0', isResponding ? 'bg-amber-400 animate-pulse' : agentStatus === 'paused' ? 'bg-amber-400' : agentStatus && agentStatus !== 'active' ? 'bg-surface-500' : 'bg-emerald-400')} />
              {isResponding ? 'Responding…' : agentStatus === 'paused' ? 'Paused' : agentStatus && agentStatus !== 'active' ? agentStatus : 'Ready'}
            </span>
          </div>
        </div>

        {hasProviders && !isRunChat && (
          <div className="flex items-center gap-1.5 min-w-0">
            {/* Provider */}
            <div className="relative flex-shrink-0 w-[130px]">
              <select
                value={selectedProvider}
                onChange={(e) => handleProviderChange(e.target.value)}
                aria-label="Provider"
                title={getProviderLabel(selectedProvider)}
                className="select-field"
              >
                {providerList.map((p) => (
                  <option key={p.provider} value={p.provider}>{getProviderLabel(p.provider)}</option>
                ))}
              </select>
            </div>
            <span className="text-surface-700 text-xs select-none flex-shrink-0">/</span>
            {/* Model: truncated names (deepseek/deepseek-v4-flash) show the
                full name on hover via title, and the field shrinks on
                phones instead of pushing the clear button onto its own row.
                No live list yet (still loading, or the provider has none
                registered) means free text, same as before. */}
            {apiModels.length > 0 ? (
              <div className="relative min-w-0 w-[150px] sm:w-[240px]">
                <select
                  value={selectedModel}
                  onChange={(e) => { userPickedModel.current = true; setSelectedModel(e.target.value) }}
                  aria-label="Model"
                  title={selectedModel}
                  className="select-field font-mono"
                >
                  {availableModels.map((m) => (
                    <option key={m} value={m}>{m}</option>
                  ))}
                </select>
              </div>
            ) : (
              <div className="w-[140px] flex-shrink-0">
                <input
                  type="text"
                  value={selectedModel}
                  onChange={(e) => { userPickedModel.current = true; setSelectedModel(e.target.value) }}
                  placeholder={currentConfig?.default_model || 'model name'}
                  aria-label="Model"
                  title={selectedModel}
                  className="input-field font-mono"
                />
              </div>
            )}
            <button onClick={clearChat} className="icon-btn flex-shrink-0" title="Clear chat">
              <Trash2Icon size={14} />
            </button>
          </div>
        )}
        {!hasProviders && (
          <button onClick={clearChat} className="icon-btn flex-shrink-0" title="Clear chat">
            <Trash2Icon size={14} />
          </button>
        )}
      </div>

      {/* Messages */}
      <div
        ref={listRef}
        onScroll={handleListScroll}
        data-testid="chat-messages"
        className="flex-1 min-h-0 overflow-y-auto overscroll-contain touch-pan-y px-4 sm:px-5 py-4 space-y-4"
      >
        {messages.map((msg, msgIndex) => (
          <div key={msg.id} className={cn('flex gap-3', msg.role === 'user' ? 'justify-end' : 'justify-start')}>
            {msg.role !== 'user' && (
              <div className={cn(
                'w-8 h-8 rounded-xl flex items-center justify-center flex-shrink-0 mt-0.5',
                msg.is_error ? 'bg-red-500/10 border border-red-500/20' : 'bg-primary-500/10 border border-primary-500/10'
              )}>
                {msg.is_error ? <span className="text-red-400 text-xs font-bold">!</span> : <BotIcon size={14} className="text-primary-400" />}
              </div>
            )}
            <div className="max-w-[85%] sm:max-w-[80%] flex flex-col min-w-0">
            <div className={cn(
              'px-4 py-3 rounded-2xl text-sm leading-relaxed break-words group/msg relative',
              msg.role === 'user'
                ? 'bg-primary-600/20 border border-primary-500/15 text-surface-100 rounded-br-md whitespace-pre-wrap'
                : msg.is_error
                ? 'bg-red-500/5 border border-red-500/10 text-red-300 rounded-bl-md whitespace-pre-wrap'
                : 'bg-surface-800/50 border border-surface-700/20 text-surface-200 rounded-bl-md'
            )}>
              {msg.role === 'user' || msg.is_error ? msg.content : msg.id === pendingId ? (
                // Pending bubble: typing dots until the first token, then the
                // raw text streams in with a caret. Markdown waits until the
                // stream finishes so every token renders instantly (GPT-style).
                msg.content === '' ? (
                  <div className="flex items-center gap-1.5 py-1" aria-label="Assistant is typing">
                    {[0, 1, 2].map((i) => (
                      <span
                        key={i}
                        className="w-1.5 h-1.5 rounded-full bg-primary-400/70 animate-bounce"
                        style={{ animationDelay: `${i * 150}ms` }}
                      />
                    ))}
                  </div>
                ) : (
                  <div className="whitespace-pre-wrap break-words">
                    {msg.content}
                    <span className="inline-block w-[2px] h-[1em] ml-0.5 align-[-0.15em] bg-primary-400/80 animate-pulse" />
                  </div>
                )
              ) : (
                <MarkdownView content={msg.content} />
              )}
              {/* Stopped reply (#451): partial text stays, labelled,
                  with a Retry that resends the last user message.
                  Copy above still works on the partial text. */}
              {(msg.stopped || msg.is_error) && pendingId !== msg.id && (
                <div className="mt-2 flex items-center gap-2">
                  <span className="text-[11px] font-medium text-surface-500" data-testid="chat-stopped-label">{msg.stopped ? 'Stopped' : 'Failed'}</span>
                  {msg.retryContent && (
                    <button
                      type="button"
                      onClick={() => sendContent(msg.retryContent as string)}
                      disabled={sendMutation.isPending || isResponding}
                      className="btn-secondary text-xs py-1 px-2.5 disabled:opacity-40"
                      data-testid="chat-retry"
                    >
                      Retry
                    </button>
                  )}
                  {msg.runId && (
                    <a
                      href={`/graphs?execution=${encodeURIComponent(msg.runId)}`}
                      className="btn-secondary text-xs py-1 px-2.5"
                      data-testid="chat-view-trace"
                    >
                      View trace
                    </a>
                  )}
                </div>
              )}
              {/* Paused run: approve or reject where you are, instead
                  of hunting for the button on another page. */}
              {paused && paused.msgId === msg.id && (
                <div className="mt-3 flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => decidePausedRun('approve')}
                    disabled={deciding}
                    className="btn-primary text-xs py-1.5 px-3 disabled:opacity-40"
                    data-testid="chat-run-approve"
                  >
                    Approve
                  </button>
                  <button
                    type="button"
                    onClick={() => decidePausedRun('reject')}
                    disabled={deciding}
                    className="btn-secondary text-xs py-1.5 px-3 disabled:opacity-40"
                    data-testid="chat-run-reject"
                  >
                    Reject
                  </button>
                </div>
              )}
              {/* Copy button for finished bot messages */}
              {msg.role === 'assistant' && msg.content && msg.id !== 'welcome' && pendingId !== msg.id && (
                <button
                  onClick={() => handleCopy(msg.id, msg.content)}
                  className="absolute top-2 right-2 opacity-0 group-hover/msg:opacity-100 group-focus-within/msg:opacity-100 icon-btn"
                  title="Copy message"
                >
                  {copiedId === msg.id ? <CheckIcon size={13} className="text-emerald-400" /> : <CopyIcon size={13} />}
                </button>
              )}
            </div>
            {msg.role === 'assistant' && pendingId !== msg.id && receiptText(msg) && (
              <p
                data-testid="chat-receipt"
                className="text-[11px] text-surface-500 tabular-nums mt-1 break-words"
                title={msg.runId ? `Run ${msg.runId}` : undefined}
              >
                {receiptText(msg)}
              </p>
            )}
            {/* Receipt actions (#533): every finished reply links to
                its trace and can resend the message that produced
                it, not only stopped or failed ones. Copy stays on
                the bubble. */}
            {msg.role === 'assistant' && msg.id !== 'welcome' && pendingId !== msg.id && !msg.stopped && !msg.is_error && (msg.runId || messages.slice(0, msgIndex).some((m) => m.role === 'user')) && (
              <div className="mt-1 flex items-center gap-2" data-testid="chat-receipt-actions">
                {msg.runId && (
                  <a
                    href={`/graphs?execution=${encodeURIComponent(msg.runId)}`}
                    className="text-[11px] font-medium text-primary-400 hover:text-primary-300 underline underline-offset-2"
                    data-testid="chat-view-trace"
                  >
                    View trace
                  </a>
                )}
                {(() => {
                  const lastUser = [...messages.slice(0, msgIndex)].reverse().find((m) => m.role === 'user')
                  return lastUser ? (
                    <button
                      type="button"
                      onClick={() => sendContent(lastUser.content)}
                      disabled={sendMutation.isPending || isResponding}
                      className="text-[11px] font-medium text-surface-400 hover:text-surface-200 underline underline-offset-2 disabled:opacity-40"
                      data-testid="chat-retry"
                    >
                      Retry
                    </button>
                  ) : null
                })()}
              </div>
            )}
            </div>
            {msg.role === 'user' && (
              <div className="w-8 h-8 rounded-xl bg-gradient-to-br from-surface-600 to-surface-700 flex items-center justify-center flex-shrink-0 mt-0.5">
                <UserIcon size={14} className="text-surface-300" />
              </div>
            )}
          </div>
        ))}
      </div>

      {/* Input Area */}
      <div className="border-t border-surface-700/20 bg-surface-800/15 p-3 sm:p-4 pr-20 sm:pr-20">
        {/* Guests never chat through the MCP gateway (it needs a signed-in
            account now): point them at the demo agents instead of leaving
            a dead "Configure a provider first" input. */}
        {isGuest && (
          <p className="text-xs text-surface-400 mb-3">
            Guest chat lives on the demo agents - try one in the{' '}
            <a href="/gallery" className="text-primary-400 hover:text-primary-300">Gallery</a>{' '}
            or on the <a href="/dashboard" className="text-primary-400 hover:text-primary-300">Dashboard</a>.
            Sign in to chat with your own agents.
          </p>
        )}
        {!isGuest && !chatReady && providersLoading && (
          <p className="text-xs text-surface-500 mb-2.5">Loading providers…</p>
        )}
        {!isGuest && !chatReady && !providersLoading && providersFailed && (
          <p className="text-xs text-surface-500 mb-2.5">
            Could not load providers. Check your connection and{' '}
            <button type="button" onClick={retryProviders} className="text-primary-400 hover:text-primary-300 font-medium underline underline-offset-2">
              try again
            </button>
            .
          </p>
        )}
        {!isGuest && !chatReady && !providersLoading && !providersFailed && (
          <p className="text-xs text-surface-500 mb-2.5">
            No provider configured yet.{' '}
            <Link to="/providers" className="text-primary-400 hover:text-primary-300 font-medium underline underline-offset-2">
              Configure a provider first
            </Link>{' '}
            to start chatting.
          </p>
        )}
        {/* Message input: min-w-0 lets the field shrink inside the flex
            row instead of overflowing it on narrow screens, and the dead
            pr-12 (the send button sits beside the field, not on top of
            it) is gone. The placeholder is one shade brighter so the
            first glyph stays readable next to the text caret. */}
        <div className="flex gap-2.5 items-end">
          <textarea
            ref={inputRef}
            value={input}
            onChange={(e) => { setInput(e.target.value); writeDraft(draftKey, e.target.value) }}
            onKeyDown={handleKeyDown}
            placeholder={agentStatus != null && agentStatus !== 'active' ? `Agent is ${agentStatus}. Activate it to chat.` : chatReady ? placeholder : 'Configure a provider first...'}
            className="flex-1 min-w-0 bg-surface-800/50 border border-surface-700/30 rounded-xl text-sm px-4 py-3 resize-none min-h-[44px] max-h-[120px] overscroll-contain touch-pan-y text-surface-100 placeholder:text-surface-500 focus:outline-none focus:border-primary-500/50 focus:ring-1 focus:ring-primary-500/20 transition-all hover:border-surface-600/50"
            rows={1}
            disabled={!chatReady || isGuest || (agentStatus != null && agentStatus !== 'active')}
          />
          <button
            onClick={isResponding ? stopGenerating : handleSend}
            disabled={!isResponding && (!input.trim() || sendMutation.isPending || !chatReady || isGuest || (agentStatus != null && agentStatus !== 'active'))}
            title={isResponding ? 'Stop generating' : 'Send message'}
            aria-label={isResponding ? 'Stop generating' : 'Send message'}
            className={cn(
              'flex items-center justify-center w-11 h-11 rounded-xl transition-all duration-150 flex-shrink-0',
              isResponding
                ? 'bg-gradient-to-br from-red-500 to-rose-600 text-white shadow-lg shadow-red-500/25 hover:shadow-red-500/40 hover:scale-105 active:scale-95'
                : input.trim() && !sendMutation.isPending && chatReady && !isGuest
                  ? 'btn-primary hover:scale-105 active:scale-95'
                  : 'bg-surface-700/40 text-surface-500 cursor-not-allowed'
            )}
          >
            {isResponding ? <StopIcon size={15} /> : <SendIcon size={16} />}
          </button>
        </div>
      </div>
    </div>
  )
}
