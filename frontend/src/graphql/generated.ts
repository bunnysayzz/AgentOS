export type Maybe<T> = T | null;
export type InputMaybe<T> = Maybe<T>;
/** All built-in and custom scalars, mapped to their actual values */
export type Scalars = {
  ID: { input: string; output: string; }
  String: { input: string; output: string; }
  Boolean: { input: boolean; output: boolean; }
  Int: { input: number; output: number; }
  Float: { input: number; output: number; }
  /** Date with time (isoformat) */
  DateTime: { input: string; output: string; }
  /** The `JSON` scalar type represents JSON values as specified by [ECMA-404](https://ecma-international.org/wp-content/uploads/ECMA-404_2nd_edition_december_2017.pdf). */
  JSON: { input: unknown; output: unknown; }
};

export type Agent = {
  config?: Maybe<Scalars['JSON']['output']>;
  createdAt: Scalars['DateTime']['output'];
  description?: Maybe<Scalars['String']['output']>;
  id: Scalars['ID']['output'];
  maxTokens: Scalars['Int']['output'];
  modelName: Scalars['String']['output'];
  modelProvider: Scalars['String']['output'];
  name: Scalars['String']['output'];
  promptId?: Maybe<Scalars['String']['output']>;
  promptVersion?: Maybe<Scalars['Int']['output']>;
  published: Scalars['Boolean']['output'];
  publishedAt?: Maybe<Scalars['DateTime']['output']>;
  runs: RunCountedConnection;
  status: AgentStatus;
  systemPrompt?: Maybe<Scalars['String']['output']>;
  temperature: Scalars['Float']['output'];
  updatedAt?: Maybe<Scalars['DateTime']['output']>;
  version: Scalars['Int']['output'];
  warnings: Array<Scalars['String']['output']>;
  workspaceId: Scalars['ID']['output'];
};


export type AgentRunsArgs = {
  after?: InputMaybe<Scalars['String']['input']>;
  before?: InputMaybe<Scalars['String']['input']>;
  first?: InputMaybe<Scalars['Int']['input']>;
  last?: InputMaybe<Scalars['Int']['input']>;
};

export type AgentCountedConnection = {
  /** Contains the nodes in this connection */
  edges: Array<AgentEdge>;
  /** Pagination data for this connection */
  pageInfo: PageInfo;
  totalCount: Scalars['Int']['output'];
};

/** An edge in a connection. */
export type AgentEdge = {
  /** A cursor for use in pagination */
  cursor: Scalars['String']['output'];
  /** The item at the end of the edge */
  node: Agent;
};

export enum AgentStatus {
  Active = 'ACTIVE',
  Archived = 'ARCHIVED',
  Draft = 'DRAFT',
  Paused = 'PAUSED'
}

export enum AuditAction {
  Approve = 'APPROVE',
  Create = 'CREATE',
  Delete = 'DELETE',
  Execute = 'EXECUTE',
  Export = 'EXPORT',
  Login = 'LOGIN',
  Logout = 'LOGOUT',
  Read = 'READ',
  Reject = 'REJECT',
  RoleChange = 'ROLE_CHANGE',
  Update = 'UPDATE'
}

export type AuditLog = {
  action: AuditAction;
  createdAt: Scalars['DateTime']['output'];
  details?: Maybe<Scalars['JSON']['output']>;
  id: Scalars['ID']['output'];
  ipAddress?: Maybe<Scalars['String']['output']>;
  resourceId?: Maybe<Scalars['String']['output']>;
  resourceType: Scalars['String']['output'];
  userId?: Maybe<Scalars['String']['output']>;
  workspaceId?: Maybe<Scalars['ID']['output']>;
};

export type AuditLogCountedConnection = {
  /** Contains the nodes in this connection */
  edges: Array<AuditLogEdge>;
  /** Pagination data for this connection */
  pageInfo: PageInfo;
  totalCount: Scalars['Int']['output'];
};

