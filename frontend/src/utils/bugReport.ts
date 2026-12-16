/** Bug report context and the GitHub issue link built from it.
 *
 * The context is deliberately boring: version, page path, browser,
 * workspace role. No email, no workspace name or id, no tokens, no
 * keys, nothing from the page content. The user sees the exact text
 * before anything opens, and can copy it instead of filing. */

export interface BugReportContext {
  version: string
  page: string
  browser: string
  role: string
}

export const GITHUB_ISSUES_URL = 'https://github.com/bunnysayzz/AgentOS/issues'
export const GITHUB_NEW_ISSUE_URL = `${GITHUB_ISSUES_URL}/new`
export const GITHUB_SECURITY_URL =
  'https://github.com/bunnysayzz/AgentOS/security/advisories/new'

/** Strip anything that could carry an id or secret out of a path:
 * UUIDs and long hex or token-like segments become :id, and the query
 * string goes entirely (it can carry invite or reset tokens). */
export function safePagePath(pathname: string): string {
  return pathname
    .split('/')
    .map((seg) =>
      /^[0-9a-f]{8}-[0-9a-f-]{27,}$/i.test(seg) || /^[A-Za-z0-9_-]{24,}$/.test(seg)
        ? ':id'
        : seg,
    )
    .join('/')
}

export function buildBugReportBody(ctx: BugReportContext, description: string): string {
  return [
    '## What happened',
    description.trim() || '(describe the bug here)',
    '',
    '## Context (filled in by AgentOS, no secrets)',
    `- Version: ${ctx.version}`,
    `- Page: ${ctx.page}`,
    `- Browser: ${ctx.browser}`,
    `- Workspace role: ${ctx.role}`,
  ].join('\n')
}

export function buildBugReportUrl(ctx: BugReportContext, description: string): string {
  const title = description.trim().split('\n')[0]?.slice(0, 80) || 'Bug report'
  const params = new URLSearchParams({
    title: `[bug] ${title}`,
    body: buildBugReportBody(ctx, description),
  })
  return `${GITHUB_NEW_ISSUE_URL}?${params.toString()}`
}
