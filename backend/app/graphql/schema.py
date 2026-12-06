"""GraphQL schema for AgentOS.

PR 1 ships the mount and the smallest valid schema: a single probe
field. Real query fields land field by field from PR 2 on. A Query
type with no fields is invalid GraphQL (graphql-core rejects it with
"Type Query must define one or more fields"), so `ping` is the
placeholder that proves the endpoint answers.
"""

import strawberry
from strawberry.extensions import DisableIntrospection
from strawberry.schema.config import StrawberryConfig

from app.core.config import settings


@strawberry.type
class Query:
    @strawberry.field
    def ping(self) -> str:
        return "pong"


async def get_graphql_context() -> dict:
    """Minimal context getter for PR 1.

    The full context (auth, db, loaders) lands in PR 2 as
    `app/graphql/context.py`. For now the endpoint answers
    unauthenticated so the empty-schema probe and the snapshot test
    can run against the mounted route.
    """
    return {}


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
