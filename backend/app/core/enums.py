"""Shared enum vocabulary for AgentOS Studio (T22, B16/B17).

These enums used to live on the dead SQLAlchemy ORM models in
``app.models`` (never queried at runtime; the real rows are plain dicts
in the document store). The ORM package is deleted; the enums live here
so routers, services, schemas, and GraphQL types keep importing the
same names with the same values. Nothing about the values changed.
"""

import enum


class MembershipRole(str, enum.Enum):
    OWNER = "owner"
    ADMIN = "admin"
    MEMBER = "member"
    VIEWER = "viewer"


class AgentStatus(str, enum.Enum):
    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"
    ARCHIVED = "archived"


class ExecutionStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PAUSED = "paused"
    # A run parked at an approval gate is its own state, not a pause:
    # the legacy projection used to collapse it to "paused" and the
    # runs list showed it as awaiting_approval, so the same run read
    # as two different states. It keeps its own value here.
    AWAITING_APPROVAL = "awaiting_approval"


class LLMProvider(str, enum.Enum):
    # Major providers (native SDKs)
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    GOOGLE = "google"
    GOOGLE_VERTEX = "google_vertex"
    AZURE = "azure"
    AZURE_COGNITIVE = "azure_cognitive"
    AWS_BEDROCK = "aws_bedrock"
    OLLAMA = "ollama"
    CUSTOM = "custom"
    XAI = "xai"
    COHERE = "cohere"
    PERPLEXITY = "perplexity"
    TOGETHERAI = "togetherai"
    VERCEL = "vercel"
    GITLAB = "gitlab"
    WATSONX = "watsonx"

    # OpenAI-compatible providers (from models.dev -172+ providers)
    BLUESMINDS = "bluesminds"
    GROQ = "groq"
    CEREBRAS = "cerebras"
    OPENROUTER = "openrouter"
    MISTRAL = "mistral"
    HUGGINGFACE = "huggingface"
    NVIDIA_NIM = "nvidia_nim"
    GITHUB_MODELS = "github_models"
    GITHUB_COPILOT = "github_copilot"
    CLOUDFLARE = "cloudflare"
    CLOUDFLARE_AI_GATEWAY = "cloudflare_ai_gateway"
    SHUTTLEAI = "shuttleai"
    AIHUBMIX = "aihubmix"
    KLUSTER_AI = "kluster_ai"
    ZHIPU_ZAI = "zhipu_zai"
    TOGETHER_AI = "together_ai"
    SAMBANOVA = "sambanova"
    HYPERBOLIC = "hyperbolic"
    FIREWORKS = "fireworks"
    DEEPINFRA = "deepinfra"
    NOVITA = "novita"
    AIML_API = "aiml_api"
    SWIFTROUTER = "swiftrouter"
    DEEPSEEK = "deepseek"
    API_FREE_LLM = "apifreellm"
    LLMAPI = "llmapi"
    POLLINATIONS = "pollinations"
    NAGA_AI = "naga_ai"
    AGENTROUTER = "agentrouter"
    DATABRICKS = "databricks"
    DIGITALOCEAN = "digitalocean"
    MOONSHOTAI = "moonshotai"
    VENICE = "venice"
    POOLSIDE = "poolside"
    IO_NET = "io_net"
    NEBIUS = "nebius"
    SCALEWAY = "scaleway"
    OVHCLOUD = "ovhcloud"
    SNOWFLAKE = "snowflake_cortex"
    HELICONE = "helicone"
    MODAL = "modal"
    BASETEN = "baseten"
    CORTECS = "cortecs"
    LLAMA = "llama"
    OLLAMA_CLOUD = "ollama_cloud"
    OPENCODE = "opencode"
    UPSTAGE = "upstage"
    SILICONFLOW = "siliconflow"
    ALIBABA = "alibaba"
    TENCENT = "tencent"
    XIAOMI = "xiaomi"
    Z_AI = "zai"
    STEPFUN = "stepfun"
    FRIENDLI = "friendli"
    CRUSOE = "crusoe"
    HETZNER = "hetzner"
    VULTR = "vultr"
    MEGANOVA = "meganova"
    CHUTES = "chutes"
    CLARIFAI = "clarifai"
    KILO = "kilo"
    ABACUS = "abacus"
    AI_302 = "302ai"
    ANYAPI = "anyapi"
    REGOLO = "regolo_ai"
    REQUESTY = "requesty"
    ZENMUX = "zenmux"
    SARVAM = "sarvam"
    SCX_AI = "scx_ai"
    INFERENCE = "inference"
    PERPLEXITY_AGENT = "perplexity_agent"


class ModelCapability(str, enum.Enum):
    CHAT = "chat"
    COMPLETION = "completion"
    EMBEDDING = "embedding"
    IMAGE_GENERATION = "image_generation"
    VISION = "vision"
    FUNCTION_CALLING = "function_calling"
    STREAMING = "streaming"


class PromptType(str, enum.Enum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TEMPLATE = "template"


class SecretProvider(str, enum.Enum):
    BUILTIN = "builtin"
    VAULT = "vault"
    AWS_SECRETS = "aws_secrets"
    GCP_SECRETS = "gcp_secrets"


class ToolType(str, enum.Enum):
    BUILTIN = "builtin"
    CUSTOM = "custom"
    MCP = "mcp"
    WEBHOOK = "webhook"
    HTTP = "http"
    CONNECTOR = "connector"
    PYTHON = "python"


class ToolAuthType(str, enum.Enum):
    NONE = "none"
    API_KEY = "api_key"
    OAUTH2 = "oauth2"
    BEARER = "bearer"


class EventSeverity(str, enum.Enum):
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


class AuditAction(str, enum.Enum):
    CREATE = "create"
    READ = "read"
    UPDATE = "update"
    DELETE = "delete"
    LOGIN = "login"
    LOGOUT = "logout"
    EXPORT = "export"
    EXECUTE = "execute"
    APPROVE = "approve"
    REJECT = "reject"
    ROLE_CHANGE = "role_change"


class WorkflowStatus(str, enum.Enum):
    DRAFT = "draft"
    ACTIVE = "active"
    DISABLED = "disabled"
    ARCHIVED = "archived"


class WorkflowExecutionStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PAUSED = "paused"
    AWAITING_APPROVAL = "awaiting_approval"


class NodeType(str, enum.Enum):
    AGENT_CALL = "agent_call"
    TOOL_CALL = "tool_call"
    LLM_CALL = "llm_call"
    CONDITION = "condition"
    LOOP = "loop"
    HUMAN_INPUT = "human_input"
    APPROVAL_GATE = "approval_gate"
    SUB_WORKFLOW = "sub_workflow"
    PROMPT = "prompt"
    FUNCTION = "function"
    SWITCH = "switch"
    MERGE = "merge"
    ORCHESTRATOR = "orchestrator"
    GUARDRAIL = "guardrail"
    TRANSFORM = "transform"
    WAIT = "wait"
    DELIVER = "deliver"
    ARTIFACT = "artifact"


class NodeStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"
    AWAITING_INPUT = "awaiting_input"
