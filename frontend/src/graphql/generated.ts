import type * as Types from './types';

/** Internal type. DO NOT USE DIRECTLY. */
type Exact<T extends { [key: string]: unknown }> = { [K in keyof T]: T[K] };
/** Internal type. DO NOT USE DIRECTLY. */
export type Incremental<T> = T | { [P in keyof T]?: P extends ' $fragmentName' | '__typename' ? T[P] : never };
export type DashboardStatsQueryVariables = Exact<{
  workspaceId?: string | number | null | undefined;
  days?: number | null | undefined;
}>;


export type DashboardStatsQuery = { dashboardStats: { workspaceCount: number, modelCount: number, callCount: number, failedCallCount: number, totalTokens: number, totalCostUsd: number, keyCount: number, configuredProviders: number, firstWs: string | null, isGuest: boolean, isDemo: boolean, demoAvailable: boolean, demoWorkspace: { id: string, name: string } | null, workspaces: Array<{ id: string, name: string, role: string | null, createdAt: string | null }>, workspace: { agentCount: number, workflowCount: number, promptCount: number, toolCount: number, teamCount: number, secretCount: number, artifactCount: number, telemetryEvents: number, telemetryErrors: number, callCount: number, failedCallCount: number, totalTokens: number, totalCostUsd: number, runCount: number, recentRuns: Array<{ runId: string, agentId: string, agentName: string | null, status: string | null, model: string, totalTokens: number, costUsd: number, failedCalls: number, createdAt: string | null }> } | null } };

export type WorkspaceStatsQueryVariables = Exact<{
  workspaceId: string | number;
}>;


export type WorkspaceStatsQuery = { workspaceStats: { agentCount: number, workflowCount: number, promptCount: number, toolCount: number, artifactCount: number, secretCount: number, memberCount: number } };

export type AgentsQueryVariables = Exact<{
  workspaceId: string | number;
}>;


export type AgentsQuery = { agents: { edges: Array<{ node: { id: string, name: string, description: string | null, systemPrompt: string | null, promptId: string | null, promptVersion: number | null, modelProvider: string, modelName: string, status: Types.AgentStatus, toolIds: Array<string> | null, config: unknown, createdAt: string, published: boolean } }> } };

export type OrchestratorsQueryVariables = Exact<{
  workspaceId: string | number;
}>;


export type OrchestratorsQuery = { orchestrators: { edges: Array<{ node: { id: string, name: string, description: string | null, supervisorAgentId: string | null, supervisorAgentName: string | null, supervisorDeleted: boolean, strategy: string, maxHandoffs: number, maxRetriesPerMember: number, createdAt: string, members: Array<{ agentId: string, agentName: string | null, role: string, description: string | null, toolName: string | null, order: number, deleted: boolean }> } }> } };

export type TeamsQueryVariables = Exact<{
  workspaceId: string | number;
}>;


export type TeamsQuery = { teams: { edges: Array<{ node: { id: string, name: string, description: string | null, supervisorAgentId: string, routingMode: string, maxHandoffs: number, maxRetriesPerMember: number, createdAt: string, members: Array<{ agentId: string, agentName: string | null, role: string, description: string | null, toolName: string | null }> } }> } };

export type ToolsQueryVariables = Exact<{
  workspaceId: string | number;
  includeInactive?: boolean | null | undefined;
  after?: string | null | undefined;
}>;


export type ToolsQuery = { tools: { pageInfo: { hasNextPage: boolean, endCursor: string | null }, edges: Array<{ node: { id: string, name: string, slug: string | null, description: string | null, toolType: string, source: string | null, schemaDefinition: unknown, parameters: unknown, authType: string, hasAuthConfig: boolean, configStatus: string, configHint: string | null, isActive: boolean, retryConfig: unknown, tags: Array<string> | null, design: unknown, createdAt: string } }> } };

export type PublicToolsQueryVariables = Exact<{
  after?: string | null | undefined;
  includeInactive?: boolean | null | undefined;
}>;


