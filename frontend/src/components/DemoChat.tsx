import { useContext, useEffect, useRef, useState } from 'react'
import { QueryClientContext } from '@tanstack/react-query'
import { invalidateSpend } from '@/api/invalidateSpend'
import { Link } from 'react-router-dom'
import { demoChat, type DemoAgent, type DemoChatMessage } from '@/services/demo'
import Panel from '@/components/Panel'
import {
  ArrowDownIcon,
  BotIcon,
  CheckIcon,
  CopyIcon,
  EditIcon,
  RefreshCwIcon,
  SendIcon,
  StopIcon,
} from '@/components/Icons'
import { apiErrorDetail, apiErrorStatus, isAbortOrTimeoutError } from '../utils/apiError'
import { formatCostUsd } from '../utils/cost'
import { formatDurationMs } from '../utils/duration'

/** Guest chat with one published demo agent (P1: capped demo-provider chat).

 * Runs on the operator's env-configured demo key, 5 messages a minute /
 * 20 an hour per visitor, no tools, no stored history. When no demo key
 * is configured the backend answers 503 and this shows the honest state
 * instead of faking a reply. A guest can also paste their own provider
 * key for the session: it lives in sessionStorage only, is sent as a
 * header with each message, and is never stored on the server.
 *
 * Rendered in the shared Panel shell, chat variant: right panel that
 * expands on desktop, bottom sheet on phone. The composer draft is
 * kept per agent in sessionStorage so closing and reopening the panel
 * never eats a half-typed message; the conversation itself is not
 * saved anywhere.
 */
const BYOK_STORAGE_KEY = 'demo-byok-key'
const draftKey = (agentId: string) => `demo-chat-draft:${agentId}`

const GENERIC_SUGGESTIONS = [
  'What can you help with?',
  'Give me an example task you can do',
  'Summarize what you are set up for',
]

/** Starter prompts that match the agent (#560). Seeded try_samples
 * win; without them the agent name and description pick a set, so a
 * writing agent never opens with an order-status question. Only
 * support agents get the ORD-1234 sample, because the demo workspace
 * seeds that order for them. */
export function suggestionsForAgent(agent: Pick<DemoAgent, 'name' | 'description' | 'try_samples'>): string[] {
  if (agent.try_samples?.length) return agent.try_samples
  const hay = `${agent.name} ${agent.description || ''}`.toLowerCase()
  if (/support|order|refund|customer/.test(hay)) {
    return [
      'Where is my order ORD-1234, and what is your refund policy?',
      'My keyboard arrived damaged. What happens next?',
      ...GENERIC_SUGGESTIONS.slice(0, 1),
    ]
  }
  if (/writ|content|copy|blog|post/.test(hay)) {
    return [
      'Write a short launch post for a support agent.',
      'Rewrite this in plain words: Our solution leverages synergies.',
      'Give me three headline options for a product update.',
    ]
  }
  if (/code|review|dev|debug|sql/.test(hay)) {
    return [
      'Review this diff: def add(a,b): return a-b',
      'Explain what a race condition is, with a small example.',
      'Write a Python function that dedupes a list, order kept.',
    ]
  }
  if (/research|analyst|fact/.test(hay)) {
    return [
      'Research agent frameworks and cite every claim.',
      'Compare two ways to evaluate an AI agent.',
      ...GENERIC_SUGGESTIONS.slice(0, 1),
    ]
  }
  if (/data|number|statistic/.test(hay)) {
    return [
      'Summarize orders by city: Delhi 120, Mumbai 80, Delhi 30',
      'What is 18 percent of 250?',
      ...GENERIC_SUGGESTIONS.slice(0, 1),
    ]
  }
  if (/translat/.test(hay)) {
    return [
      'Translate to Hindi: Your order has shipped.',
      'Translate to Spanish: The meeting moved to Friday.',
      ...GENERIC_SUGGESTIONS.slice(0, 1),
    ]
  }
  if (/meeting|notes|action/.test(hay)) {
    return [
      'Notes: Priya owns launch by Friday. Budget approved. Make actions.',
      'Turn these notes into decisions and owners.',
      ...GENERIC_SUGGESTIONS.slice(0, 1),
    ]
  }
  if (/sales|outreach|email/.test(hay)) {
    return [
      'Draft a short outreach email for a support team lead.',
      'Write a follow-up after no reply in a week.',
      ...GENERIC_SUGGESTIONS.slice(0, 1),
    ]
  }
  return GENERIC_SUGGESTIONS
}

