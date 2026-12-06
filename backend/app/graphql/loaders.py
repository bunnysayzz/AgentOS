"""Per-request DataLoaders for GraphQL (PR 5: runs, steps, events).

The Loaders object is built fresh inside ``get_graphql_context``
for every request. Never module-level, never shared across
requests: a shared loader cache would leak rows between users.

``agent_by_id`` is the first loader (used by ``Orchestrator.members``,
``Team.members`` and ``Run.agent``). PR 5 adds ``run_by_id`` (used by
``TelemetryEvent.run``, ``Run.parentRun`` and ``Run.childRuns``),
``runs_by_agent_id`` (used by ``Agent.runs``), ``steps_by_run_id``
(used by ``Run.steps``) and ``events_by_run_id`` (used by
``Run.telemetryEvents``). Each batch function calls the existing
service list or get function, filters by the requesting user's
workspace access, and returns results in the requested key order
with ``None`` (or an empty list) for missing rows. Loads that must
happen together use ``asyncio.gather``; a loop of sequential
``await loader.load(id)`` defeats batching.
"""

import asyncio
from dataclasses import dataclass, field

from strawberry.dataloader import DataLoader

from app.core.db import AnyDB
from app.services import (
    agent_service,
    execution_graph_service,
    run_store,
    telemetry_service,
    workflow_service,
    workspace_service,
)


async def _can_read_workspace(db: AnyDB, user: dict, workspace_id: str) -> bool:
    """Read access for one workspace, without raising.

    Same rules as the ``read`` path of ``require_workspace``: the
    public demo workspace is readable by guests only, members and
    superusers read their own workspaces, everyone else reads
    nothing. A loader returns ``None`` for unreadable rows instead
    of raising, so this is the non-raising form of the check.
    """
    workspace = await workspace_service.get_workspace_by_id(db, workspace_id)
    if workspace is None:
        return False
    if workspace.get("is_demo"):
        return bool(user.get("is_guest"))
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
    run_by_id: DataLoader[str, dict | None] = field(init=False)
    runs_by_agent_id: DataLoader[str, list[dict]] = field(init=False)
    steps_by_run_id: DataLoader[str, list[dict]] = field(init=False)
    events_by_run_id: DataLoader[str, list[dict]] = field(init=False)
    nodes_by_execution_id: DataLoader[str, list[dict]] = field(init=False)

    def __post_init__(self) -> None:
        self.agent_by_id = DataLoader(load_fn=self._batch_agent_by_id)
        self.run_by_id = DataLoader(load_fn=self._batch_run_by_id)
        self.runs_by_agent_id = DataLoader(load_fn=self._batch_runs_by_agent_id)
        self.steps_by_run_id = DataLoader(load_fn=self._batch_steps_by_run_id)
        self.events_by_run_id = DataLoader(load_fn=self._batch_events_by_run_id)
        self.nodes_by_execution_id = DataLoader(
            load_fn=self._batch_nodes_by_execution_id
        )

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

    async def _load_one_run(self, run_id: str) -> dict | None:
        if self.db is None or self.user is None:
            return None
        row = await run_store.get_run(self.db, str(run_id))
        if row is None:
            return None
        if not await _can_read_workspace(
            self.db, self.user, str(row.get("workspace_id") or "")
        ):
            return None
        return row

    async def _batch_run_by_id(self, keys: list[str]) -> list[dict | None]:
        """Batch load runs, in key order, None for missing rows."""
        return await asyncio.gather(*[self._load_one_run(key) for key in keys])

    async def _load_runs_for_agent(self, agent_id: str) -> list[dict]:
        if self.db is None or self.user is None:
            return []
        rows, total = await run_store.list_runs(
            self.db, agent_id=str(agent_id), page=1, page_size=1
        )
        if total == 0:
            return []
        if len(rows) < total:
            rows, _ = await run_store.list_runs(
                self.db, agent_id=str(agent_id), page=1, page_size=total
            )
        allowed = await asyncio.gather(
            *[
                _can_read_workspace(
                    self.db, self.user, str(row.get("workspace_id") or "")
                )
                for row in rows
            ]
        )
        return [row for row, ok in zip(rows, allowed) if ok]

    async def _batch_runs_by_agent_id(
        self, keys: list[str]
    ) -> list[list[dict]]:
        """Batch load run lists per agent, in key order."""
        return await asyncio.gather(
            *[self._load_runs_for_agent(key) for key in keys]
        )

    async def _load_steps_for_run(self, run_id: str) -> list[dict]:
        if self.db is None or self.user is None:
            return []
        rows = await run_store.list_steps(self.db, str(run_id))
        allowed = await asyncio.gather(
            *[
                _can_read_workspace(
                    self.db, self.user, str(row.get("workspace_id") or "")
                )
                for row in rows
            ]
        )
        return [row for row, ok in zip(rows, allowed) if ok]

    async def _batch_steps_by_run_id(
        self, keys: list[str]
    ) -> list[list[dict]]:
        """Batch load step lists per run, in key order, steps in order."""
        return await asyncio.gather(
            *[self._load_steps_for_run(key) for key in keys]
        )

    async def _load_events_for_run(self, run_id: str) -> list[dict]:
        if self.db is None or self.user is None:
            return []
        rows, _ = await telemetry_service.list_events(
            self.db, workspace_id=None, execution_id=str(run_id), limit=500
        )
        allowed = await asyncio.gather(
            *[
                _can_read_workspace(
                    self.db, self.user, str(row.get("workspace_id") or "")
                )
                for row in rows
            ]
        )
        return [row for row, ok in zip(rows, allowed) if ok]

    async def _batch_events_by_run_id(
        self, keys: list[str]
    ) -> list[list[dict]]:
        """Batch load event lists per run, in key order."""
        return await asyncio.gather(
            *[self._load_events_for_run(key) for key in keys]
        )

    async def _load_nodes_for_execution(self, execution_id: str) -> list[dict]:
        """Graph nodes of one workflow execution, in creation order.

        The workspace check runs through the execution's workflow:
        a caller who cannot read that workspace sees no nodes, not
        an error, matching the other loaders. A missing execution or
        workflow reads as an empty list for the same reason.
        """
        if self.db is None or self.user is None:
            return []
        execution = await workflow_service.get_execution(self.db, str(execution_id))
        if execution is None:
            return []
        workflow = await workflow_service.get_workflow_by_id(
            self.db, str(execution.get("workflow_id") or "")
        )
        if workflow is None:
            return []
        if not await _can_read_workspace(
            self.db, self.user, str(workflow.get("workspace_id") or "")
        ):
            return []
        return await execution_graph_service.list_execution_nodes(
            self.db, str(execution_id)
        )

    async def _batch_nodes_by_execution_id(
        self, keys: list[str]
    ) -> list[list[dict]]:
        """Batch load graph-node lists per execution, in key order."""
        return await asyncio.gather(
            *[self._load_nodes_for_execution(key) for key in keys]
        )
