"""Prompt and PromptVersion GraphQL types (PR 6).

Mirror ``schemas/prompt.py`` ``PromptResponse`` and
``PromptVersionResponse`` field for field. The nested ``versions``
connection on Prompt runs under the prompt the parent resolver
already checked, through the same ``list_versions`` service the
top-level ``promptVersions`` query calls.
"""

from datetime import datetime, timezone

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext
from app.graphql.pagination import CountedConnection, build_connection, fetch_all
from app.graphql.types.common import parse_datetime
from app.services import prompt_service


@strawberry.type
class PromptVersion:
    """One version of a prompt."""

    id: strawberry.ID
    prompt_id: strawberry.ID
    version: int
    content: str
    template_variables: list[str] | None
    commit_message: str | None
    token_count: int | None
    char_count: int | None
    created_at: datetime

    @staticmethod
    def from_row(row: dict) -> "PromptVersion":
        return PromptVersion(
            id=strawberry.ID(str(row.get("id") or "")),
            prompt_id=strawberry.ID(str(row.get("prompt_id") or "")),
            version=int(row.get("version") or 0),
            content=str(row.get("content") or ""),
            template_variables=row.get("template_variables"),
            commit_message=row.get("commit_message"),
            token_count=row.get("token_count"),
            char_count=row.get("char_count"),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
        )


PromptVersionConnection = CountedConnection[PromptVersion]


@strawberry.type
class Prompt:
    """One prompt in the registry."""

    id: strawberry.ID
    workspace_id: strawberry.ID | None
    name: str
    slug: str | None
    description: str | None
    prompt_type: str
    is_public: bool
    tags: list[str] | None
    current_version: int
    # Promotion labels (#502): version each label points at.
    staging_version: int | None
    production_version: int | None
    created_at: datetime
    updated_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "Prompt":
        return Prompt(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id")))
            if row.get("workspace_id")
            else None,
            name=str(row.get("name") or ""),
            slug=row.get("slug"),
            description=row.get("description"),
            prompt_type=str(row.get("prompt_type") or "template"),
            is_public=bool(row.get("is_public", False)),
            tags=row.get("tags"),
            current_version=int(row.get("current_version") or 0),
            staging_version=(row.get("labels") or {}).get("staging"),
            production_version=(row.get("labels") or {}).get("production"),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
            updated_at=parse_datetime(row.get("updated_at")),
        )

    @strawberry.field
    async def versions(
        self,
        info: Info[GraphQLContext, None],
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> PromptVersionConnection:
        """Versions of this prompt, newest first.

        The parent resolver already checked this prompt is
        readable, so no second check here. Rows come from the
        same service the top-level ``promptVersions`` query calls.
        """
        ctx = info.context
        rows, total = await fetch_all(
            lambda page, page_size: prompt_service.list_versions(
                ctx.db, str(self.id), page=page, page_size=page_size
            )
        )
        return build_connection(
            PromptVersionConnection,
            [PromptVersion.from_row(row) for row in rows],
            total,
            info,
            before=before,
            after=after,
            first=first,
            last=last,
        )


PromptConnection = CountedConnection[Prompt]


@strawberry.type
class RenderedPrompt:
    """A prompt rendered with variables: pure compute, no write."""

    content: str
    prompt_id: strawberry.ID
    version: int