/** An edge in a connection. */
export type AuditLogEdge = {
  /** A cursor for use in pagination */
  cursor: Scalars['String']['output'];
  /** The item at the end of the edge */
  node: AuditLog;
};

export type DashboardDemoWorkspace = {
  id: Scalars['ID']['output'];
  name: Scalars['String']['output'];
};

export type DashboardStats = {
  callCount: Scalars['Int']['output'];
  configuredProviders: Scalars['Int']['output'];
  demoAvailable: Scalars['Boolean']['output'];
  demoWorkspace?: Maybe<DashboardDemoWorkspace>;
  firstWs?: Maybe<Scalars['ID']['output']>;
  isDemo: Scalars['Boolean']['output'];
  isGuest: Scalars['Boolean']['output'];
  keyCount: Scalars['Int']['output'];
  modelCount: Scalars['Int']['output'];
  totalCostUsd: Scalars['Float']['output'];
  totalTokens: Scalars['Int']['output'];
  workspace?: Maybe<WorkspaceDashboardStats>;
  workspaceCount: Scalars['Int']['output'];
  workspaces: Array<DashboardWorkspaceSummary>;
};

export type DashboardWorkspaceSummary = {
  createdAt?: Maybe<Scalars['DateTime']['output']>;
  id: Scalars['ID']['output'];
  name: Scalars['String']['output'];
  role?: Maybe<Scalars['String']['output']>;
};

export enum EventSeverity {
  Critical = 'CRITICAL',
  Debug = 'DEBUG',
  Error = 'ERROR',
  Info = 'INFO',
  Warning = 'WARNING'
}

export type ExecutionTrace = {
  execution?: Maybe<Scalars['JSON']['output']>;
  executionId: Scalars['ID']['output'];
  graph?: Maybe<Scalars['JSON']['output']>;
  kind: Scalars['String']['output'];
  llmCalls?: Maybe<Scalars['JSON']['output']>;
  runs: Array<Run>;
  steps: Array<RunStep>;
  telemetryEvents: Array<TelemetryEvent>;
  totals?: Maybe<ExecutionTraceTotals>;
  workspaceId?: Maybe<Scalars['ID']['output']>;
};

export type ExecutionTraceTotals = {
  costUsd: Scalars['Float']['output'];
  graphCostUsd: Scalars['Float']['output'];
  graphTokens: Scalars['Int']['output'];
  ledgerCostUsd: Scalars['Float']['output'];
  ledgerTokens: Scalars['Int']['output'];
  runCostUsd: Scalars['Float']['output'];
  runTokens: Scalars['Int']['output'];
  telemetryEventCostUsd: Scalars['Float']['output'];
  tokens: Scalars['Int']['output'];
  totalsAgree: Scalars['Boolean']['output'];
};

/** Information to aid in pagination. */
export type PageInfo = {
  /** When paginating forwards, the cursor to continue. */
  endCursor?: Maybe<Scalars['String']['output']>;
  /** When paginating forwards, are there more items? */
  hasNextPage: Scalars['Boolean']['output'];
  /** When paginating backwards, are there more items? */
  hasPreviousPage: Scalars['Boolean']['output'];
  /** When paginating backwards, the cursor to continue. */
  startCursor?: Maybe<Scalars['String']['output']>;
};

export type Query = {
  agent: Agent;
  agentRun: Run;
  agentRuns: RunCountedConnection;
  agents: AgentCountedConnection;
  auditLogs: AuditLogCountedConnection;
  dashboardStats: DashboardStats;
  executionTrace: ExecutionTrace;
  orchestratorRun: Run;
  orchestratorRuns: RunCountedConnection;
  ping: Scalars['String']['output'];
  teamRun: Run;
  teamRuns: RunCountedConnection;
  telemetryEvents: TelemetryEventCountedConnection;
  telemetryStats: TelemetryStats;
  viewer: User;
  workspace: Workspace;
  workspaceStats: WorkspaceStats;
  workspaces: WorkspaceCountedConnection;
};


