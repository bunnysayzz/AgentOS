"""Provider config mutations (PR 8).

Same service functions and same gates as the REST twins. The
instance writes (put/delete) use the exact REST gate:
``deployment.user_may_write_provider_keys`` (superuser, or any
user when the operator turned on allow_user_provider_keys).
Fetch and test need only a signed-in user, exactly as REST.
Workspace overrides are admin or owner, exactly as REST.
Keys are write-only and never returned: only the masked hint
comes back, same as the queries.
"""

import strawberry
from strawberry.types import Info

from app.core import deployment
from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    _bad_input,
    _forbidden,
    _not_found,
    build_input,
    require_session_only,
    require_signed_in,
    set_fields,
)
from app.graphql.mutations.inputs import (
    FetchModelsInput,
    ProviderConfigInput,
)
from app.graphql.types.catalog import (
    ProviderConfig,
    ProviderModels,
    ProviderTestResult,
    WorkspaceProviderOverride,
)
from app.schemas.mcp import FetchModelsRequest, ProviderConfigCreate
from app.services import provider_service


@strawberry.type
class DeleteProviderConfigPayload:
    """Delete result: the provider name, plus a success flag."""

    success: bool
    provider: str


@strawberry.type
class DeleteWorkspaceProviderOverridePayload:
    """Delete result: the provider name, plus a success flag."""

    success: bool
    provider: str


def _require_provider_write(ctx: GraphQLContext) -> None:
    """Mirror ``api/provider_configs.py:_require_provider_write``.

    Superusers always pass; anyone else only when the operator
    turned on allow_user_provider_keys (default off). The detail
    is REST's own wording.
    """
    if deployment.user_may_write_provider_keys(ctx.db, ctx.user):
        return
    raise _forbidden(
        # Same wording as REST (see provider_configs.py): kept under
        # 200 chars so the frontend displays it instead of a generic error.
        "Only admins can change instance provider keys. Ask an admin "
        "to allow user provider keys, or use a workspace provider "
        "override instead."
    )


async def resolve_put_provider_config(
    info: Info[GraphQLContext, None],
    provider: str,
    input: ProviderConfigInput,
) -> ProviderConfig:
    """Create or update an LLM provider config. REST twin: PUT /mcp/providers/{provider}."""
    ctx = info.context
    require_signed_in(ctx)
    _require_provider_write(ctx)
    data = set_fields(input)
    data["provider"] = provider
    config_in = build_input(ProviderConfigCreate, data)
    try:
        row = await provider_service.upsert_provider_config(ctx.db, config_in)
    except ValueError as exc:
        raise _bad_input(str(exc))
    return ProviderConfig.from_row(row)


async def resolve_delete_provider_config(
    info: Info[GraphQLContext, None], provider: str
) -> DeleteProviderConfigPayload:
    """Delete a provider config. REST twin: DELETE /mcp/providers/{provider}."""
    ctx = info.context
    require_signed_in(ctx)
    _require_provider_write(ctx)
    deleted = await provider_service.delete_provider_config(ctx.db, provider)
    if not deleted:
        raise _not_found(f"Provider '{provider}' not configured")
    return DeleteProviderConfigPayload(success=True, provider=provider)


async def resolve_fetch_provider_models(
    info: Info[GraphQLContext, None],
    provider: str,
    input: FetchModelsInput | None = None,
) -> ProviderModels:
    """Fetch the live model list from a provider. REST twin: POST .../fetch-models.

    A mutation because it makes a live network call. With an
    input (base URL + key) nothing is stored: the custom-provider
    form uses this to fill the model picker before saving.
    """
    ctx = info.context
    require_signed_in(ctx)
    require_session_only()
    body = None
    if input is not None:
        body = build_input(FetchModelsRequest, set_fields(input))
    if not (body and body.api_key and body.base_url):
        _require_provider_write(ctx)
    try:
        models = await provider_service.fetch_provider_models(
            ctx.db,
            provider,
            api_key=(body.api_key if body else None),
            base_url=(body.base_url if body else None),
        )
    except ValueError as exc:
        raise _bad_input(str(exc))
    return ProviderModels.from_row(provider, models)


async def resolve_test_provider(
    info: Info[GraphQLContext, None], provider: str
) -> ProviderTestResult:
    """Test the connection to a configured provider. REST twin: POST .../test."""
    ctx = info.context
    require_signed_in(ctx)
    require_session_only()
    _require_provider_write(ctx)
    success, message = await provider_service.test_connection(ctx.db, provider)
    return ProviderTestResult.from_row(provider, success, message)


async def resolve_put_workspace_provider_override(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    provider: str,
    input: ProviderConfigInput,
) -> WorkspaceProviderOverride:
    """Set or replace a workspace provider override. REST twin: PUT .../providers/{provider} (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    data = set_fields(input)
    data["provider"] = provider
    config_in = build_input(ProviderConfigCreate, data)
    try:
        row = await provider_service.upsert_workspace_provider_config(
            ctx.db, str(workspace["id"]), config_in
        )
    except ValueError as exc:
        raise _bad_input(str(exc))
    return WorkspaceProviderOverride.from_row(row)


async def resolve_delete_workspace_provider_override(
    info: Info[GraphQLContext, None], workspace_id: str, provider: str
) -> DeleteWorkspaceProviderOverridePayload:
    """Delete a workspace provider override. REST twin: DELETE .../providers/{provider} (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    deleted = await provider_service.delete_workspace_provider_config(
        ctx.db, str(workspace["id"]), provider
    )
    if not deleted:
        raise _not_found("No workspace override set for this provider")
    return DeleteWorkspaceProviderOverridePayload(success=True, provider=provider)


async def resolve_fetch_workspace_provider_models(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    provider: str,
    input: FetchModelsInput | None = None,
) -> ProviderModels:
    """Fetch the live model list for a workspace override. REST twin: POST .../fetch-models (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    body = None
    if input is not None:
        body = build_input(FetchModelsRequest, set_fields(input))
    try:
        models = await provider_service.fetch_provider_models(
            ctx.db,
            provider,
            api_key=(body.api_key if body else None),
            base_url=(body.base_url if body else None),
            workspace_id=str(workspace["id"]),
        )
    except ValueError as exc:
        raise _bad_input(str(exc))
    return ProviderModels.from_row(provider, models)


async def resolve_test_workspace_provider(
    info: Info[GraphQLContext, None], workspace_id: str, provider: str
) -> ProviderTestResult:
    """Test a workspace override's key. REST twin: POST .../test (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    success, message = await provider_service.test_workspace_provider_connection(
        ctx.db, str(workspace["id"]), provider
    )
    return ProviderTestResult.from_row(provider, success, message)
