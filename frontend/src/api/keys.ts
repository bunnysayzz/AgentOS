/**
 * Query key factories (T23 F1/F5): the one place React Query keys are
 * built. Every useQuery and every invalidateQueries in the app goes
 * through these factories, so a key can never drift between the reader
 * and the invalidator: rename a key here and both sides move together.
 *
 * The arrays are exactly the keys the app used before this file
 * existed, so cache behaviour is unchanged: prefix invalidation still
 * works the same way (invalidating ['agents'] still refetches
 * ['agents', wsId]), and optional trailing segments are only present
 * when the call site passes them.
 *
 * Id is deliberately wide (string | null | undefined): the old
 * literals put whatever the call site had into the key, including a
 * null workspace id from useWorkspaceId or an undefined route param,
 * and the queries using those keys are disabled until the id exists.
 * Narrowing the type would change the key in exactly the cases the
 * old code tolerated, so the factories accept what the call sites
 * already pass. A missing optional segment still collapses the way
 * the bare literal did: agents() is ['agents'], agents('ws-1') is
 * ['agents', 'ws-1'].
 *
 * `as const` sits on each branch, not on the ternary: a const
 * assertion cannot wrap a conditional expression.
 */

export type QueryKeyId = string | null | undefined

export const keys = {
  // ─── Workspaces ──────────────────────────────────────────────────
  workspaces: ['workspaces'] as const,
  workspace: (id: QueryKeyId) => ['workspace', id] as const,
  workspaceStats: (id: QueryKeyId) => ['workspace-stats', id] as const,
  workspaceMembers: (id: QueryKeyId) => ['workspace-members', id] as const,
  workspaceInvites: (id: QueryKeyId) => ['workspace-invites', id] as const,
  workspaceActivity: (id: QueryKeyId) => ['workspace-activity', id] as const,
  workspaceTransfer: (id: QueryKeyId) => ['workspace-transfer', id] as const,
  workspaceTransferReview: (id: QueryKeyId) => ['workspace-transfer-review', id] as const,
  securityStatus: ['security-status'] as const,
  securityStatusBanner: ['security-status-banner'] as const,
  sandboxStatus: (wsId: QueryKeyId) => ['sandbox-status', wsId] as const,
  sandboxHostStatus: ['sandbox-host-status'] as const,
  starterPack: (wsId: QueryKeyId) => ['starter-pack', wsId] as const,
  workspaceRole: (wsId: QueryKeyId) => ['workspace-role', wsId] as const,
  trash: (wsId: QueryKeyId) => ['trash', wsId] as const,
  qualitySummary: (wsId: QueryKeyId) => ['quality-summary', wsId] as const,
  qualityAnnotations: (wsId: QueryKeyId, includeDone?: boolean) =>
    ['quality-annotations', wsId, includeDone ?? false] as const,
  // Prefix form: a finished run lands in the queue under both
  // include_done variants at once (#532).
  qualityAnnotationsPrefix: (wsId: QueryKeyId) => ['quality-annotations', wsId] as const,
  qualityOnlineEval: (wsId: QueryKeyId) => ['quality-online-eval', wsId] as const,
  qualityAlertRules: (wsId: QueryKeyId) => ['quality-alert-rules', wsId] as const,
  qualityPairwise: (wsId: QueryKeyId) => ['quality-pairwise', wsId] as const,
  qualityThreadEvals: (wsId: QueryKeyId) => ['quality-thread-evals', wsId] as const,
  qualityScoreAnalytics: (wsId: QueryKeyId) => ['quality-score-analytics', wsId] as const,
  qualityPromptExperiments: (wsId: QueryKeyId) => ['quality-prompt-experiments', wsId] as const,
  workspaceProviders: (wsId: QueryKeyId) => ['workspace-providers', wsId] as const,
  demoWorkspace: ['demo-workspace'] as const,

  // ─── Agents ──────────────────────────────────────────────────────
  agents: (wsId?: QueryKeyId) =>
    (wsId === undefined ? ['agents'] as const : ['agents', wsId] as const),
  agentRuns: (wsId: QueryKeyId, agentId: QueryKeyId) => ['agent-runs', wsId, agentId] as const,
  agentExecutions: (agentId: QueryKeyId) => ['agent-executions', agentId] as const,
  agentTemplates: ['agent-templates'] as const,
  skills: (wsId: QueryKeyId) => ['skills', wsId] as const,
  costForecast: (wsId: QueryKeyId, agentId: QueryKeyId) => ['cost-forecast', wsId, agentId] as const,
  toolDiet: (wsId: QueryKeyId, agentId: QueryKeyId) => ['tool-diet', wsId, agentId] as const,
  lessons: (wsId: QueryKeyId, agentId: QueryKeyId) => ['lessons', wsId, agentId] as const,
  shadow: (wsId: QueryKeyId, agentId: QueryKeyId) => ['shadow', wsId, agentId] as const,
  trifecta: (wsId: QueryKeyId, agentId: QueryKeyId) => ['trifecta', wsId, agentId] as const,
  selfReview: (wsId: QueryKeyId, agentId: QueryKeyId) => ['self-review', wsId, agentId] as const,
  governance: (wsId: QueryKeyId) => ['governance', wsId] as const,
  agentIdentity: (wsId: QueryKeyId, agentId: QueryKeyId) =>
    ['agent-identity', wsId, agentId] as const,

  // ─── Workflows ───────────────────────────────────────────────────
  workflows: (wsId: QueryKeyId) => ['workflows', wsId] as const,
  workflowForm: (id: QueryKeyId) => ['workflow-form', id] as const,
  workflowFormDef: (id: QueryKeyId) => ['workflow-form-def', id] as const,
  workflowNodeTypes: (wsId: QueryKeyId) => ['workflow-node-types', wsId] as const,
  wfExecutions: (id: QueryKeyId) => ['wf-executions', id] as const,
  webhookAccess: (wsId: QueryKeyId, workflowId: QueryKeyId) =>
    ['webhook-access', wsId, workflowId] as const,
  wfExecutionGraph: (wsId: QueryKeyId, execId: QueryKeyId) =>
    ['wf-execution-graph', wsId, execId] as const,

  // ─── Tools / prompts ─────────────────────────────────────────────
  tools: (wsId: QueryKeyId, showDisabled?: boolean) =>
    (showDisabled === undefined ? ['tools', wsId] as const : ['tools', wsId, showDisabled] as const),
  prompts: (wsId: QueryKeyId) => ['prompts', wsId] as const,
  promptVersions: (id: QueryKeyId) => ['prompt-versions', id] as const,
  promptVersion: (id: QueryKeyId, version: number | string | null) =>
    ['prompt-version', id, version] as const,
  promptVersionCurrent: (id: QueryKeyId, version: number | string | null | undefined) =>
    ['prompt-version-current', id, version] as const,

  // ─── Artifacts / memory ──────────────────────────────────────────
  artifacts: (wsId: QueryKeyId, filterType?: string) =>
    (filterType === undefined ? ['artifacts', wsId] as const : ['artifacts', wsId, filterType] as const),
  memorySessions: (wsId: QueryKeyId) => ['memory-sessions', wsId] as const,
  sessionMemory: (wsId: QueryKeyId, sessionId: QueryKeyId) =>
    ['session-memory', wsId, sessionId] as const,
  memorySearch: (wsId: QueryKeyId, searchTerm: string) =>
    ['memory-search', wsId, searchTerm] as const,
  // Prefix form: memory writes invalidate every search term at once,
  // not just the term currently on screen (#455).
  memorySearchPrefix: (wsId: QueryKeyId) => ['memory-search', wsId] as const,

  // ─── Teams / orchestrators ───────────────────────────────────────
  teams: (wsId: QueryKeyId) => ['teams', wsId] as const,
  teamRuns: (wsId: QueryKeyId, id: QueryKeyId) => ['team-runs', wsId, id] as const,
  orchestrators: (wsId: QueryKeyId) => ['orchestrators', wsId] as const,
  orchestratorRuns: (wsId: QueryKeyId, id: QueryKeyId) => ['orchestrator-runs', wsId, id] as const,

  // ─── Telemetry / graphs ──────────────────────────────────────────
  telemetryStats: (wsId: QueryKeyId) => ['telemetry-stats', wsId] as const,
  telemetryEvents: (wsId: QueryKeyId, sevFilter?: string, runFilter?: string) =>
    (sevFilter === undefined && runFilter === undefined
      ? ['telemetry-events', wsId] as const
      : ['telemetry-events', wsId, sevFilter ?? '', runFilter ?? ''] as const),
  executionTrace: (wsId: QueryKeyId, execId: QueryKeyId) =>
    ['execution-trace', wsId, execId] as const,
  executionGraph: (wsId: QueryKeyId, execId: QueryKeyId) =>
    ['execution-graph', wsId, execId] as const,
  recentExecutions: (wsId: QueryKeyId) => ['recent-executions', wsId] as const,
  auditLogs: (wsId: QueryKeyId) => ['audit-logs', wsId] as const,
  logStats: ['logs', 'stats'] as const,
  logSinks: ['logs', 'sinks'] as const,

  // ─── Dashboard / profile / account ───────────────────────────────
  // Auth scope is part of the key when the caller has one (#423):
  // guest demo stats and a signed-in user's stats for the same
  // workspace id are different payloads, and an unscoped key let
  // one render under the other (in memory and in the persisted
  // cache). Bare and workspace-only forms stay for prefix
  // invalidation, which still matches the scoped keys.
  dashboardStats: (wsId?: QueryKeyId, authScope?: string) =>
    (wsId === undefined && authScope === undefined
      ? ['dashboard-stats'] as const
      : authScope === undefined
        ? ['dashboard-stats', wsId] as const
        : ['dashboard-stats', wsId, authScope] as const),
  profile: ['profile'] as const,
  currentUser: ['current-user'] as const,
  apiKeys: ['api-keys'] as const,
  twofaStatus: ['twofa-status'] as const,
  myInvites: ['my-invites'] as const,
  invitePreview: (token: QueryKeyId) => ['invite-preview', token] as const,

  // ─── Settings / admin ────────────────────────────────────────────
  setupStatus: ['setup-status'] as const,
  deploymentSettings: ['deployment-settings'] as const,
  storageSettings: ['storage-settings'] as const,
  hostedCaps: ['hosted-caps'] as const,
  emailSettings: ['email-settings'] as const,
  providerConfigs: ['provider-configs'] as const,
  updateCheck: ['update-check'] as const,
  instanceVersion: ['instance-version'] as const,

  // ─── Budget / MCP / gallery / evals / IaC ────────────────────────
  secrets: (wsId: QueryKeyId) => ['secrets', wsId] as const,
  // Auth scope is part of the key when the caller has one (#431),
  // same rule as dashboardStats (#423): budget spend is per account,
  // and an unscoped persisted snapshot rendered one session's zeros
  // under another. Bare form stays for prefix invalidation, which
  // still matches the scoped keys.
  budget: (wsId?: QueryKeyId, authScope?: string) =>
    (wsId === undefined && authScope === undefined
      ? ['budget'] as const
      : authScope === undefined
        ? ['budget', wsId] as const
        : ['budget', wsId, authScope] as const),
  budgetCosts: (wsId: QueryKeyId, period: 'daily' | 'monthly') =>
    ['budget-costs', wsId, period] as const,
  budgetBreakdown: (wsId: QueryKeyId, period: 'daily' | 'monthly', authScope?: string) =>
    (authScope === undefined
      ? ['budget-breakdown', wsId, period] as const
      : ['budget-breakdown', wsId, period, authScope] as const),
  // Prefix forms for invalidateSpend (#435): both periods at once.
  budgetBreakdownPrefix: (wsId: QueryKeyId) => ['budget-breakdown', wsId] as const,
  budgetCostsPrefix: (wsId: QueryKeyId) => ['budget-costs', wsId] as const,
  mcpModels: (provider?: string) =>
    (provider === undefined ? ['mcp-models'] as const : ['mcp-models', provider] as const),
  mcpCalls: ['mcp-calls'] as const,
  mcpCosts: ['mcp-costs'] as const,
  mcpTools: (wsId?: QueryKeyId) =>
    (wsId === undefined ? ['mcp-tools'] as const : ['mcp-tools', wsId] as const),
  mcpMarketplace: ['mcp-marketplace'] as const,
  customMcpServers: (wsId: QueryKeyId) => ['custom-mcp-servers', wsId] as const,
  connectors: (wsId: QueryKeyId) => ['connectors', wsId] as const,
  connectorApprovals: (wsId: QueryKeyId) => ['connector-approvals', wsId] as const,
  knowledgeDocuments: (wsId: QueryKeyId) => ['knowledge-documents', wsId] as const,
  knowledgeChunks: (wsId: QueryKeyId, docId: QueryKeyId) => ['knowledge-chunks', wsId, docId] as const,
  knowledgeEmbeddings: (wsId: QueryKeyId) => ['knowledge-embeddings', wsId] as const,
  guideMcpServers: (wsIdOrInstance: string) =>
    ['guide-mcp-servers', wsIdOrInstance] as const,
  publicTools: ['public-tools'] as const,
  publicToolsList: (showDisabled?: boolean) =>
    (showDisabled === undefined ? ['public-tools'] as const : ['public-tools', showDisabled] as const),
  gallery: ['gallery'] as const,
  evalSuites: (wsId: QueryKeyId) => ['eval-suites', wsId] as const,
  evalRuns: (wsId: QueryKeyId, suiteId: QueryKeyId) => ['eval-runs', wsId, suiteId] as const,
  abTests: (wsId: QueryKeyId) => ['ab-tests', wsId] as const,
  abResults: (wsId: QueryKeyId, testId: QueryKeyId) => ['ab-results', wsId, testId] as const,
  iacExport: (wsId: QueryKeyId) => ['iac-export', wsId] as const,
  webhookLogs: (wsId: QueryKeyId) => ['webhook-logs', wsId] as const,
  runSchedules: (wsId: QueryKeyId, targetType: string, targetId: QueryKeyId) =>
    ['run-schedules', wsId, targetType, targetId] as const,

  // ─── Canvas ──────────────────────────────────────────────────────
  canvasAgents: (wsId: QueryKeyId) => ['canvas-agents', wsId] as const,
  canvasWorkflows: (wsId: QueryKeyId) => ['canvas-workflows', wsId] as const,
  canvasTools: (wsId: QueryKeyId) => ['canvas-tools', wsId] as const,
  canvasPrompts: (wsId: QueryKeyId) => ['canvas-prompts', wsId] as const,
  canvasTeams: (wsId: QueryKeyId) => ['canvas-teams', wsId] as const,
  canvasOrchestrators: (wsId: QueryKeyId) => ['canvas-orchestrators', wsId] as const,
  canvasMcpServers: (wsId: QueryKeyId) => ['canvas-mcp-servers', wsId] as const,
  canvasProviders: ['canvas-providers'] as const,
  canvasExecution: (wsId: QueryKeyId, workflowId: QueryKeyId, execId: QueryKeyId) =>
    ['canvas-execution', wsId, workflowId, execId] as const,
  testPreflight: (wsId: QueryKeyId, workflowId: QueryKeyId) =>
    ['test-preflight', wsId, workflowId] as const,

  // ─── Generic domain keys ─────────────────────────────────────────
  // Demo-seed fan-out invalidates every per-workspace domain list for
  // the new workspace, plus the unscoped root: the loop used to build
  // [key] and [key, wsId] by hand, which is exactly the drift this
  // file exists to prevent.
  domain: (domain: string) => [domain] as const,
  domainInWorkspace: (domain: string, wsId: QueryKeyId) => [domain, wsId] as const,

  // ─── Approvals inbox (#426) ──────────────────────────────────────
  approvalsInbox: (wsId: QueryKeyId) => ['approvals-inbox', wsId] as const,
} as const

export type QueryKeys = typeof keys
