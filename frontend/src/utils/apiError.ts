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

/** String `detail` from a FastAPI error response, if the error has one. */
export function apiErrorDetail(error: unknown): string | undefined {
  const detail: unknown = asAxiosLike(error)?.response?.data?.detail
  return typeof detail === 'string' ? detail : undefined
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
    return { source, status: 429, message: QUOTA_MESSAGE }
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
