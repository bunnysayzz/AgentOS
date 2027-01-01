"""Collection-name registry for AgentOS Studio (T22, B16).

Every document-store collection the app reads or writes is spelled
exactly once, here. Services, routers, GraphQL resolvers, and scripts
import the constant instead of spelling the string: a typo in a
collection string used to silently read/write a different collection
with no error, and the same name was defined separately in a dozen
modules (``WORKSPACES`` in three places, ``LLM_CALLS`` in two,
``MODEL_REGISTRY`` vs ``MODEL_REGISTRY_COLLECTION`` for the same
collection). The strings are unchanged; only the spelling site moved.

``ALL_COLLECTIONS`` is the closed set of names the app owns. Tests
assert no string literal collection name survives anywhere else in
``app/`` (see ``tests/test_target_t22_collections.py``).
"""

# ─── Identity and workspaces ───────────────────────────────────────
USERS = "users"
WORKSPACES = "workspaces"
WORKSPACE_MEMBERS = "workspace_members"
# ``workspace_service`` and ``account_service`` both spelled this
# collection as MEMBERS; one name now.
MEMBERS = "workspace_members"
API_KEYS = "api_keys"
SESSIONS = "sessions"
SSO_STATES = "sso_states"
TEAM_INVITES = "team_invites"
ACTIVITY_LOG = "activity_log"
ACCOUNT_SECURITY = "account_security"
# One time verify and reset tokens for local accounts, hash only.
EMAIL_TOKENS = "email_tokens"

# ─── Agents, tools, prompts ────────────────────────────────────────
AGENTS = "agents"
TOOLS = "tools"
TOOL_EXECUTIONS = "tool_executions"
PROMPTS = "prompts"
PROMPT_VERSIONS = "prompt_versions"
SECRETS = "secrets"
ARTIFACTS = "artifacts"
MEMORY = "memory_entries"
CUSTOM_MCP_SERVERS = "custom_mcp_servers"
CONNECTOR_CONNECTIONS = "connector_connections"
CONNECTOR_APPROVALS = "connector_approvals"
# Host-level OAuth apps (one-click connectors, #415): the client
# secret lives only as an encrypted blob in this collection (or in
# env), never in any API/GraphQL/export payload. State rows are the
# short-lived, single-use OAuth flow binding (workspace + member).
CONNECTOR_OAUTH_APPS = "connector_oauth_apps"
CONNECTOR_OAUTH_STATES = "connector_oauth_states"
KNOWLEDGE_DOCUMENTS = "knowledge_documents"
KNOWLEDGE_CHUNKS = "knowledge_chunks"
PROVIDER_CONFIGS = "provider_configs"
WORKSPACE_PROVIDER_CONFIGS = "workspace_provider_configs"
MODEL_REGISTRY = "model_registry"
MCP_MARKETPLACE_COLLECTION = "mcp_marketplace"
GALLERY_SNAPSHOTS = "gallery_snapshots"
CORRECTION_LESSONS = "correction_lessons"
AGENT_SKILLS = "agent_skills"
ORDERS = "orders"
WHATSAPP_EVENTS = "whatsapp_events"

# ─── Runs, costs, telemetry ────────────────────────────────────────
RUNS = "agent_runs"
RUN_STEPS = "agent_run_steps"
LLM_CALLS = "llm_calls"
BUDGET_RESERVATIONS = "budget_reservations"
EVENTS = "telemetry_events"
AUDIT = "audit_logs"
ADMIN_AUDIT = "admin_audit"
LOG_EVENTS = "log_events"
LOG_SINKS = "log_sinks"
LOG_OUTBOX = "log_outbox"
LOG_DEAD_LETTERS = "log_dead_letters"

# ─── Teams, orchestrators, workflows ───────────────────────────────
AGENT_TEAMS = "agent_teams"
ORCHESTRATORS = "orchestrators"
WORKFLOWS = "workflows"
WORKFLOW_EXECUTIONS = "workflow_executions"
WORKFLOW_STATIC = "workflow_static"
NODES = "execution_graph_nodes"
RUN_SCHEDULES = "run_schedules"
RUN_QUEUE = "run_queue"

