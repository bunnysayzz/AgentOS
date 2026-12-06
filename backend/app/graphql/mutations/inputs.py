"""GraphQL input types for the PR 7 mutations.

Each input mirrors its REST request body field for field, so a
resolver builds the same Pydantic model REST validates and hands
it to the same service function. Optional fields default to
``strawberry.UNSET``: the resolver only passes fields the client
actually sent, so Pydantic defaults apply on create and
``exclude_unset`` keeps untouched fields alone on update.
"""

from datetime import datetime

import strawberry
from strawberry import UNSET
from strawberry.scalars import JSON

from app.graphql.types.agent import AgentStatus
from app.models.prompt import PromptType as PromptTypeModel
from app.models.secret import SecretProvider as SecretProviderModel
from app.models.tool import ToolAuthType as ToolAuthTypeModel
from app.models.tool import ToolType as ToolTypeModel

PromptType = strawberry.enum(PromptTypeModel)
SecretProvider = strawberry.enum(SecretProviderModel)
ToolAuthType = strawberry.enum(ToolAuthTypeModel)
ToolType = strawberry.enum(ToolTypeModel)


# ─── Workspaces ─────────────────────────────────────────


@strawberry.input
class WorkspaceCreateInput:
    """Mirrors ``schemas/workspace.py`` ``WorkspaceCreate``."""

    name: str
    description: str | None = UNSET
    slug: str | None = UNSET


@strawberry.input
class WorkspaceUpdateInput:
    """Mirrors ``schemas/workspace.py`` ``WorkspaceUpdate``."""

    name: str | None = UNSET
    description: str | None = UNSET
    settings: JSON | None = UNSET


# ─── Agents ─────────────────────────────────────────────


@strawberry.input
class AgentCreateInput:
    """Mirrors ``schemas/agent.py`` ``AgentCreate``."""

    name: str
    description: str | None = UNSET
    system_prompt: str | None = UNSET
    prompt_id: str | None = UNSET
    prompt_version: int | None = UNSET
    model_provider: str | None = UNSET
    model_name: str | None = UNSET
    temperature: float | None = UNSET
    max_tokens: int | None = UNSET
    config: JSON | None = UNSET
    tool_ids: list[str] | None = UNSET


@strawberry.input
class AgentUpdateInput:
    """Mirrors ``schemas/agent.py`` ``AgentUpdate``."""

    name: str | None = UNSET
    description: str | None = UNSET
    system_prompt: str | None = UNSET
    prompt_id: str | None = UNSET
    prompt_version: int | None = UNSET
    model_provider: str | None = UNSET
    model_name: str | None = UNSET
    temperature: float | None = UNSET
    max_tokens: int | None = UNSET
    config: JSON | None = UNSET
    tool_ids: list[str] | None = UNSET
    status: AgentStatus | None = UNSET


# ─── Prompts ────────────────────────────────────────────


@strawberry.input
class PromptCreateInput:
    """Mirrors ``schemas/prompt.py`` ``PromptCreate``."""

    name: str
    slug: str | None = UNSET
    description: str | None = UNSET
    prompt_type: PromptType | None = UNSET
    is_public: bool | None = UNSET
    tags: list[str] | None = UNSET
    initial_content: str | None = UNSET


@strawberry.input
class PromptUpdateInput:
    """Mirrors ``schemas/prompt.py`` ``PromptUpdate``."""

    name: str | None = UNSET
    description: str | None = UNSET
    is_public: bool | None = UNSET
    tags: list[str] | None = UNSET


@strawberry.input
class PromptVersionCreateInput:
    """Mirrors ``schemas/prompt.py`` ``PromptVersionCreate``."""

    content: str
    template_variables: list[str] | None = UNSET
    commit_message: str | None = UNSET


# ─── Tools ──────────────────────────────────────────────


@strawberry.input
class ToolCreateInput:
    """Mirrors ``schemas/tool.py`` ``ToolCreate``."""

    name: str
    slug: str | None = UNSET
    description: str | None = UNSET
    tool_type: ToolType | None = UNSET
    schema_definition: JSON | None = UNSET
    parameters: JSON | None = UNSET
    retry_config: JSON | None = UNSET
    auth_type: ToolAuthType | None = UNSET
    auth_config: JSON | None = UNSET
    is_public: bool | None = UNSET
    tags: list[str] | None = UNSET
    source: str | None = UNSET


@strawberry.input
class ToolUpdateInput:
    """Mirrors ``schemas/tool.py`` ``ToolUpdate``."""

    name: str | None = UNSET
    description: str | None = UNSET
    source: str | None = UNSET
    schema_definition: JSON | None = UNSET
    parameters: JSON | None = UNSET
    retry_config: JSON | None = UNSET
    auth_type: ToolAuthType | None = UNSET
    auth_config: JSON | None = UNSET
    is_active: bool | None = UNSET
    tags: list[str] | None = UNSET


# ─── Secrets and API keys ───────────────────────────────


@strawberry.input
class SecretCreateInput:
    """Mirrors ``schemas/secret.py`` ``SecretCreate``.

    The value is write-only, never returned.
    """

    name: str
    slug: str | None = UNSET
    description: str | None = UNSET
    value: str
    provider: SecretProvider | None = UNSET
    environment: str | None = UNSET


@strawberry.input
class SecretUpdateInput:
    """Mirrors ``schemas/secret.py`` ``SecretUpdate``."""

    name: str | None = UNSET
    description: str | None = UNSET
    value: str | None = UNSET
    is_active: bool | None = UNSET


@strawberry.input
class ApiKeyCreateInput:
    """Mirrors ``schemas/user.py`` ``ApiKeyCreate``."""

    name: str
    scopes: list[str] | None = UNSET
    expires_at: datetime | None = UNSET
