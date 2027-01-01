/**
 * Error helpers for API call sites. Axios errors are duck-typed (an object
 * with a `response` field) rather than `instanceof AxiosError` on purpose:
 * tests mock axios failures as plain objects, and the old `err?.response?...`
 * reads accepted those too. Behaviour matches the old reads exactly.
 */

interface AxiosLike {
  response?: {
    data?: { detail?: unknown }
    status?: number
  }
}

function asAxiosLike(error: unknown): AxiosLike | undefined {
  if (typeof error !== 'object' || error === null) return undefined
  const response = (error as { response?: unknown }).response
  if (typeof response !== 'object' || response === null) return undefined
  return error as AxiosLike
}

/** Human label for a validation field name: monthly_limit_usd reads
 * as "Monthly limit", email as "Email". */
function fieldLabel(field: string): string {
  const words = field.replace(/_usd$/, '').replace(/_/g, ' ').trim()
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : 'Value'
}

interface ValidationItem {
  loc?: unknown
  msg?: unknown
}

/** Field-level validation messages from a FastAPI 422 body, keyed by
 * the raw field name (last `loc` segment) so forms can attach each
 * message to its input. Empty object when the error is not a 422. */
export function apiFieldErrors(error: unknown): Record<string, string> {
  const detail: unknown = asAxiosLike(error)?.response?.data?.detail
  if (!Array.isArray(detail)) return {}
  const out: Record<string, string> = {}
  for (const item of detail as ValidationItem[]) {
    if (typeof item !== 'object' || item === null) continue
    const msg = typeof item.msg === 'string' ? item.msg : undefined
    if (!msg) continue
    const loc = Array.isArray(item.loc) ? item.loc : []
    const field = [...loc].reverse().find((part) => typeof part === 'string') as
      | string
      | undefined
    const key = field && !['body', 'query', 'path'].includes(field) ? field : '_form'
    if (!out[key]) out[key] = msg
  }
  return out
}

/** One readable line for a FastAPI 422 validation list, e.g.
 * "Monthly limit: Input should be greater than or equal to 0".
 * Capped at three fields so a toast stays a sentence, not a dump. */
export function formatValidationDetail(detail: unknown): string | undefined {
  if (!Array.isArray(detail)) return undefined
  const parts: string[] = []
  for (const item of detail as ValidationItem[]) {
    if (typeof item !== 'object' || item === null) continue
    const msg = typeof item.msg === 'string' ? item.msg : undefined
    if (!msg) continue
    const loc = Array.isArray(item.loc) ? item.loc : []
    const field = [...loc].reverse().find((part) => typeof part === 'string') as
      | string
      | undefined
    parts.push(
      field && !['body', 'query', 'path'].includes(field)
        ? `${fieldLabel(field)}: ${msg}`
        : msg,
    )
  }
  if (!parts.length) return undefined
  const shown = parts.slice(0, 3).join('; ')
  return parts.length > 3 ? `${shown}; and ${parts.length - 3} more` : shown
}

/** `detail` from a FastAPI error response as display text: a plain
 * string detail as-is, a 422 validation list formatted field by
 * field (#439: dropping the list left only "Update failed"). */
export function apiErrorDetail(error: unknown): string | undefined {
  const detail: unknown = asAxiosLike(error)?.response?.data?.detail
  if (typeof detail === 'string') return detail
  return formatValidationDetail(detail)
}

/** HTTP status from an Axios error, if it has one. */
export function apiErrorStatus(error: unknown): number | undefined {
  const status = asAxiosLike(error)?.response?.status
  return typeof status === 'number' ? status : undefined
}

/** Message of an Error, or undefined for anything else. */
export function errorMessage(error: unknown): string | undefined {
  return error instanceof Error ? error.message : undefined
}

/** `code` of a Firebase-style error object, or ''. */
export function errorCode(error: unknown): string {
  if (typeof error === 'object' && error !== null && 'code' in error) {
    const code: unknown = (error as { code?: unknown }).code
    return typeof code === 'string' ? code : ''
  }
  return ''
}