export type PublicToolsQuery = { publicTools: { pageInfo: { hasNextPage: boolean, endCursor: string | null }, edges: Array<{ node: { id: string, name: string, slug: string | null, description: string | null, toolType: string, source: string | null, schemaDefinition: unknown, parameters: unknown, authType: string, hasAuthConfig: boolean, configStatus: string, configHint: string | null, isActive: boolean, retryConfig: unknown, tags: Array<string> | null, design: unknown, createdAt: string } }> } };

export type McpToolsQueryVariables = Exact<{
  workspaceId: string | number;
  after?: string | null | undefined;
}>;


export type McpToolsQuery = { mcpTools: { pageInfo: { hasNextPage: boolean, endCursor: string | null }, edges: Array<{ node: { id: string, name: string, slug: string, description: string, toolType: string, serverId: string, serverName: string, schemaDefinition: unknown, design: unknown } }> } };

export type PromptsQueryVariables = Exact<{
  workspaceId: string | number;
}>;


export type PromptsQuery = { prompts: { edges: Array<{ node: { id: string, name: string, slug: string | null, description: string | null, currentVersion: number, stagingVersion: number | null, productionVersion: number | null, createdAt: string } }> } };

export type MemorySessionsQueryVariables = Exact<{
  workspaceId: string | number;
}>;


export type MemorySessionsQuery = { memorySessions: { edges: Array<{ node: { sessionId: string, entryCount: number, firstCreatedAt: string | null, lastCreatedAt: string | null, agentIds: Array<string>, preview: string | null } }> } };

export type MemorySessionQueryVariables = Exact<{
  workspaceId: string | number;
  sessionId: string;
}>;


export type MemorySessionQuery = { memorySession: { entries: { edges: Array<{ node: { id: string, sessionId: string | null, role: string, content: string, memoryType: string, importanceScore: number | null, pinned: boolean, validFrom: string | null, validTo: string | null, supersededBy: string | null, createdAt: string } }> } } };

export type MemorySearchQueryVariables = Exact<{
  workspaceId: string | number;
  query: string;
}>;


export type MemorySearchQuery = { searchMemory: { edges: Array<{ node: { id: string, sessionId: string | null, role: string, content: string, memoryType: string, importanceScore: number | null, pinned: boolean, validFrom: string | null, validTo: string | null, supersededBy: string | null, createdAt: string } }> } };

export type TelemetryEventsQueryVariables = Exact<{
  workspaceId: string | number;
  severity?: Types.EventSeverity | null | undefined;
  executionId?: string | number | null | undefined;
}>;


export type TelemetryEventsQuery = { telemetryEvents: { edges: Array<{ node: { id: string, eventName: string, eventType: string, severity: Types.EventSeverity, durationMs: number | null, costUsd: number | null, createdAt: string } }> } };

export type TelemetryStatsQueryVariables = Exact<{
  workspaceId: string | number;
  days?: number | null | undefined;
}>;


export type TelemetryStatsQuery = { telemetryStats: { totalEvents: number, errors: number, totalCostUsd: number, avgDurationMs: number, agentRuns: number, llmCalls: number, totalTokens: number, eventsByType: unknown } };

export type AuditLogsQueryVariables = Exact<{
  workspaceId: string | number;
}>;


export type AuditLogsQuery = { auditLogs: { edges: Array<{ node: { id: string, action: Types.AuditAction, resourceType: string, resourceId: string | null, createdAt: string } }> } };

export type WorkflowsQueryVariables = Exact<{
  workspaceId: string | number;
}>;


export type WorkflowsQuery = { workflows: { edges: Array<{ node: { id: string, name: string, description: string | null, status: Types.WorkflowStatus, triggerType: string | null, scheduleCron: string | null, dagDefinition: unknown, createdAt: string } }> } };

export type WorkspacesQueryVariables = Exact<{ [key: string]: never; }>;


export type WorkspacesQuery = { workspaces: { edges: Array<{ node: { id: string, name: string, slug: string, description: string | null, role: string | null, createdAt: string } }> } | null };

export type ViewerQueryVariables = Exact<{ [key: string]: never; }>;