export type QueryAgentArgs = {
  id: Scalars['ID']['input'];
  workspaceId: Scalars['ID']['input'];
};


export type QueryAgentRunArgs = {
  agentId: Scalars['ID']['input'];
  runId: Scalars['ID']['input'];
  workspaceId: Scalars['ID']['input'];
};


export type QueryAgentRunsArgs = {
  after?: InputMaybe<Scalars['String']['input']>;
  agentId: Scalars['ID']['input'];
  before?: InputMaybe<Scalars['String']['input']>;
  first?: InputMaybe<Scalars['Int']['input']>;
  last?: InputMaybe<Scalars['Int']['input']>;
  workspaceId: Scalars['ID']['input'];
};


export type QueryAgentsArgs = {
  after?: InputMaybe<Scalars['String']['input']>;
  before?: InputMaybe<Scalars['String']['input']>;
  first?: InputMaybe<Scalars['Int']['input']>;
  last?: InputMaybe<Scalars['Int']['input']>;
  workspaceId: Scalars['ID']['input'];
};


export type QueryAuditLogsArgs = {
  action?: InputMaybe<AuditAction>;
  after?: InputMaybe<Scalars['String']['input']>;
  before?: InputMaybe<Scalars['String']['input']>;
  first?: InputMaybe<Scalars['Int']['input']>;
  last?: InputMaybe<Scalars['Int']['input']>;
  resourceType?: InputMaybe<Scalars['String']['input']>;
  workspaceId: Scalars['ID']['input'];
};


export type QueryDashboardStatsArgs = {
  days?: Scalars['Int']['input'];
  workspaceId?: InputMaybe<Scalars['ID']['input']>;
};


export type QueryExecutionTraceArgs = {
  executionId: Scalars['ID']['input'];
};


export type QueryOrchestratorRunArgs = {
  orchestratorId: Scalars['ID']['input'];
  runId: Scalars['ID']['input'];
  workspaceId: Scalars['ID']['input'];
};


export type QueryOrchestratorRunsArgs = {
  after?: InputMaybe<Scalars['String']['input']>;
  before?: InputMaybe<Scalars['String']['input']>;
  first?: InputMaybe<Scalars['Int']['input']>;
  last?: InputMaybe<Scalars['Int']['input']>;
  orchestratorId: Scalars['ID']['input'];
  workspaceId: Scalars['ID']['input'];
};


export type QueryTeamRunArgs = {
  runId: Scalars['ID']['input'];
  teamId: Scalars['ID']['input'];
  workspaceId: Scalars['ID']['input'];
};


export type QueryTeamRunsArgs = {
  after?: InputMaybe<Scalars['String']['input']>;
  before?: InputMaybe<Scalars['String']['input']>;
  first?: InputMaybe<Scalars['Int']['input']>;
  last?: InputMaybe<Scalars['Int']['input']>;
  teamId: Scalars['ID']['input'];
  workspaceId: Scalars['ID']['input'];
};


export type QueryTelemetryEventsArgs = {
  after?: InputMaybe<Scalars['String']['input']>;
  before?: InputMaybe<Scalars['String']['input']>;
  eventType?: InputMaybe<Scalars['String']['input']>;
  executionId?: InputMaybe<Scalars['ID']['input']>;
  first?: InputMaybe<Scalars['Int']['input']>;
  last?: InputMaybe<Scalars['Int']['input']>;
  severity?: InputMaybe<EventSeverity>;
  workspaceId: Scalars['ID']['input'];
};


export type QueryTelemetryStatsArgs = {
  days?: Scalars['Int']['input'];
  workspaceId: Scalars['ID']['input'];
};


export type QueryWorkspaceArgs = {
  id: Scalars['ID']['input'];
};


export type QueryWorkspaceStatsArgs = {
  workspaceId: Scalars['ID']['input'];
};


export type QueryWorkspacesArgs = {
  after?: InputMaybe<Scalars['String']['input']>;
  before?: InputMaybe<Scalars['String']['input']>;
  first?: InputMaybe<Scalars['Int']['input']>;
  last?: InputMaybe<Scalars['Int']['input']>;
};

