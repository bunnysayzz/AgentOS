import type { ComponentType } from 'react'

// The one map from page name to its chunk. App.tsx builds every lazy
// route component from this map, and preloadPage warms the same chunks,
// so a preloaded chunk is exactly the chunk the navigation renders
// (Vite dedupes by resolved module, no double download). A preload
// that fails (renamed page, offline) is swallowed: the real navigation
// still loads through lazyWithRetry with its own retry.
export const pageImporters: Record<
  string,
  () => Promise<{ default: ComponentType<unknown> }>
> = {
  register: () => import('@/pages/Register'),
  verifyEmail: () => import('@/pages/VerifyEmail'),
  forgotPassword: () => import('@/pages/ForgotPassword'),
  resetPassword: () => import('@/pages/ResetPassword'),
  dashboard: () => import('@/pages/Dashboard'),
  workspaces: () => import('@/pages/Workspaces'),
  workspaceDetail: () => import('@/pages/WorkspaceDetail'),
  agents: () => import('@/pages/Agents'),
  agentDetail: () => import('@/pages/AgentDetail'),
  workflows: () => import('@/pages/Workflows'),
  workflowDetail: () => import('@/pages/WorkflowDetail'),
  workflowForm: () => import('@/pages/WorkflowForm'),
  tools: () => import('@/pages/Tools'),
  prompts: () => import('@/pages/Prompts'),
  secrets: () => import('@/pages/Secrets'),
  artifacts: () => import('@/pages/Artifacts'),
  memory: () => import('@/pages/Memory'),
  knowledge: () => import('@/pages/Knowledge'),
  mcp: () => import('@/pages/MCPGateway'),
  connectors: () => import('@/pages/Connectors'),
  telemetry: () => import('@/pages/Telemetry'),
  logs: () => import('@/pages/Logs'),
  graphs: () => import('@/pages/ExecutionGraphs'),
  providers: () => import('@/pages/Providers'),
  keysSecrets: () => import('@/pages/KeysSecrets'),
  terms: () => import('@/pages/Terms'),
  privacy: () => import('@/pages/Privacy'),
  gallery: () => import('@/pages/Gallery'),
  budget: () => import('@/pages/Budget'),
  approvals: () => import('@/pages/Approvals'),
  webhookDebugger: () => import('@/pages/WebhookDebugger'),
  evaluations: () => import('@/pages/Evaluations'),
  quality: () => import('@/pages/Quality'),
  abTesting: () => import('@/pages/ABTesting'),
  admin: () => import('@/pages/Admin'),
  iac: () => import('@/pages/IaC'),
  setup: () => import('@/pages/Setup'),
  inviteAccept: () => import('@/pages/InviteAccept'),
  invites: () => import('@/pages/Invites'),
  members: () => import('@/pages/Members'),
  orchestrators: () => import('@/pages/Orchestrators'),
  teams: () => import('@/pages/Teams'),
  playground: () => import('@/pages/Playground'),
  settings: () => import('@/pages/Settings'),
  trash: () => import('@/pages/Trash'),
  help: () => import('@/pages/Help'),
}

// Sidebar paths to the page they open. Workspace-scoped twins
// (/workspaces/:id/prompts) strip to the same base path.
// Exported for tests: every idle path must resolve to a real page.
export const PATH_TO_PAGE: Record<string, string> = {
  '/': 'dashboard',
  '/dashboard': 'dashboard',
  '/workspaces': 'workspaces',
  '/agents': 'agents',
  '/teams': 'teams',
  '/orchestrators': 'orchestrators',
  '/workflows': 'workflows',
  '/prompts': 'prompts',
  '/tools': 'tools',
  '/mcp': 'mcp',
  '/connectors': 'connectors',
  '/memory': 'memory',
  '/knowledge': 'knowledge',
  '/artifacts': 'artifacts',
  '/graphs': 'graphs',
  '/telemetry': 'telemetry',
  '/logs': 'logs',
  '/playground': 'playground',
  '/gallery': 'gallery',
  '/providers': 'providers',
  '/keys': 'keysSecrets',
  '/secrets': 'secrets',
  '/budget': 'budget',
  '/approvals': 'approvals',
  '/settings': 'settings',
  '/admin': 'admin',
  '/invites': 'invites',
  '/members': 'members',
  '/evaluations': 'evaluations',
  '/quality': 'quality',
  '/ab-testing': 'abTesting',
  '/iac': 'iac',
  '/trash': 'trash',
  '/help': 'help',
  '/webhook-debugger': 'webhookDebugger',
}

/** Warm the chunk for a sidebar path, best effort. Safe to call on
 * hover/focus: a failed preload never throws and never blocks the
 * navigation that follows it. Resolves when the chunk is in (or the
 * attempt failed), so the idle walker below can go one at a time. */
export function preloadPage(pathname: string): Promise<void> {
  const normalized = pathname.replace(/^\/workspaces\/[^/]+/, '') || '/'
  const page = PATH_TO_PAGE[normalized]
  if (!page) return Promise.resolve()
  const importer = pageImporters[page]
  if (!importer) return Promise.resolve()
  return importer().then(
    () => undefined,
    () => undefined,
  )
}

// Every sidebar functionality, most opened first. Warmed one at a
// time on idle after first paint, so opening any of them finds the
// chunk cached instead of fetching it cold while a skeleton sits
// there. One at a time, never all at once: the old boot preload
// fetched every chunk up front (1.62 MB) and first paint waited on
// code the user might never open. Idle + sequential keeps the
// network free for the page actually on screen; a hover or click
// mid-walk just jumps the queue through preloadPage above.
export const IDLE_PRELOAD_PATHS = [
  '/agents', '/workflows', '/prompts', '/tools', '/teams',
  '/orchestrators', '/connectors', '/mcp', '/playground', '/memory', '/knowledge',
  '/gallery', '/artifacts', '/providers', '/settings', '/telemetry', '/logs',
  '/graphs', '/evaluations', '/quality', '/budget', '/approvals', '/keys', '/secrets',
  '/workspaces', '/invites', '/members', '/ab-testing', '/iac', '/webhook-debugger',
  '/trash', '/help',
]

function scheduleIdle(run: () => void): void {
  const w = window as unknown as {
    requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => void
  }
  if (typeof w.requestIdleCallback === 'function') {
    w.requestIdleCallback(run, { timeout: 5000 })
  } else {
    window.setTimeout(run, 300)
  }
}

export function preloadIdlePages(paths: string[] = IDLE_PRELOAD_PATHS): void {
  if (typeof window === 'undefined' || paths.length === 0) return
  const [first, ...rest] = paths
  scheduleIdle(() => {
    void preloadPage(first).then(() => preloadIdlePages(rest))
  })
}
