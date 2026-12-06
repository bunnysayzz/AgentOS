"""Per-request DataLoaders for GraphQL (PR 2: container only).

The Loaders object is built fresh inside ``get_graphql_context`` for
every request. Never module-level, never shared across requests: a
shared loader cache would leak rows between users.

Full batch functions land with the queries that need them (PR 3+):
``agent_by_id``, ``workspace_by_id``, ``run_by_id``,
``runs_by_agent_id``, ``steps_by_run_id``, ``prompt_by_id``,
``tool_by_id``, ``members_by_workspace_id``, ``events_by_run_id``
(ARCHITECTURE.md section 9). Until then the container is empty on
purpose, so the context shape is final without any loader doing
work it has no query for yet.
"""

from dataclasses import dataclass


@dataclass
class Loaders:
    """Container for the per-request DataLoaders.

    Empty until PR 3, when the first query (agents) grows its loader.
    """

    pass
