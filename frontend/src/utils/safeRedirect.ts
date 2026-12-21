/**
 * Same-origin redirect guard for ?next= / ?redirect= params.
 *
 * Only plain internal paths pass. Protocol-relative (//evil),
 * backslash (\\evil, /\\evil), scheme (https:), control-char and
 * whitespace tricks all fail closed to null: browsers normalize
 * several of those into cross-origin navigations.
 */
export function safeRedirectPath(raw: string | null | undefined): string | null {
  if (!raw) return null
  const value = raw.trim()
  if (value !== raw) return null
  if (!value.startsWith('/')) return null
  if (value.startsWith('//') || value.startsWith('/\\')) return null
  if (value.includes('\\')) return null
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001f\u007f]/.test(value)) return null
  try {
    const url = new URL(value, 'https://agentos.invalid')
    if (url.origin !== 'https://agentos.invalid') return null
    return `${url.pathname}${url.search}${url.hash}`
  } catch {
    return null
  }
}
