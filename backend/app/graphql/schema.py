"""GraphQL schema for AgentOS.

PR 2 adds the ``viewer`` query on top of the PR 1 ``ping`` probe, so
the context from ``app/graphql/context.py`` is proven end to end.
Real domain fields land field by field from PR 3 on. No business
logic lives in resolvers: they call the same services REST calls.
"""

from datetime import datetime, timezone

import strawberry
from strawberry.extensions import DisableIntrospection
from strawberry.schema.config import StrawberryConfig
from strawberry.types import Info

from app.core.config import settings
from app.graphql.context import GraphQLContext


@strawberry.type
class User:
    """The current user, mirroring ``schemas/user.py`` UserResponse.

    No password fields anywhere: the hash, the TOTP secret and the
    backup codes are stripped by ``auth_service.normalize_user``
    before a user dict ever reaches a schema.
    """

    id: str
    email: str
    username: str
    full_name: str | None
    is_active: bool
    is_superuser: bool
    is_verified: bool
    totp_enabled: bool
    avatar_url: str | None
    last_login_at: datetime | None
    created_at: datetime
    updated_at: datetime | None


def _as_datetime(value) -> datetime | None:
    """Parse the ISO strings the user dict stores into datetimes."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _user_from_dict(user: dict) -> User:
    created_at = _as_datetime(user.get("created_at"))
    return User(
        id=str(user.get("id") or ""),
        email=str(user.get("email") or ""),
        username=str(user.get("username") or ""),
        full_name=user.get("full_name"),
        is_active=bool(user.get("is_active", False)),
        is_superuser=bool(user.get("is_superuser", False)),
        is_verified=bool(user.get("is_verified", False)),
        totp_enabled=bool(user.get("totp_enabled", False)),
        avatar_url=user.get("avatar_url"),
        last_login_at=_as_datetime(user.get("last_login_at")),
        created_at=created_at or datetime.now(timezone.utc),
        updated_at=_as_datetime(user.get("updated_at")),
    )


@strawberry.type
class Query:
    @strawberry.field
    def ping(self) -> str:
        return "pong"

    @strawberry.field
    def viewer(self, info: Info[GraphQLContext, None]) -> User:
        """The current user: signed-in user, local user, or guest.

        The context user is never None, so this always resolves.
        Guests get the synthetic guest user (id ``guest``).
        """
        return _user_from_dict(info.context.user)


def _build_schema() -> strawberry.Schema:
    # Introspection is blocked in production with Strawberry's own
    # DisableIntrospection extension (graphql-core's
    # NoSchemaIntrospectionCustomRule underneath). In DEBUG the
    # extension is off, so GraphiQL can introspect locally.
    extensions = [] if settings.DEBUG else [DisableIntrospection]
    return strawberry.Schema(
        query=Query,
        config=StrawberryConfig(auto_camel_case=True, relay_max_results=100),
        extensions=extensions,
    )


schema = _build_schema()
