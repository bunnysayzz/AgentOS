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
 * itself, so it is dropped. */
export function describeFailure(source: string, error: unknown): FailureDetail {
  // An aborted or timed-out request never got a server answer, so there
  // is no status and no server message to show: the raw error text
  // ("The user aborted a request.", "timeout of 10000ms exceeded")
  // says nothing useful. Say it timed out and the server may still be
  // waking up instead.
  if (isAbortOrTimeoutError(error)) {
    return { source, message: 'The request timed out. The server may still be waking up, try again.' }
  }
  const status = apiErrorStatus(error)
  let message = apiErrorDetail(error) || errorMessage(error)
  if (!message) {
    const response = (error as { response?: unknown })?.response
    if (response && typeof response === 'object') {
      const errors = (response as { errors?: unknown }).errors
      if (Array.isArray(errors)) {
        const first = errors.find(
          (e) =>
            typeof e === 'object' &&
            e !== null &&
            typeof (e as { message?: unknown }).message === 'string',
        ) as { message: string } | undefined
        if (first) message = first.message
      }
    }
  }
  if (message && GENERIC_AXIOS_MESSAGE_RE.test(message)) message = undefined
  return { source, status, message }
}

/** True when the failure is the daily quota running out: a 429, or the
 * server saying so in its message. A bare 503 on its own is not one:
 * it can also be a cold dyno or a deploy. */
export function isQuotaFailure(detail: FailureDetail): boolean {
  return detail.status === 429 || /quota/i.test(detail.message ?? '')
}
