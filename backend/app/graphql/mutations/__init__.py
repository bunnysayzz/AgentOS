"""GraphQL mutation resolvers, one module per domain (PR 7)."""

from app.graphql.mutations.agents import (
    resolve_create_agent,
    resolve_delete_agent,
    resolve_publish_agent,
    resolve_unpublish_agent,
    resolve_update_agent,
)
from app.graphql.mutations.prompts import (
    resolve_create_prompt,
    resolve_create_prompt_version,
    resolve_delete_prompt,
    resolve_rollback_prompt_version,
    resolve_update_prompt,
)
from app.graphql.mutations.secrets import (
    resolve_create_api_key,
    resolve_create_secret,
    resolve_delete_api_key,
    resolve_delete_secret,
    resolve_update_secret,
)
from app.graphql.mutations.tools import (
    resolve_create_tool,
    resolve_delete_tool,
    resolve_execute_tool,
    resolve_update_tool,
)
from app.graphql.mutations.workspaces import (
    resolve_create_workspace,
    resolve_delete_workspace,
    resolve_update_workspace,
)

__all__ = [
    "resolve_create_agent",
    "resolve_create_api_key",
    "resolve_create_prompt",
    "resolve_create_prompt_version",
    "resolve_create_secret",
    "resolve_create_tool",
    "resolve_create_workspace",
    "resolve_delete_agent",
    "resolve_delete_api_key",
    "resolve_delete_prompt",
    "resolve_delete_secret",
    "resolve_delete_tool",
    "resolve_delete_workspace",
    "resolve_execute_tool",
    "resolve_publish_agent",
    "resolve_rollback_prompt_version",
    "resolve_unpublish_agent",
    "resolve_update_agent",
    "resolve_update_prompt",
    "resolve_update_secret",
    "resolve_update_tool",
    "resolve_update_workspace",
]
