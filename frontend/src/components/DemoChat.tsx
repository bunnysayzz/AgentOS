import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { demoChat, type DemoAgent, type DemoChatMessage } from '@/services/demo'
import { XIcon, SendIcon, BotIcon } from '@/components/Icons'
import { apiErrorDetail, apiErrorStatus } from '../utils/apiError'

/** Guest chat with one published demo agent (P1: capped demo-provider chat).

 * Runs on the operator's env-configured demo key, 5 messages a minute /
 * 20 an hour per visitor, no tools, no stored history. When no demo key
 * is configured the backend answers 503 and this shows the honest state
 * instead of faking a reply. A guest can also paste their own provider
 * key for the session: it lives in sessionStorage only, is sent as a
 * header with each message, and is never stored on the server.
 */
const BYOK_STORAGE_KEY = 'demo-byok-key'

type ChatMessage = DemoChatMessage & {
  runId?: string | null
  totalTokens?: number
  costUsd?: number
}

export default function DemoChat({
  agent,
  onClose,
  onRunComplete,
}: {
  agent: DemoAgent
  onClose: () => void
  /** Fired after a completed run so the host page can refetch the
   * dashboard usage cards from the same ledger this reply came from. */
  onRunComplete?: () => void
}) {
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [keyMissing, setKeyMissing] = useState(false)
  const [ownKey, setOwnKey] = useState(() => sessionStorage.getItem(BYOK_STORAGE_KEY) || '')
  const [showKeyInput, setShowKeyInput] = useState(false)
  const [remaining, setRemaining] = useState<{ minute?: number; hour?: number } | null>(null)

  // Modal scroll lock: scrolling the chat must never scroll the page
  // behind it (wheel chaining on desktop, touch chaining on mobile).
  // Lock the body while open and restore the exact prior value on
  // close, so a page that was already locked stays locked.
  useEffect(() => {
    const previousOverflow = document.body.style.overflow
    const previousOverscroll = document.body.style.overscrollBehavior
    document.body.style.overflow = 'hidden'
    document.body.style.overscrollBehavior = 'none'
    return () => {
      document.body.style.overflow = previousOverflow
      document.body.style.overscrollBehavior = previousOverscroll
    }
  }, [])

  const send = async () => {
    const text = input.trim()
    if (!text || sending) return
    setInput('')
    setError(null)
    const next = [...messages, { role: 'user' as const, content: text }]
    setMessages(next)
    setSending(true)
    try {
      const key = ownKey.trim()
      const data = key
        ? await demoChat(agent.id, next.slice(-10), key)
        : await demoChat(agent.id, next.slice(-10))
      const reply = data.choices?.[0]?.message?.content || '(no reply)'
      setMessages([
        ...next,
        {
          role: 'assistant' as const,
          content: reply,
          runId: data.run_id ?? null,
          totalTokens: data.usage?.total_tokens,
          costUsd: data.cost_usd,
        },
      ])
      onRunComplete?.()
      if (data.remainingMinute != null || data.remainingHour != null) {
        setRemaining({ minute: data.remainingMinute, hour: data.remainingHour })
      }
    } catch (err: unknown) {
      const status = apiErrorStatus(err)
      const detail = apiErrorDetail(err) || 'Demo chat failed. Try again.'
      if (status === 503) setKeyMissing(true)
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
      setMessages(next)
    } finally {
      setSending(false)
    }
  }

  const saveOwnKey = (value: string) => {
    setOwnKey(value)
    if (value.trim()) sessionStorage.setItem(BYOK_STORAGE_KEY, value.trim())
    else sessionStorage.removeItem(BYOK_STORAGE_KEY)
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4 overscroll-contain touch-none"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={`Demo chat with ${agent.name}`}
        data-testid="demo-chat-panel"
        className="w-full max-w-lg solid-panel p-6 flex flex-col max-h-[calc(100dvh-2rem)] overscroll-contain touch-auto"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3 mb-1">
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-9 h-9 rounded-xl bg-primary-500/15 border border-primary-500/10 flex items-center justify-center flex-shrink-0">
              <BotIcon size={18} className="text-primary-400" />
            </div>
            <div className="min-w-0">
              <h2 className="font-semibold truncate">{agent.name}</h2>
              <p className="text-xs text-surface-500 truncate">
                Demo chat · {agent.model_provider}/{agent.model_name} · shared demo limit, no tools
              </p>
            </div>
          </div>
          <button onClick={onClose} className="p-1.5 rounded-lg text-surface-500 hover:text-surface-200 hover:bg-surface-800 transition-all flex-shrink-0" aria-label="Close chat">
            <XIcon size={18} />
          </button>
        </div>

        <div
          data-testid="demo-chat-messages"
          className="flex-1 min-h-0 overflow-y-auto overscroll-contain touch-pan-y space-y-3 py-4"
        >
          {messages.length === 0 && !error && (
            <p className="text-sm text-surface-500 text-center py-8">
              Ask {agent.name} something. This is a read-only demo - the agent
              cannot change anything, and the conversation is not saved.
            </p>
          )}
          {messages.map((m, i) => (
            <div key={i} className={`flex ${m.role === 'user' ? 'justify-end' : 'justify-start'}`}>
              <div className="max-w-[85%]">
                <div
                  className={`rounded-2xl px-3.5 py-2.5 text-sm whitespace-pre-wrap ${
                    m.role === 'user'
                      ? 'bg-primary-500/20 text-surface-100'
                      : 'bg-surface-800/70 text-surface-200'
                  }`}
                >
                  {m.content}
                </div>
                {m.role === 'assistant' && (m.totalTokens != null || m.costUsd != null || m.runId) && (
                  <p data-testid="demo-chat-usage" className="text-[11px] text-surface-500 mt-1 tabular-nums">
                    completed
                    {m.totalTokens != null && ` · ${m.totalTokens.toLocaleString()} tokens`}
                    {m.costUsd != null && ` · $${m.costUsd.toFixed(6)}`}
                    {m.runId && ` · run ${m.runId.slice(0, 8)}`}
                  </p>
                )}
              </div>
            </div>
          ))}
          {sending && (
            <div className="flex justify-start">
              <div className="rounded-2xl px-3.5 py-2.5 bg-surface-800/70 text-sm text-surface-400">Thinking…</div>
            </div>
          )}
          {error && (
            <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-sm text-amber-200">
              {error}
              {keyMissing && (
                <span className="block mt-1">
                  <Link to="/login" className="font-semibold underline underline-offset-2">
                    Sign in
                  </Link>{' '}
                  and add your own provider key to chat instead.
                </span>
              )}
            </div>
          )}
        </div>

        <div className="flex items-center gap-2 pt-3 border-t border-surface-700/30">
          <input
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') send()
            }}
            placeholder={`Message ${agent.name}…`}
            maxLength={2000}
            disabled={sending || (keyMissing && !ownKey.trim())}
            className="input-field flex-1 min-w-0"
          />
          <button onClick={send} disabled={!input.trim() || sending || (keyMissing && !ownKey.trim())} className="btn-primary px-3 py-2" aria-label="Send message">
            <SendIcon size={16} />
          </button>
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
                : 'The demo provider is unavailable right now, so paste your own provider key to chat. It lives only in this browser tab and is never saved on the server.'}
            </p>
          </div>
        ) : (
          <button onClick={() => setShowKeyInput(true)} className="text-[11px] text-surface-500 hover:text-surface-300 mt-2 underline underline-offset-2">
            Use your own provider key for this session instead
          </button>
        )}
        <p className="text-xs text-surface-500 mt-2 text-center">
          Guest demo · shared rate limit applies. Nothing you type is saved.
          {remaining?.minute != null && ` ${remaining.minute} left this minute.`}
        </p>
      </div>
    </div>
  )
}