export type ViewerQuery = { viewer: { id: string, email: string, username: string, fullName: string | null, avatarUrl: string | null, isActive: boolean, isSuperuser: boolean, isVerified: boolean, totpEnabled: boolean, lastLoginAt: string | null, createdAt: string, updatedAt: string | null } };

export type ApiKeysQueryVariables = Exact<{ [key: string]: never; }>;


export type ApiKeysQuery = { apiKeys: { edges: Array<{ node: { id: string, name: string, keyPrefix: string, isActive: boolean, scopes: Array<string>, lastUsedAt: string | null, expiresAt: string | null, createdAt: string, graceExpiresAt: string | null, rotatedFrom: string | null, rotatedTo: string | null } }> } | null };

export type StorageSettingsQueryVariables = Exact<{ [key: string]: never; }>;


export type StorageSettingsQuery = { storageSettings: { provider: string, endpointUrl: string | null, bucket: string | null, region: string | null, accessKeyId: string | null, addressingStyle: string | null, keyPrefix: string | null, secretConfigured: boolean, secretSource: string, sources: unknown, locked: unknown } };

export type GalleryAgentsQueryVariables = Exact<{ [key: string]: never; }>;


export type GalleryAgentsQuery = { galleryAgents: { edges: Array<{ node: { id: string, name: string, description: string | null, systemPrompt: string | null, modelProvider: string, modelName: string, temperature: number, maxTokens: number, status: string, authorUsername: string, workspaceName: string, toolCount: number, publishedAt: string | null, createdAt: string } }> } };

export type BudgetQueryVariables = Exact<{
  workspaceId: string | number;
}>;


export type BudgetQuery = { budget: { blocked: boolean, budget: { monthlyLimitUsd: number | null, dailyLimitUsd: number | null, alertThresholdPct: number, hardLimit: boolean, alertWebhook: string | null }, monthly: { totalCostUsd: number, totalCalls: number, totalTokens: number, byModel: unknown, startDate: string }, daily: { totalCostUsd: number, totalCalls: number, totalTokens: number, byModel: unknown, startDate: string }, alerts: Array<{ type: string, limit: number | null, current: number | null, pct: number | null, agentId: string | null, userId: string | null }>, perAgent: Array<{ agentId: string, name: string, limit: number, spent: number, blocked: boolean }>, perUser: Array<{ userId: string, name: string, limit: number, spent: number, blocked: boolean }>, activeReservations: { count: number, amountUsd: number } } };

export type CostSummaryQueryVariables = Exact<{
  workspaceId: string | number;
  period: string;
}>;


export type CostSummaryQuery = { costSummary: { totalCostUsd: number, totalCalls: number, totalTokens: number, byModel: unknown, startDate: string } };

export type CostBreakdownQueryVariables = Exact<{
  workspaceId: string | number;
  period: string;
}>;


export type CostBreakdownQuery = { costBreakdown: { totalCostUsd: number, totalCalls: number, completedRuns: number, costPerCompletedRunUsd: number | null, byAgent: Array<{ agentId: string, name: string, calls: number, tokens: number, costUsd: number }>, byUser: Array<{ userId: string, name: string, calls: number, tokens: number, costUsd: number }>, byTool: Array<{ label: string, name: string, calls: number, tokens: number, costUsd: number }>, byOutcome: Array<{ label: string, name: string, calls: number, tokens: number, costUsd: number }>, byTrigger: Array<{ label: string, name: string, calls: number, tokens: number, costUsd: number }> } };

export type EvalSuitesQueryVariables = Exact<{
  workspaceId: string | number;
}>;


export type EvalSuitesQuery = { evaluationSuites: { edges: Array<{ node: { id: string, agentId: string | null, name: string, description: string | null, testCases: unknown, createdAt: string, updatedAt: string | null } }> } };

export type EvalRunsQueryVariables = Exact<{
  workspaceId: string | number;
  suiteId?: string | number | null | undefined;
}>;


export type EvalRunsQuery = { evaluationRuns: { edges: Array<{ node: { id: string, suiteId: string, agentId: string | null, modelName: string | null, status: string, results: unknown, summary: unknown, createdAt: string, completedAt: string | null } }> } };