export type RecentRun = {
  agentId: Scalars['ID']['output'];
  agentName?: Maybe<Scalars['String']['output']>;
  costUsd: Scalars['Float']['output'];
  createdAt?: Maybe<Scalars['DateTime']['output']>;
  model: Scalars['String']['output'];
  runId: Scalars['ID']['output'];
  status?: Maybe<Scalars['String']['output']>;
  totalTokens: Scalars['Int']['output'];
};

export type Run = {
  agent?: Maybe<Agent>;
  agentId: Scalars['ID']['output'];
  agentName?: Maybe<Scalars['String']['output']>;
  childRunIds: Array<Scalars['ID']['output']>;
  childRuns: RunCountedConnection;
  completedAt?: Maybe<Scalars['DateTime']['output']>;
  completionTokens: Scalars['Int']['output'];
  costUsd: Scalars['Float']['output'];
  durationMs?: Maybe<Scalars['Int']['output']>;
  errorMessage?: Maybe<Scalars['String']['output']>;
  id: Scalars['ID']['output'];
  input?: Maybe<Scalars['String']['output']>;
  mode: Scalars['String']['output'];
  output?: Maybe<Scalars['String']['output']>;
  parentRun?: Maybe<Run>;
  parentRunId?: Maybe<Scalars['ID']['output']>;
  promptId?: Maybe<Scalars['String']['output']>;
  promptTokens: Scalars['Int']['output'];
  promptVersion?: Maybe<Scalars['Int']['output']>;
  sessionId?: Maybe<Scalars['String']['output']>;
  startedAt?: Maybe<Scalars['DateTime']['output']>;
  status: WorkflowExecutionStatus;
  stepCount: Scalars['Int']['output'];
  steps: RunStepCountedConnection;
  systemPromptVersion?: Maybe<Scalars['Int']['output']>;
  telemetryEvents: TelemetryEventCountedConnection;
  totalTokens: Scalars['Int']['output'];
  trace?: Maybe<ExecutionTrace>;
  triggerSource: Scalars['String']['output'];
  workspaceId: Scalars['ID']['output'];
};


export type RunChildRunsArgs = {
  after?: InputMaybe<Scalars['String']['input']>;
  before?: InputMaybe<Scalars['String']['input']>;
  first?: InputMaybe<Scalars['Int']['input']>;
  last?: InputMaybe<Scalars['Int']['input']>;
};


export type RunStepsArgs = {
  after?: InputMaybe<Scalars['String']['input']>;
  before?: InputMaybe<Scalars['String']['input']>;
  first?: InputMaybe<Scalars['Int']['input']>;
  last?: InputMaybe<Scalars['Int']['input']>;
};


export type RunTelemetryEventsArgs = {
  after?: InputMaybe<Scalars['String']['input']>;
  before?: InputMaybe<Scalars['String']['input']>;
  first?: InputMaybe<Scalars['Int']['input']>;
  last?: InputMaybe<Scalars['Int']['input']>;
};

export type RunCountedConnection = {
  /** Contains the nodes in this connection */
  edges: Array<RunEdge>;
  /** Pagination data for this connection */
  pageInfo: PageInfo;
  totalCount: Scalars['Int']['output'];
};

/** An edge in a connection. */
export type RunEdge = {
  /** A cursor for use in pagination */
  cursor: Scalars['String']['output'];
  /** The item at the end of the edge */
  node: Run;
};