type ChatMessage = DemoChatMessage & {
  runId?: string | null
  totalTokens?: number
  costUsd?: number
  durationMs?: number | null
  status?: string
}

/** Receipt line shared by completed, stopped and failed runs (#466):
 * a run that spent tokens must say so in the chat, not only on the
 * dashboard later. */
function receiptText(status: string, m: { runId?: string | null; totalTokens?: number; costUsd?: number; durationMs?: number | null }): string {
  let text = status
  if (m.totalTokens != null || m.costUsd != null || m.durationMs != null || m.runId) text += ' Receipt'
  // Same order as the signed-in receipt: duration, tokens, cost, run.
  if (m.durationMs != null) text += ` · ${formatDurationMs(m.durationMs)}`
  if (m.totalTokens != null) text += ` · ${m.totalTokens.toLocaleString()} tokens`
  if (m.costUsd != null) text += ` · ${formatCostUsd(m.costUsd)}`
  if (m.runId) text += ` · run ${m.runId.slice(0, 8)}`
  else if (status === 'failed') text += ' · no run created'
  return text
}

/** True only when the server says no usable demo key is configured.
 * A provider outage (502/429/timeout) is not a missing key (#501):
 * it must not lock the composer or demand the guest's own key. */
export function isDemoKeyMissingError(message: string): boolean {
  const low = (message || '').toLowerCase()
  return low.includes('not configured with a usable provider key') || low.includes('no usable provider key') || low.includes('no provider key')
}

function prefersReducedMotion() {
  return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false
}