# ─── Evals and A/B tests ───────────────────────────────────────────
EVAL_SUITES = "eval_suites"
EVAL_RUNS = "eval_runs"
EVAL_RESULTS = "eval_results"
AB_TESTS = "ab_tests"
AB_VARIANTS = "ab_variants"
AB_RESULTS = "ab_results"
# Batch 16 (#539): pairwise preferences and prompt experiment records.
PAIRWISE_PREFERENCES = "pairwise_preferences"
PROMPT_EXPERIMENTS = "prompt_experiments"

# ─── Webhooks ──────────────────────────────────────────────────────
SUBSCRIPTIONS = "webhook_subscriptions"
DELIVERIES = "webhook_deliveries"
TOKENS = "webhook_tokens"
WEBHOOK_LOGS = "webhook_logs"

# ─── Deployment and scheduler state ────────────────────────────────
DEPLOYMENT_SETTINGS = "deployment_settings"
SCHEDULER_CLAIMS = "scheduler_claims"
IDEMPOTENCY_KEYS = "idempotency_keys"
SYSTEM_STATE = "system_state"
# Batch 10 governance (#409-#414): policy versions from the simulator,
# incident quarantines, per-agent identities, cost reconciliations.
POLICY_VERSIONS = "policy_versions"
QUARANTINES = "quarantines"
AGENT_IDENTITIES = "agent_identities"
COST_RECONCILIATIONS = "cost_reconciliations"
# Hosted free tier (demo/hosted mode only): signup ledger for the
# daily cap and velocity checks, waitlist, per-tool daily usage.
HOSTED_SIGNUPS = "hosted_signups"
HOSTED_WAITLIST = "hosted_waitlist"
HOSTED_TOOL_USAGE = "hosted_tool_usage"

#: Closed set of collection names the app owns. A name outside this set
#: is either a typo or a new collection that belongs in this file.
ALL_COLLECTIONS = frozenset(
    {
        USERS,
        WORKSPACES,
        WORKSPACE_MEMBERS,
        API_KEYS,
        SESSIONS,
        SSO_STATES,
        TEAM_INVITES,
        ACTIVITY_LOG,
        ACCOUNT_SECURITY,
        EMAIL_TOKENS,
        AGENTS,
        TOOLS,
        TOOL_EXECUTIONS,
        PROMPTS,
        PROMPT_VERSIONS,
        SECRETS,
        ARTIFACTS,
        MEMORY,
        CUSTOM_MCP_SERVERS,
        CONNECTOR_CONNECTIONS,
        CONNECTOR_APPROVALS,
        CONNECTOR_OAUTH_APPS,
        CONNECTOR_OAUTH_STATES,
        KNOWLEDGE_DOCUMENTS,
        KNOWLEDGE_CHUNKS,
        PROVIDER_CONFIGS,
        WORKSPACE_PROVIDER_CONFIGS,
        MODEL_REGISTRY,
        MCP_MARKETPLACE_COLLECTION,
        GALLERY_SNAPSHOTS,
        CORRECTION_LESSONS,
        AGENT_SKILLS,
        ORDERS,
        WHATSAPP_EVENTS,
        RUNS,
        RUN_STEPS,
        LLM_CALLS,
        BUDGET_RESERVATIONS,
        EVENTS,
        AUDIT,
        ADMIN_AUDIT,
        LOG_EVENTS,
        LOG_SINKS,
        LOG_OUTBOX,
        LOG_DEAD_LETTERS,
        AGENT_TEAMS,
        ORCHESTRATORS,
        WORKFLOWS,
        WORKFLOW_EXECUTIONS,
        WORKFLOW_STATIC,
        NODES,
        RUN_SCHEDULES,
        RUN_QUEUE,
        EVAL_SUITES,
        EVAL_RUNS,
        EVAL_RESULTS,
        AB_TESTS,
        AB_VARIANTS,
        AB_RESULTS,
        PAIRWISE_PREFERENCES,
        PROMPT_EXPERIMENTS,
        SUBSCRIPTIONS,
        DELIVERIES,
        TOKENS,
        WEBHOOK_LOGS,
        DEPLOYMENT_SETTINGS,
        SCHEDULER_CLAIMS,
        IDEMPOTENCY_KEYS,
        SYSTEM_STATE,
        POLICY_VERSIONS,
        QUARANTINES,
        AGENT_IDENTITIES,
        COST_RECONCILIATIONS,
        HOSTED_SIGNUPS,
        HOSTED_WAITLIST,
        HOSTED_TOOL_USAGE,
    }
)