export type RunStep = {
  attempts: Scalars['Int']['output'];
  completionTokens: Scalars['Int']['output'];
  costUsd: Scalars['Float']['output'];
  createdAt?: Maybe<Scalars['DateTime']['output']>;
  durationMs?: Maybe<Scalars['Int']['output']>;
  errorMessage?: Maybe<Scalars['String']['output']>;
  input?: Maybe<Scalars['String']['output']>;
  kind: Scalars['String']['output'];
  model?: Maybe<Scalars['String']['output']>;
  name?: Maybe<Scalars['String']['output']>;
  output?: Maybe<Scalars['String']['output']>;
  promptTokens: Scalars['Int']['output'];
  provider?: Maybe<Scalars['String']['output']>;
  runId?: Maybe<Scalars['ID']['output']>;
  seq: Scalars['Int']['output'];
  status: Scalars['String']['output'];
  toolArgs?: Maybe<Scalars['JSON']['output']>;
  toolName?: Maybe<Scalars['String']['output']>;
  toolVersion?: Maybe<Scalars['String']['output']>;
  userId?: Maybe<Scalars['String']['output']>;
};

export type RunStepCountedConnection = {
  /** Contains the nodes in this connection */
  edges: Array<RunStepEdge>;
  /** Pagination data for this connection */
  pageInfo: PageInfo;
  totalCount: Scalars['Int']['output'];
};

/** An edge in a connection. */
export type RunStepEdge = {
  /** A cursor for use in pagination */
  cursor: Scalars['String']['output'];
  /** The item at the end of the edge */
  node: RunStep;
};

export type TelemetryEvent = {
  attributes?: Maybe<Scalars['JSON']['output']>;
  costUsd?: Maybe<Scalars['Float']['output']>;
  createdAt: Scalars['DateTime']['output'];
  durationMs?: Maybe<Scalars['Int']['output']>;
  errorMessage?: Maybe<Scalars['String']['output']>;
  eventName: Scalars['String']['output'];
  eventType: Scalars['String']['output'];
  id: Scalars['ID']['output'];
  run?: Maybe<Run>;
  severity: EventSeverity;
  traceId?: Maybe<Scalars['String']['output']>;
};

export type TelemetryEventCountedConnection = {
  /** Contains the nodes in this connection */
  edges: Array<TelemetryEventEdge>;
  /** Pagination data for this connection */
  pageInfo: PageInfo;
  totalCount: Scalars['Int']['output'];
};

/** An edge in a connection. */
export type TelemetryEventEdge = {
  /** A cursor for use in pagination */
  cursor: Scalars['String']['output'];
  /** The item at the end of the edge */
  node: TelemetryEvent;
};

export type TelemetryStats = {
  agentRuns: Scalars['Int']['output'];
  auditByAction?: Maybe<Scalars['JSON']['output']>;
  avgDurationMs: Scalars['Float']['output'];
  errors: Scalars['Int']['output'];
  eventsByType?: Maybe<Scalars['JSON']['output']>;
  llmCalls: Scalars['Int']['output'];
  llmCostUsd: Scalars['Float']['output'];
  periodDays: Scalars['Int']['output'];
  telemetryEventCostUsd: Scalars['Float']['output'];
  totalCostUsd: Scalars['Float']['output'];
  totalEvents: Scalars['Int']['output'];
  totalTokens: Scalars['Int']['output'];
};

export type User = {
  avatarUrl?: Maybe<Scalars['String']['output']>;
  createdAt: Scalars['DateTime']['output'];
  email: Scalars['String']['output'];
  fullName?: Maybe<Scalars['String']['output']>;
  id: Scalars['String']['output'];
  isActive: Scalars['Boolean']['output'];
  isSuperuser: Scalars['Boolean']['output'];
  isVerified: Scalars['Boolean']['output'];
  lastLoginAt?: Maybe<Scalars['DateTime']['output']>;
  totpEnabled: Scalars['Boolean']['output'];
  updatedAt?: Maybe<Scalars['DateTime']['output']>;
  username: Scalars['String']['output'];
};

export enum WorkflowExecutionStatus {
  AwaitingApproval = 'AWAITING_APPROVAL',
  Cancelled = 'CANCELLED',
  Completed = 'COMPLETED',
  Failed = 'FAILED',
  Paused = 'PAUSED',
  Pending = 'PENDING',
  Running = 'RUNNING'
}