export type AbTestsQueryVariables = Exact<{
  workspaceId: string | number;
}>;


export type AbTestsQuery = { abTests: { edges: Array<{ node: { id: string, name: string, description: string | null, promptId: string | null, status: string, trafficSplit: number, createdAt: string, updatedAt: string | null, startedAt: string | null, completedAt: string | null } }> } };

export type AbTestResultsQueryVariables = Exact<{
  workspaceId: string | number;
  testId: string | number;
}>;


export type AbTestResultsQuery = { abTestResults: { testId: string, winner: string | null, variants: Array<{ totalRuns: number, avgScore: number | null, minScore: number | null, maxScore: number | null, avgLatencyMs: number | null, avgTokens: number | null, positiveFeedback: number, negativeFeedback: number, variant: { id: string, testId: string, name: string, content: string | null, isControl: boolean, createdAt: string } }> } };

export type MyInvitesQueryVariables = Exact<{ [key: string]: never; }>;


export type MyInvitesQuery = { myInvites: { edges: Array<{ node: { id: string, workspaceId: string, workspaceName: string | null, email: string, role: string, inviterName: string | null, expiresAt: string | null, createdAt: string } }> } };

export type CanvasRunsQueryVariables = Exact<{
  workspaceId: string | number;
  workflowId: string | number;
  isTest?: boolean | null | undefined;
}>;


export type CanvasRunsQuery = { workflowExecutions: { edges: Array<{ node: { id: string, status: Types.WorkflowExecutionStatus, isTest: boolean, totalTokens: number | null, totalCostUsd: number | null, startedAt: string | null, completedAt: string | null } }> } };

export type CanvasExecutionQueryVariables = Exact<{
  workspaceId: string | number;
  workflowId: string | number;
  executionId: string | number;
}>;


export type CanvasExecutionQuery = { workflowExecution: { id: string, status: Types.WorkflowExecutionStatus, isTest: boolean, rerunOf: string | null, fromNode: string | null, inputData: unknown, totalTokens: number | null, totalCostUsd: number | null, startedAt: string | null, completedAt: string | null, nodes: Array<{ id: string, nodeId: string, nodeType: string, nodeName: string | null, status: string, inputData: unknown, outputData: unknown, errorMessage: string | null, startedAt: string | null, completedAt: string | null, durationMs: number | null, modelProvider: string | null, modelName: string | null, promptTokens: number | null, completionTokens: number | null, costUsd: number | null }> } };

export type CanvasTraceQueryVariables = Exact<{
  executionId: string | number;
}>;


export type CanvasTraceQuery = { executionTrace: { executionId: string, kind: string, workspaceId: string | null, execution: unknown, graph: unknown, totals: { ledgerTokens: number, ledgerCostUsd: number, graphTokens: number, graphCostUsd: number, runTokens: number, runCostUsd: number, tokens: number, costUsd: number, totalsAgree: boolean } | null } };

export type ExecuteCanvasWorkflowMutationVariables = Exact<{
  workspaceId: string | number;
  id: string | number;
  inputData?: unknown;
  isTest?: boolean | null | undefined;
  deliverForReal?: boolean | null | undefined;
  deliverEmailTo?: string | null | undefined;
}>;


export type ExecuteCanvasWorkflowMutation = { executeWorkflow: { id: string, status: Types.WorkflowExecutionStatus, isTest: boolean, totalTokens: number | null, totalCostUsd: number | null } };

export type StartCanvasWorkflowMutationVariables = Exact<{
  workspaceId: string | number;
  id: string | number;
}>;


export type StartCanvasWorkflowMutation = { startWorkflowExecution: { id: string, status: Types.WorkflowExecutionStatus } };

export type RunCanvasSingleNodeMutationVariables = Exact<{
  workspaceId: string | number;
  workflowId: string | number;
  executionId: string | number;
  nodeId: string;
  inputOverride?: unknown;
}>;


export type RunCanvasSingleNodeMutation = { runSingleNode: { id: string, status: Types.WorkflowExecutionStatus, isTest: boolean, rerunOf: string | null, fromNode: string | null } };