/** One failed request, described the way the dashboard error card
 * shows it: which request, the HTTP status, and the server's own
 * message. Plain words, no stack trace, no raw JSON. */
export interface FailureDetail {
  source: string
  status?: number
  message?: string
}

/** Short human message for a Firestore quota hit. The free Spark
 * plan's daily quota resets at 13:30 IST (Blaze upgrade declined),
 * so a quota failure is temporary and has to say when data is back.
 * The backend sends the same wording; this is the fallback when the
 * failure arrives without a server message. */
export const QUOTA_MESSAGE = 'Daily quota exhausted. Your data is back at 13:30 IST.'

/** Quota message naming the actual next reset date (#553): plain
 * "back at 13:30 IST" reads as today even after 13:30 IST passed,
 * when the real reset is tomorrow. Computed in IST regardless of
 * the viewer's timezone. */
export function quotaMessage(now: Date = new Date()): string {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kolkata',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(now)
  const get = (t: string) => Number(parts.find((p) => p.type === t)?.value ?? 0)
  let reset = Date.UTC(get('year'), get('month') - 1, get('day'))
  const pastReset = get('hour') * 60 + get('minute') >= 13 * 60 + 30
  if (pastReset) reset += 24 * 60 * 60 * 1000
  const date = new Date(reset).toLocaleDateString('en-GB', {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    timeZone: 'UTC',
  })
  return `Daily quota exhausted. Your data is back ${pastReset ? 'tomorrow' : 'today'}, ${date} at 13:30 IST.`
}

/** The typed quota code the backend puts on GraphQL errors
 * (extensions.code) when a resolver hits Firestore quota. */
export const QUOTA_ERROR_CODE = 'QUOTA_EXHAUSTED'

/** First GraphQL error object on a graphql-request failure, if any. */
function graphQLErrorObject(error: unknown): { message?: unknown; extensions?: { code?: unknown } } | undefined {
  const response = (error as { response?: unknown })?.response
  if (!response || typeof response !== 'object') return undefined
  const errors = (response as { errors?: unknown }).errors
  if (!Array.isArray(errors)) return undefined
  const first = errors.find(
    (e) => typeof e === 'object' && e !== null,
  ) as { message?: unknown; extensions?: { code?: unknown } } | undefined
  return first
}

/** True when the failure is the daily quota running out: the
 * backend's typed QUOTA_EXHAUSTED GraphQL code, or the server saying
 * so in its own (already sanitized) message. A bare HTTP 429 is NOT
 * enough: the per-IP rate limiter also answers 429 ("Too many
 * requests..."), and that is not a quota outage. */
export function isQuotaError(error: unknown): boolean {
  if (graphQLErrorObject(error)?.extensions?.code === QUOTA_ERROR_CODE) return true
  const detail = apiErrorDetail(error)
  if (detail && /quota/i.test(detail)) return true
  const gqlMessage = graphQLErrorObject(error)?.message
  return typeof gqlMessage === 'string' && /quota/i.test(gqlMessage)
}

/** True when a message is safe to show on screen: short, plain words,
 * no JSON, no GraphQL query text, no variables, no request dump.
 * graphql-request builds its ClientError message as
 * "GraphQL Error (Code: 500): {\"response\": {...}, \"request\":
 * {\"query\": \"...\", \"variables\": {...}}}", which is exactly the raw
 * dump the dashboard used to render. Anything shaped like that (or
 * longer than a sentence) is never display text. */
export function isSafeDisplayMessage(message: string): boolean {
  if (!message || message.length > 200) return false
  if (message.includes('{') || message.includes('}')) return false
  if (/graphql error/i.test(message)) return false
  if (/variables/i.test(message)) return false
  if (/\bquery\b/i.test(message) && /workspaceid/i.test(message)) return false
  return true
}