export type Workspace = {
  agents: AgentCountedConnection;
  createdAt: Scalars['DateTime']['output'];
  description?: Maybe<Scalars['String']['output']>;
  id: Scalars['ID']['output'];
  isDemo: Scalars['Boolean']['output'];
  memberCount: Scalars['Int']['output'];
  name: Scalars['String']['output'];
  ownerId: Scalars['String']['output'];
  role?: Maybe<Scalars['String']['output']>;
  slug: Scalars['String']['output'];
  updatedAt?: Maybe<Scalars['DateTime']['output']>;
};


export type WorkspaceAgentsArgs = {
  after?: InputMaybe<Scalars['String']['input']>;
  before?: InputMaybe<Scalars['String']['input']>;
  first?: InputMaybe<Scalars['Int']['input']>;
  last?: InputMaybe<Scalars['Int']['input']>;
};

export type WorkspaceCountedConnection = {
  /** Contains the nodes in this connection */
  edges: Array<WorkspaceEdge>;
  /** Pagination data for this connection */
  pageInfo: PageInfo;
  totalCount: Scalars['Int']['output'];
};

export type WorkspaceDashboardStats = {
  agentCount: Scalars['Int']['output'];
  artifactCount: Scalars['Int']['output'];
  callCount: Scalars['Int']['output'];
  promptCount: Scalars['Int']['output'];
  recentRuns: Array<RecentRun>;
  runCount: Scalars['Int']['output'];
  secretCount: Scalars['Int']['output'];
  teamCount: Scalars['Int']['output'];
  telemetryErrors: Scalars['Int']['output'];
  telemetryEvents: Scalars['Int']['output'];
  toolCount: Scalars['Int']['output'];
  totalCostUsd: Scalars['Float']['output'];
  totalTokens: Scalars['Int']['output'];
  workflowCount: Scalars['Int']['output'];
};

/** An edge in a connection. */
export type WorkspaceEdge = {
  /** A cursor for use in pagination */
  cursor: Scalars['String']['output'];
  /** The item at the end of the edge */
  node: Workspace;
};

export type WorkspaceStats = {
  agentCount: Scalars['Int']['output'];
  artifactCount: Scalars['Int']['output'];
  memberCount: Scalars['Int']['output'];
  promptCount: Scalars['Int']['output'];
  secretCount: Scalars['Int']['output'];
  toolCount: Scalars['Int']['output'];
  workflowCount: Scalars['Int']['output'];
};

/** Internal type. DO NOT USE DIRECTLY. */
type Exact<T extends { [key: string]: unknown }> = { [K in keyof T]: T[K] };
/** Internal type. DO NOT USE DIRECTLY. */
export type Incremental<T> = T | { [P in keyof T]?: P extends ' $fragmentName' | '__typename' ? T[P] : never };
export type DashboardStatsQueryVariables = Exact<{
  workspaceId?: string | number | null | undefined;
  days?: number | null | undefined;
}>;


export type DashboardStatsQuery = { dashboardStats: { workspaceCount: number, modelCount: number, callCount: number, totalTokens: number, totalCostUsd: number, keyCount: number, configuredProviders: number, firstWs: string | null, isGuest: boolean, isDemo: boolean, demoAvailable: boolean, demoWorkspace: { id: string, name: string } | null, workspaces: Array<{ id: string, name: string, role: string | null, createdAt: string | null }>, workspace: { agentCount: number, workflowCount: number, promptCount: number, toolCount: number, teamCount: number, secretCount: number, artifactCount: number, telemetryEvents: number, telemetryErrors: number, callCount: number, totalTokens: number, totalCostUsd: number, runCount: number, recentRuns: Array<{ runId: string, agentId: string, agentName: string | null, status: string | null, model: string, totalTokens: number, costUsd: number, createdAt: string | null }> } | null } };

export type WorkspaceStatsQueryVariables = Exact<{
  workspaceId: string | number;
}>;


export type WorkspaceStatsQuery = { workspaceStats: { agentCount: number, workflowCount: number, promptCount: number, toolCount: number, artifactCount: number, secretCount: number, memberCount: number } };
