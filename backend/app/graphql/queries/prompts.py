"""Prompt queries (PR 6).

Each resolver calls the same service function its REST twin calls,
with the same workspace check through ``require_workspace`` from
``context.py``. No business logic lives in resolvers.

Access follows REST's ``get_prompt_for_read``: public prompts (no
workspace) are readable by everyone, demo workspace prompts are
readable by everyone, anything else needs a workspace membership.
The workspace-scoped list and single queries run the read check on
the workspace first, which enforces the same rule; the
prompt-by-id version and render paths check the prompt's own
workspace instead, so a public or demo prompt stays readable there
too. ``renderPrompt`` is a query, not a mutation: rendering is
pure compute over a prompt plus variables, no write.
"""

from graphql import GraphQLError
from strawberry.scalars import JSON
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection, fetch_all
from app.graphql.types.prompt import (
    Prompt,
    PromptConnection,
    PromptVersion,
    PromptVersionConnection,
    RenderedPrompt,
)
from app.services import demo_service, prompt_service


def _not_found(detail: str = "Prompt not found") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


async def resolve_prompts(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> PromptConnection:
    """Prompts in a workspace. REST twin: GET /workspaces/{id}/prompts."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    rows, total = await fetch_all(
        lambda page, page_size: prompt_service.list_workspace_prompts(
            ctx.db, str(workspace["id"]), page=page, page_size=page_size
        )
    )
    return build_connection(
        PromptConnection,
        [Prompt.from_row(row) for row in rows],
        total,
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_prompt(
    info: Info[GraphQLContext, None], workspace_id: str, prompt_id: str
) -> Prompt:
    """One prompt in a workspace. REST twin: GET /prompts/{id}.

    A prompt that lives in another workspace 404s here.
    """
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    row = await prompt_service.get_prompt_by_id(ctx.db, str(prompt_id))
    if row is None:
        raise _not_found()
    row_ws = row.get("workspace_id")
    if row_ws is not None and str(row_ws) != str(workspace["id"]):
        raise _not_found()
    return Prompt.from_row(row)


async def resolve_public_prompts(
    info: Info[GraphQLContext, None],
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> PromptConnection:
    """Public prompts. REST twin: GET /prompts/public.

    Public to everyone, guests included, exactly as REST.
    """
    ctx = info.context
    rows, total = await fetch_all(
        lambda page, page_size: prompt_service.list_workspace_prompts(
            ctx.db, None, page=page, page_size=page_size
        )
    )
    return build_connection(
        PromptConnection,
        [Prompt.from_row(row) for row in rows],
        total,
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def _prompt_for_read(ctx: GraphQLContext, prompt_id: str) -> dict:
    """Load a prompt the caller may read, mirroring get_prompt_for_read.

    Public prompts and demo workspace prompts are readable by guests;
    a signed-in caller never reads the demo workspace. Anything else
    needs a membership in the prompt's workspace. A prompt in a
    workspace the caller cannot read 404s here, not 403s, so the
    prompt does not leak its existence.
    """
    from app.api.deps import is_guest_user

    row = await prompt_service.get_prompt_by_id(ctx.db, str(prompt_id))
    if row is None:
        raise _not_found()
    if not row.get("workspace_id"):
        return row
    demo = await demo_service.get_demo_workspace(ctx.db)
    if demo is not None and str(row.get("workspace_id")) == str(demo["id"]):
        if is_guest_user(ctx.user):
            return row
        raise _not_found()
    try:
        await require_workspace(ctx, str(row.get("workspace_id")), "read")
    except GraphQLError:
        raise _not_found()
    return row


async def resolve_prompt_versions(
    info: Info[GraphQLContext, None],
    prompt_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> PromptVersionConnection:
    """Versions of a prompt. REST twin: GET /prompts/{id}/versions."""
    ctx = info.context
    row = await _prompt_for_read(ctx, prompt_id)
    rows, total = await fetch_all(
        lambda page, page_size: prompt_service.list_versions(
            ctx.db, str(row["id"]), page=page, page_size=page_size
        )
    )
    return build_connection(
        PromptVersionConnection,
        [PromptVersion.from_row(version) for version in rows],
        total,
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_prompt_version(
    info: Info[GraphQLContext, None], prompt_id: str, version: int
) -> PromptVersion:
    """One version of a prompt. REST twin: GET /prompts/{id}/versions/{v}."""
    ctx = info.context
    row = await _prompt_for_read(ctx, prompt_id)
    version_row = await prompt_service.get_version(ctx.db, str(row["id"]), version)
    if version_row is None:
        raise _not_found("Version not found")
    return PromptVersion.from_row(version_row)


async def resolve_render_prompt(
    info: Info[GraphQLContext, None],
    prompt_id: str,
    variables: JSON | None = None,
    version: int | None = None,
) -> RenderedPrompt:
    """Render a prompt template with variables.

    REST twin: POST /prompts/{id}/render. A query, not a mutation:
    rendering is pure compute, no write.
    """
    ctx = info.context
    row = await _prompt_for_read(ctx, prompt_id)
    try:
        content = await prompt_service.render_prompt(
            ctx.db, row, variables, version=version
        )
    except prompt_service.VersionNotFoundError:
        raise _not_found("Version not found")
    return RenderedPrompt(
        content=content,
        prompt_id=str(row["id"]),
        version=version or int(row.get("current_version") or 0),
    )
