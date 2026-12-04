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