export default function DemoChat({
  agent,
  onClose,
  onRunComplete,
  initialMessage,
}: {
  agent: DemoAgent
  onClose: () => void
  /** Prefilled composer text (guest one-click ticket flow). */
  initialMessage?: string
  /** Fired after a completed run so the host page can refetch the
   * dashboard usage cards from the same ledger this reply came from. */
  onRunComplete?: () => void
}) {
  // Optional: DemoChat also renders standalone (tests, embeds)
  // without a QueryClientProvider; spend invalidation is best effort.
  const queryClient = useContext(QueryClientContext)
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [input, setInput] = useState(() => initialMessage || sessionStorage.getItem(draftKey(agent.id)) || '')
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [stopped, setStopped] = useState(false)
  const [keyMissing, setKeyMissing] = useState(false)
  const [ownKey, setOwnKey] = useState(() => sessionStorage.getItem(BYOK_STORAGE_KEY) || '')
  const [showKeyInput, setShowKeyInput] = useState(false)
  const [remaining, setRemaining] = useState<{ minute?: number; hour?: number } | null>(null)
  const [expanded, setExpanded] = useState(false)
  const [copiedIndex, setCopiedIndex] = useState<number | null>(null)
  // Live streamed partial + the run it belongs to (#466): Stop keeps
  // the partial as a stopped bubble with its run receipt.
  const [partial, setPartial] = useState('')
  const [lastReceipt, setLastReceipt] = useState<{ status: string; runId?: string | null; totalTokens?: number; costUsd?: number; durationMs?: number | null } | null>(null)
  const runIdRef = useRef<string | null>(null)
  const partialRef = useRef('')
  const [pinned, setPinned] = useState(true)

  const controllerRef = useRef<AbortController | null>(null)
  const stoppedRef = useRef(false)
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const composerRef = useRef<HTMLTextAreaElement | null>(null)
  const pinnedRef = useRef(true)
  pinnedRef.current = pinned

  // Draft survives close/reopen within the tab, per agent.
  useEffect(() => {
    if (input) sessionStorage.setItem(draftKey(agent.id), input)
    else sessionStorage.removeItem(draftKey(agent.id))
  }, [input, agent.id])

  // Composer grows with the text up to a cap, then scrolls inside.
  useEffect(() => {
    const el = composerRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`
  }, [input])

  const scrollToLatest = (smooth: boolean) => {
    const el = scrollRef.current
    if (!el) return
    if (typeof el.scrollTo === 'function') {
      el.scrollTo({
        top: el.scrollHeight,
        behavior: smooth && !prefersReducedMotion() ? 'smooth' : 'auto',
      })
    } else {
      el.scrollTop = el.scrollHeight
    }
  }

  // Autoscroll only while the reader is pinned to the bottom. If they
  // scrolled up to read, a new reply must not yank the view away;
  // the jump-to-latest pill appears instead.
  useEffect(() => {
    if (pinnedRef.current) scrollToLatest(true)
  }, [messages, sending])

  const onMessagesScroll = () => {
    const el = scrollRef.current
    if (!el) return
    setPinned(el.scrollHeight - el.scrollTop - el.clientHeight < 80)
  }

  const run = async (history: ChatMessage[], restoreOnFailure?: ChatMessage[]) => {
    setError(null)
    setStopped(false)
    setLastReceipt(null)
    setPartial('')
    partialRef.current = ''
    runIdRef.current = null
    setMessages(history)
    setSending(true)
    stoppedRef.current = false
    const controller = new AbortController()
    controllerRef.current = controller
    try {
      const key = ownKey.trim()
      const data = await demoChat(
        agent.id,
        history.slice(-10).map(({ role, content }) => ({ role, content })),
        key || undefined,
        controller.signal,
        (chunk) => {
          partialRef.current += chunk
          setPartial(partialRef.current)
        },
        (runId) => {
          runIdRef.current = runId
        },
      )
      const receipt = {
        runId: data.run_id ?? runIdRef.current,
        totalTokens: data.usage?.total_tokens,
        costUsd: data.cost_usd,
        durationMs: data.duration_ms ?? data.usage?.duration_ms,
      }
      if (data.remainingMinute != null || data.remainingHour != null) {
        setRemaining({ minute: data.remainingMinute, hour: data.remainingHour })
      }
      if (queryClient) invalidateSpend(queryClient)
      if (data.status && data.status !== 'completed') {
        // Failed or approval-parked run (#466): the terminal event
        // carried the receipt, so show it with the error instead of
        // leaving the spend visible only on the dashboard. Any
        // partial reply stays as a failed bubble.
        const status = data.status === 'awaiting_approval' || data.status === 'paused' ? 'paused' : 'failed'
        if (status === 'failed' && isDemoKeyMissingError(data.error || '')) setKeyMissing(true)
        setError(data.error || 'Demo chat failed. Try again.')
        setLastReceipt({ status, ...receipt })
        const partialText = data.choices?.[0]?.message?.content || partialRef.current
        setMessages(
          partialText
            ? [...history, { role: 'assistant' as const, content: partialText, status, ...receipt }]
            : (restoreOnFailure ?? history),
        )
        return
      }
      // A reply landed, so the demo key state is not missing any
      // more (#459): clear the flag or the composer stays locked
      // behind a stale 503. Keep the key field open if the reply
      // came through the guest's own key.
      if (key) setShowKeyInput(true)
      setKeyMissing(false)
      const reply = data.choices?.[0]?.message?.content || '(no reply)'
      setMessages([
        ...history,
        { role: 'assistant' as const, content: reply, status: 'completed', ...receipt },
      ])
      // Guest chat spend lands in the demo workspace ledger (#441):
      // mark usage stale here so every host page agrees, not only
      // the dashboard that remembered to pass onRunComplete.
      onRunComplete?.()
    } catch (err: unknown) {
      if (stoppedRef.current || (isAbortOrTimeoutError(err) && controller.signal.aborted)) {
        // The guest pressed stop: keep whatever streamed as a
        // stopped bubble with its run receipt (#466), say so
        // plainly, offer retry. Not an error state.
        setStopped(true)
        setLastReceipt({ status: 'stopped', runId: runIdRef.current })
        setMessages(
          partialRef.current
            ? [...history, { role: 'assistant' as const, content: partialRef.current, status: 'stopped', runId: runIdRef.current }]
            : (restoreOnFailure ?? history),
        )
      } else {
        const status = apiErrorStatus(err)
        const detail = apiErrorDetail(err) || 'Demo chat failed. Try again.'
        if (status === 503 && isDemoKeyMissingError(detail)) setKeyMissing(true)
        if (status === 429) {
          // Friendly cap message, not the raw server error. The cap is a
          // deployment setting, so no numbers are hardcoded here: the
          // server message carries the real limit for this deployment.
          setError(detail || 'Demo limit reached on the shared demo. Wait a bit and try again.')
        } else if (status === 503) {
          // Two different 503s: no key configured, or a configured
          // provider that did not answer. The server detail says which,
          // so show it instead of guessing no key every time.
          setError(
            detail && detail !== 'Demo chat failed. Please try again.'
              ? detail
              : 'Demo chat is unavailable: the configured provider did not answer.',
          )
        } else {
          setError(detail)
        }
        // Receipt even when the request died before a run existed
        // (#493): provider-not-configured used to show no receipt
        // at all, unlike every other failure.
        setLastReceipt({
          status: 'failed',
          runId: runIdRef.current,
          totalTokens: runIdRef.current ? undefined : 0,
          costUsd: runIdRef.current ? undefined : 0,
        })
        // The typed message stays in the thread, ready to retry.
        setMessages(restoreOnFailure ?? history)
      }
    } finally {
      setSending(false)
      setPartial('')
      partialRef.current = ''
      controllerRef.current = null
      composerRef.current?.focus({ preventScroll: true })
    }
  }

  const send = (textOverride?: string) => {
    const text = (textOverride ?? input).trim()
    if (!text || sending) return
    setInput('')
    setPinned(true)
    void run([...messages, { role: 'user' as const, content: text }])
  }

  const stop = () => {
    stoppedRef.current = true
    controllerRef.current?.abort()
  }

  const lastUserIndex = messages.map((m) => m.role).lastIndexOf('user')
  const lastIsUser = messages.length > 0 && messages[messages.length - 1].role === 'user'
  const lastIsAssistant =
    messages.length > 0 && messages[messages.length - 1].role === 'assistant'

  const retry = () => {
    if (sending || lastUserIndex === -1) return
    setPinned(true)
    if (lastIsAssistant) {
      // Regenerate: resend up to the last user message, keep the old
      // reply on screen if the new attempt fails or is stopped.
      void run(messages.slice(0, lastUserIndex + 1), messages)
    } else {
      void run(messages)
    }
  }

  const editLastUserMessage = () => {
    if (sending || lastUserIndex === -1) return
    setInput(messages[lastUserIndex].content)
    setMessages(messages.slice(0, lastUserIndex))
    setError(null)
    setStopped(false)
    composerRef.current?.focus({ preventScroll: true })
  }

  const copyMessage = async (index: number, content: string) => {
    try {
      await navigator.clipboard.writeText(content)
      setCopiedIndex(index)
      window.setTimeout(() => setCopiedIndex((c) => (c === index ? null : c)), 1600)
    } catch {
      // Clipboard can be unavailable (permissions, insecure origin);
      // the text is on screen and selectable either way.
    }
  }

  const saveOwnKey = (value: string) => {
    setOwnKey(value)
    if (value.trim()) sessionStorage.setItem(BYOK_STORAGE_KEY, value.trim())
    else sessionStorage.removeItem(BYOK_STORAGE_KEY)
  }

  // The composer stays typeable and retryable after any failure
  // (#501): a provider outage used to disable it with "add a key"
  // even though the demo key existed and Retry was the right move.
  const composerDisabled = false

  return (
    <Panel
      variant="chat"
      onClose={onClose}
      expanded={expanded}
      onToggleExpand={() => setExpanded((v) => !v)}
      ariaLabel={`Demo chat with ${agent.name}`}
      closeLabel="Close chat"
      panelTestId="demo-chat-panel"
      scrollBody={false}
      header={
        <div className="flex items-center gap-3 min-w-0">
          <div className="w-9 h-9 rounded-xl bg-primary-500/15 border border-primary-500/10 flex items-center justify-center flex-shrink-0">
            <BotIcon size={18} className="text-primary-400" />
          </div>
          <div className="min-w-0">
            <h2 className="font-semibold truncate">{agent.name}</h2>
            <p className="text-xs text-surface-500 truncate">
              Demo chat · {agent.model_provider}/{agent.model_name} · no tools
              {remaining?.minute != null && ` · ${remaining.minute} left this minute`}
              {remaining?.hour != null && ` · ${remaining.hour} left this hour`}
            </p>
          </div>
        </div>
      }
      footer={
        <div>
          <div className="flex items-end gap-2">
            <textarea
              ref={composerRef}
              data-autofocus
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault()
                  send()
                }
              }}
              placeholder={`Message ${agent.name}…`}
              maxLength={2000}
              rows={1}
              disabled={composerDisabled}
              aria-label={`Message ${agent.name}`}
              className="input-field flex-1 min-w-0 resize-none overflow-y-auto leading-5"
            />
            {sending ? (
              <button
                type="button"
                onClick={stop}
                className="btn-secondary px-3"
                aria-label="Stop generating"
              >
                <StopIcon size={16} />
                Stop
              </button>
            ) : (
              <button
                type="button"
                onClick={() => send()}
                disabled={!input.trim() || composerDisabled}
                className="btn-primary px-3"
                aria-label="Send message"
              >
                <SendIcon size={16} />
              </button>
            )}
          </div>
          {showKeyInput || keyMissing ? (
            <div className="pt-3">
              <input
                type="password"
                value={ownKey}
                onChange={(e) => saveOwnKey(e.target.value)}
                placeholder="Your provider key, for this session only"
                autoComplete="off"
                className="input-field"
              />
              <p className="text-[11px] text-surface-500 mt-1.5">
                {ownKey.trim()
                  ? 'Using your key for this chat. It lives only in this browser tab and is never saved on the server. Clear it to go back to the demo key.'
                  : keyMissing
                    ? 'The demo provider is unavailable right now, so paste your own provider key to chat. It lives only in this browser tab and is never saved on the server.'
                    : 'Paste your own provider key to use it instead of the demo key. It lives only in this browser tab and is never saved on the server.'}
              </p>
            </div>
          ) : (
            <button
              type="button"
              onClick={() => setShowKeyInput(true)}
              className="text-[11px] text-surface-500 hover:text-surface-300 mt-2 underline underline-offset-2"
            >
              Use your own provider key for this session instead
            </button>
          )}
          <p className="text-xs text-surface-500 mt-2 text-center">
            Guest demo · shared rate limit applies. The conversation is not saved;
            your draft stays in this tab only.
          </p>
        </div>
      }
    >
      <div className="relative flex-1 min-h-0 flex flex-col">
        <div
          ref={scrollRef}
          data-testid="demo-chat-messages"
          onScroll={onMessagesScroll}
          className="flex-1 min-h-0 overflow-y-auto overscroll-contain touch-pan-y space-y-3 px-5 py-4"
        >
          {messages.length === 0 && !error && (
            <div className="py-8">
              <p className="text-sm text-surface-500 text-center">
                Ask {agent.name} something. This is a read-only demo - the agent
                cannot change anything, and the conversation is not saved.
              </p>
              <div className="flex flex-wrap justify-center gap-2 mt-4">
                {suggestionsForAgent(agent).map((s) => (
                  <button
                    key={s}
                    type="button"
                    onClick={() => send(s)}
                    disabled={sending || composerDisabled}
                    className="btn-secondary text-xs"
                  >
                    {s}
                  </button>
                ))}
              </div>
            </div>
          )}
          {messages.map((m, i) => (
            <div key={i} className={`flex ${m.role === 'user' ? 'justify-end' : 'justify-start'}`}>
              <div className="max-w-[85%]">
                <div
                  className={`rounded-2xl px-3.5 py-2.5 text-sm whitespace-pre-wrap break-words ${
                    m.role === 'user'
                      ? 'bg-primary-500/20 text-surface-100'
                      : 'bg-surface-800/70 text-surface-200'
                  }`}
                >
                  {m.content}
                </div>
                {m.role === 'assistant' && (
                  <div className="flex items-center gap-2 mt-1">
                    <p
                      data-testid="demo-chat-usage"
                      className="text-[11px] text-surface-500 tabular-nums"
                      title={m.runId ? `Run ${m.runId}` : undefined}
                    >
                      {receiptText(m.status || 'completed', m)}
                    </p>
                    <button
                      type="button"
                      onClick={() => copyMessage(i, m.content)}
                      className="inline-flex items-center gap-1 text-[11px] text-surface-500 hover:text-surface-300"
                      aria-label="Copy reply"
                    >
                      {copiedIndex === i ? <CheckIcon size={12} /> : <CopyIcon size={12} />}
                      {copiedIndex === i ? 'Copied' : 'Copy'}
                    </button>
                    {i === messages.length - 1 && !sending && (
                      <button
                        type="button"
                        onClick={retry}
                        className="inline-flex items-center gap-1 text-[11px] text-surface-500 hover:text-surface-300"
                        aria-label="Retry last message"
                      >
                        <RefreshCwIcon size={12} />
                        Retry
                      </button>
                    )}
                  </div>
                )}
                {m.role === 'user' && i === lastUserIndex && !sending && (
                  <div className="flex justify-end mt-1">
                    <button
                      type="button"
                      onClick={editLastUserMessage}
                      className="inline-flex items-center gap-1 text-[11px] text-surface-500 hover:text-surface-300"
                      aria-label="Edit last message"
                    >
                      <EditIcon size={12} />
                      Edit
                    </button>
                  </div>
                )}
              </div>
            </div>
          ))}
          {sending && (
            <div className="flex justify-start" aria-live="polite">
              <div className="max-w-[85%] rounded-2xl px-3.5 py-2.5 bg-surface-800/70 text-sm text-surface-200 whitespace-pre-wrap break-words" data-testid="demo-chat-streaming">
                {partial || <span className="text-surface-400">Thinking…</span>}
              </div>
            </div>
          )}
          {stopped && !sending && (
            <div className="rounded-xl border border-surface-700/50 bg-surface-800/50 px-3.5 py-2.5 text-sm text-surface-300 flex flex-wrap items-center gap-2">
              <span className="flex-1 min-w-[10rem]">
                Stopped. Your message is still here.
                {lastReceipt && !lastIsAssistant && (
                  <span className="block text-[11px] text-surface-500 tabular-nums" data-testid="demo-chat-stopped-receipt">
                    {receiptText(lastReceipt.status, lastReceipt)}
                  </span>
                )}
              </span>
              {(lastIsUser || lastIsAssistant) && (
                <button type="button" onClick={retry} className="btn-secondary text-xs">
                  <RefreshCwIcon size={12} />
                  Retry
                </button>
              )}
            </div>
          )}
          {error && (
            <div
              role="alert"
              className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-sm text-amber-200"
            >
              {error}
              {lastReceipt && (
                <span className="block mt-1 text-[11px] tabular-nums opacity-80" data-testid="demo-chat-error-receipt">
                  {receiptText(lastReceipt.status, lastReceipt)}
                  {lastReceipt.runId && (
                    <>
                      {' · '}
                      <Link to={`/graphs?execution=${encodeURIComponent(lastReceipt.runId)}`} className="underline underline-offset-2" data-testid="demo-chat-view-trace">
                        View trace
                      </Link>
                    </>
                  )}
                </span>
              )}
              {keyMissing && (
                <span className="block mt-1">
                  <Link to="/login" className="font-semibold underline underline-offset-2">
                    Sign in
                  </Link>{' '}
                  and add your own provider key to chat instead.
                </span>
              )}
              <span className="mt-2 flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={() => copyMessage(-1, error)}
                  className="btn-secondary text-xs"
                  aria-label="Copy error"
                >
                  {copiedIndex === -1 ? <CheckIcon size={12} /> : <CopyIcon size={12} />}
                  {copiedIndex === -1 ? 'Copied' : 'Copy'}
                </button>
                {(lastIsUser || lastIsAssistant) && !sending && (
                  <button type="button" onClick={retry} className="btn-secondary text-xs">
                    <RefreshCwIcon size={12} />
                    Retry
                  </button>
                )}
              </span>
            </div>
          )}
        </div>
        {!pinned && messages.length > 0 && (
          <button
            type="button"
            onClick={() => {
              setPinned(true)
              scrollToLatest(true)
            }}
            className="btn-secondary text-xs absolute bottom-3 left-1/2 -translate-x-1/2 shadow-lg"
            aria-label="Jump to latest message"
          >
            <ArrowDownIcon size={12} />
            Jump to latest
          </button>
        )}
      </div>
    </Panel>
  )
}