const GENERIC_AXIOS_MESSAGE_RE = /^Request failed with status code \d+$/

/** True when the error is a request that never got an answer because it
 * was aborted or timed out: the GraphQL client aborts at 10s, axios
 * times out, and both surface as a bare "aborted" with no status. */
export function isAbortOrTimeoutError(error: unknown): boolean {
  if (typeof error !== 'object' || error === null) return false
  const name = (error as { name?: unknown }).name
  if (name === 'AbortError' || name === 'TimeoutError') return true
  const code = (error as { code?: unknown }).code
  if (code === 'ECONNABORTED' || code === 'ERR_CANCELED') return true
  const message = error instanceof Error ? error.message : ''
  return /timeout of \d+ms exceeded/i.test(message) || /aborted/i.test(message)
}
/** Describe one failed request for display: the HTTP status when the
 * server answered, and the server's own message (FastAPI `detail`,
 * GraphQL `errors[0].message`, or the error's message). A bare axios
 * "Request failed with status code N" adds nothing next to the status
 * itself, so it is dropped. A quota failure always reads as the short
 * reset-time message, never as whatever the transport wrapped it in.
 * Raw GraphQL client errors are never shown: their message embeds the
 * full query text and variables, and rendering it is the dump the
 * dashboard showed on Dec 9. */
export function describeFailure(source: string, error: unknown): FailureDetail {
  // An aborted or timed-out request never got a server answer, so there
  // is no status and no server message to show: the raw error text
  // ("The user aborted a request.", "timeout of 10000ms exceeded")
  // says nothing useful. Say it timed out and the server may still be
  // waking up instead.
  if (isAbortOrTimeoutError(error)) {
    return { source, message: 'The request timed out. The server may still be waking up, try again.' }
  }
  // Quota first: the message is the short reset-time line, the status
  // is 429 even when the failure arrived as a GraphQL 200-with-errors
  // (no HTTP status to read there).
  if (isQuotaError(error)) {
    return { source, status: 429, message: quotaMessage() }
  }
  const status = apiErrorStatus(error)
  // Raw auth details read like an API manual ("Not authenticated.
  // Provide a Bearer token..."). On screen that is a dead end, so say
  // what the person can do instead.
  if (status === 401) {
    return { source, status, message: 'Sign in to see this. Guests can browse the demo, but this part needs an account.' }
  }
  if (status === 403) {
    return { source, status, message: 'This is read-only for guests. Sign in with an account that has access to change it.' }
  }
  const detail = apiErrorDetail(error)
  let message = detail && isSafeDisplayMessage(detail) ? detail : undefined
  if (!message) {
    const gqlMessage = graphQLErrorObject(error)?.message
    if (typeof gqlMessage === 'string' && isSafeDisplayMessage(gqlMessage)) {
      message = gqlMessage
    }
  }
  if (!message) {
    // Last resort: the error's own message, but only when it is short
    // plain words. A graphql-request ClientError message is rejected
    // here: it carries the query document and variables.
    const raw = errorMessage(error)
    if (raw && isSafeDisplayMessage(raw)) message = raw
  }
  if (message && GENERIC_AXIOS_MESSAGE_RE.test(message)) message = undefined
  return { source, status, message }
}

/** True when the failure is the daily quota running out: the server
 * said so in its message. The status alone is not enough: the per-IP
 * rate limiter also answers 429, and that is not a quota outage. */
export function isQuotaFailure(detail: FailureDetail): boolean {
  return /quota/i.test(detail.message ?? '')
}

/** A message as a finished sentence: adds the full stop when the
 * server text ends without one, so "...(HTTP 429)" followed by the
 * next sentence never reads as one run-on (#470). */
export function ensureSentence(text: string): string {
  const trimmed = text.trim()
  if (!trimmed) return trimmed
  return /[.!?…]$/.test(trimmed) ? trimmed : `${trimmed}.`
}
