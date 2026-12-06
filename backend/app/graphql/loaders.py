"""Per-request DataLoaders for GraphQL (PR 3: first loader).

The Loaders object is built fresh inside ``get_graphql_context``
for every request. Never module-level, never shared across
requests: a shared loader cache would leak rows between users.

``agent_by_id`` is the first loader (used by ``Orchestrator.members``,
``Team.members`` and ``Run.agent`` from PR 5 on). Its batch function
calls the existing ``agent_service.get_agent_by_id``, filters by the
requesting user's workspace access, and returns results in the
requested key order with ``None`` for missing or unreadable rows.
Loads that must happen together use ``asyncio.gather``; a loop of
sequential ``await loader.load(id)`` defeats batching.
"""

import asyncio
from dataclasses import dataclass, field

from strawberry.dataloader import DataLoader

from app.core.db import AnyDB
from app.services import agent_service, workspace_service


async def _can_read_workspace(db: AnyDB, user: dict, workspace_id: str) -> bool:
    """Read access for one workspace, without raising.

    Same rules as the ``read`` path of ``require_workspace``: the
    public demo workspace is readable by anyone, members and
    superusers read their own workspaces, everyone else reads
    nothing. A loader returns ``None`` for unreadable rows instead
    of raising, so this is the non-raising form of the check.
    """
    workspace = await workspace_service.get_workspace_by_id(db, workspace_id)
    if workspace is None:
        return False
    if workspace.get("is_demo"):
        return True
    if user.get("is_superuser"):
        return True
    membership = await workspace_service.get_workspace_membership(
        db, str(user.get("id") or ""), workspace_id
    )
    return membership is not None


@dataclass
class Loaders:
    """Container for the per-request DataLoaders.

    ``db`` and ``user`` come from the request context; a loader
    built without them answers ``None`` for every key.
    """

    db: AnyDB | None = None
    user: dict | None = None
    agent_by_id: DataLoader[str, dict | None] = field(init=False)

    def __post_init__(self) -> None:
        self.agent_by_id = DataLoader(load_fn=self._batch_agent_by_id)

    async def _load_one_agent(self, agent_id: str) -> dict | None:
        if self.db is None or self.user is None:
            return None
        row = await agent_service.get_agent_by_id(self.db, str(agent_id))
        if row is None:
            return None
        if not await _can_read_workspace(
            self.db, self.user, str(row.get("workspace_id") or "")
        ):
            return None
        return row

    async def _batch_agent_by_id(self, keys: list[str]) -> list[dict | None]:
        """Batch load agents, in key order, None for missing rows."""
        return await asyncio.gather(
            *[self._load_one_agent(key) for key in keys]
        )
