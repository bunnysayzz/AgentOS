"""Run and trace GraphQL types (PR 5).

``Run`` mirrors the ``run_store.create_run`` row field for field,
and ``RunStep`` mirrors the step rows ``list_steps`` returns, as
shaped by ``run_store.public_run``. The trace endpoint
(``api/execution_graphs.py:45`` ``/trace``) becomes the ``Run.trace``
field and the ``executionTrace`` query, both returning the same
``ExecutionTrace`` type, not a separate trace type.

Status uses ``WorkflowExecutionStatus``, not the agent
``ExecutionStatus``: the run store records seven statuses
(``run_store.RUN_STATUSES``), including ``awaiting_approval``, and
only the workflow enum carries all seven. The agent enum would fail
to serialise an approval-parked run.
"""

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Annotated

if TYPE_CHECKING:
    from app.graphql.types.agent import Agent

import strawberry
from strawberry.scalars import JSON
from strawberry.types import Info

from app.core.enums import WorkflowExecutionStatus as WorkflowExecutionStatusModel
from app.graphql.context import GraphQLContext
from app.graphql.pagination import CountedConnection, build_connection
from app.graphql.types.common import parse_datetime
from app.graphql.types.telemetry import TelemetryEvent, TelemetryEventConnection

RunStatus = strawberry.enum(WorkflowExecutionStatusModel)


@strawberry.type
class RunStep:
    """One step of a run trace, in order."""

    seq: int
    kind: str
    name: str | None
    status: str
    user_id: str | None
    model: str | None
    provider: str | None
    input: str | None
    output: str | None
    tool_name: str | None
    tool_version: str | None
    tool_args: JSON | None
    duration_ms: int | None
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    error_message: str | None
    attempts: int
    run_id: strawberry.ID | None
    created_at: datetime | None

    @staticmethod
    def from_row(row: dict, redact_content: bool = False) -> "RunStep":
        """Build a RunStep from a step row, as REST does.

        Guests get status, model and usage only: step input, output,
        tool args and errors are other visitors' content in the demo.
        """
        return RunStep(
            seq=int(row.get("seq") or 0),
            kind=str(row.get("kind") or "model"),
            name=row.get("name"),
            status=str(row.get("status") or "completed"),
            user_id=None if redact_content else row.get("user_id"),
            model=row.get("model"),
            provider=row.get("provider"),
            input=None if redact_content else row.get("input"),
            output=None if redact_content else row.get("output"),
            tool_name=row.get("tool_name"),
            tool_version=row.get("tool_version"),
            tool_args=None if redact_content else row.get("tool_args"),
            duration_ms=row.get("duration_ms"),
            prompt_tokens=int(row.get("prompt_tokens") or 0),
            completion_tokens=int(row.get("completion_tokens") or 0),
            cost_usd=float(row.get("cost_usd") or 0.0),
            error_message=None if redact_content else row.get("error_message"),
            attempts=int(row.get("attempts") or 1),
            run_id=strawberry.ID(str(row.get("run_id")))
            if row.get("run_id")
            else None,
            created_at=parse_datetime(row.get("created_at")),
        )


RunStepConnection = CountedConnection[RunStep]


@strawberry.type
class ExecutionTraceTotals:
    """The totals block of a trace, one sum per source.

    The ledger is the single source of truth for cost; the graph and
    run totals are reported for comparison, not summed in. This
    mirrors ``execution_graph_service.get_execution_trace`` exactly.
    """

    ledger_tokens: int
    ledger_cost_usd: float
    graph_tokens: int
    graph_cost_usd: float
    run_tokens: int
    run_cost_usd: float
    telemetry_event_cost_usd: float
    tokens: int
    cost_usd: float
    totals_agree: bool

    @staticmethod
    def from_dict(row: dict) -> "ExecutionTraceTotals":
        return ExecutionTraceTotals(
            ledger_tokens=int(row.get("ledger_tokens") or 0),
            ledger_cost_usd=float(row.get("ledger_cost_usd") or 0.0),
            graph_tokens=int(row.get("graph_tokens") or 0),
            graph_cost_usd=float(row.get("graph_cost_usd") or 0.0),
            run_tokens=int(row.get("run_tokens") or 0),
            run_cost_usd=float(row.get("run_cost_usd") or 0.0),
            telemetry_event_cost_usd=float(
                row.get("telemetry_event_cost_usd") or 0.0
            ),
            tokens=int(row.get("tokens") or 0),
            cost_usd=float(row.get("cost_usd") or 0.0),
            totals_agree=bool(row.get("totals_agree", False)),
        )


@strawberry.type
class ExecutionTrace:
    """One trace for a run or a workflow execution.

    Mirrors the dict ``execution_graph_service.get_execution_trace``
    returns: the execution row, the graph nodes, the linked runs and
    their steps, the LLM-call ledger, and the telemetry events, with
    the totals from each source side by side. ``execution`` and
    ``graph`` stay JSON scalars: their shapes vary by execution kind
    and the workflow execution type lands in PR 6.
    """

    execution_id: strawberry.ID
    kind: str
    workspace_id: strawberry.ID | None
    execution: JSON | None
    graph: JSON | None
    runs: list["Run"]
    steps: list[RunStep]
    llm_calls: JSON | None
    telemetry_events: list[TelemetryEvent]
    totals: ExecutionTraceTotals | None

    @staticmethod
    def from_dict(row: dict, redact_content: bool = False) -> "ExecutionTrace":
        if redact_content:
            from app.services import run_store

            row = run_store.redact_run_content(row)
        return ExecutionTrace(
            execution_id=strawberry.ID(str(row.get("execution_id") or "")),
            kind=str(row.get("kind") or ""),
            workspace_id=strawberry.ID(str(row.get("workspace_id")))
            if row.get("workspace_id")
            else None,
            execution=row.get("execution"),
            graph=row.get("graph"),
            runs=[
                Run.from_public(r, redact_content=redact_content)
                for r in (row.get("runs") or [])
            ],
            steps=[
                RunStep.from_row(s, redact_content=redact_content)
                for s in (row.get("steps") or [])
            ],
            llm_calls=row.get("llm_calls"),
            telemetry_events=[
                TelemetryEvent.from_row(e, redact_content=redact_content)
                for e in (row.get("telemetry_events") or [])
            ],
            totals=ExecutionTraceTotals.from_dict(row.get("totals") or {})
            if row.get("totals") is not None
            else None,
        )


@strawberry.type
class Run:
    """One agent, orchestrator, or team run."""

    id: strawberry.ID
    agent_id: strawberry.ID
    agent_name: str | None
    workspace_id: strawberry.ID
    session_id: str | None
    status: RunStatus
    mode: str
    trigger_source: str
    input: str | None
    output: str | None
    error_message: str | None
    prompt_id: str | None
    prompt_version: int | None
    system_prompt_version: int | None
    # Batch 15 (#502): label that served the run, human annotation
    # verdict, and online judge score. Null until recorded.
    prompt_label: str | None
    annotation_verdict: str | None
    annotation_note: str | None
    online_eval_score: float | None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float
    step_count: int
    parent_run_id: strawberry.ID | None
    child_run_ids: list[strawberry.ID]
    started_at: datetime | None
    completed_at: datetime | None
    duration_ms: int | None

    @staticmethod
    def _status(value) -> WorkflowExecutionStatusModel:
        try:
            return WorkflowExecutionStatusModel(str(value or "pending"))
        except ValueError:
            return WorkflowExecutionStatusModel.PENDING

    @staticmethod
    def from_row(row: dict, redact_content: bool = False) -> "Run":
        """Build a Run from a run store row, as REST does.

        Guests keep status, agent name, tokens and cost; input,
        output, error and session id are visitor content in the demo.
        """
        return Run(
            id=strawberry.ID(str(row.get("id") or "")),
            agent_id=strawberry.ID(str(row.get("agent_id") or "")),
            agent_name=row.get("agent_name"),
            workspace_id=strawberry.ID(str(row.get("workspace_id") or "")),
            session_id=None if redact_content else row.get("session_id"),
            status=Run._status(row.get("status")),
            mode=str(row.get("mode") or "sync"),
            trigger_source=str(row.get("trigger_source") or "manual"),
            input=None if redact_content else row.get("input"),
            output=None if redact_content else row.get("output"),
            error_message=None if redact_content else row.get("error_message"),
            prompt_id=row.get("prompt_id"),
            prompt_version=row.get("prompt_version"),
            system_prompt_version=row.get("system_prompt_version"),
            prompt_label=row.get("prompt_label"),
            annotation_verdict=(
                None if redact_content
                else (row.get("annotation") or {}).get("verdict")
            ),
            annotation_note=(
                None if redact_content
                else (row.get("annotation") or {}).get("note")
            ),
            online_eval_score=(row.get("online_eval") or {}).get("score"),
            prompt_tokens=int(row.get("prompt_tokens") or 0),
            completion_tokens=int(row.get("completion_tokens") or 0),
            total_tokens=int(row.get("total_tokens") or 0),
            cost_usd=float(row.get("cost_usd") or 0.0),
            step_count=int(row.get("step_count") or 0),
            parent_run_id=strawberry.ID(str(row.get("parent_run_id")))
            if row.get("parent_run_id")
            else None,
            child_run_ids=[
                strawberry.ID(str(child_id))
                for child_id in (row.get("child_run_ids") or [])
            ],
            started_at=parse_datetime(row.get("started_at")),
            completed_at=parse_datetime(row.get("completed_at")),
            duration_ms=row.get("duration_ms"),
        )

    @staticmethod
    def from_public(pub: dict, redact_content: bool = False) -> "Run":
        """Build a Run from a ``public_run`` dict.

        The trace service returns public shapes, not raw rows: the
        id lives under ``run_id`` and the token counts under
        ``usage``. The nested ``steps`` and ``child_runs`` lists in
        the public shape are not used here: ``Run.steps`` and
        ``Run.childRuns`` resolve through the loaders instead, so one
        run shape serves both surfaces.
        """
        usage = pub.get("usage") or {}
        row = dict(pub)
        row["id"] = pub.get("run_id") or pub.get("id")
        row["prompt_tokens"] = usage.get("prompt_tokens")
        row["completion_tokens"] = usage.get("completion_tokens")
        row["total_tokens"] = usage.get("total_tokens")
        row["cost_usd"] = usage.get("cost_usd")
        return Run.from_row(row, redact_content=redact_content)

    @strawberry.field
    async def agent(
        self, info: Info[GraphQLContext, None]
    ) -> Annotated["Agent", strawberry.lazy("app.graphql.types.agent")] | None:
        """The agent this run belongs to, via the loader."""
        ctx = info.context
        row = await ctx.loaders.agent_by_id.load(str(self.agent_id))
        if row is None:
            return None
        from app.graphql.types.agent import Agent

        return Agent.from_row(row)

    @strawberry.field
    async def steps(
        self,
        info: Info[GraphQLContext, None],
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> RunStepConnection:
        """Trace steps for this run, in order, via the loader."""
        ctx = info.context
        rows = await ctx.loaders.steps_by_run_id.load(str(self.id))
        return build_connection(
            RunStepConnection,
            [RunStep.from_row(row, redact_content=ctx.is_guest) for row in rows],
            len(rows),
            info,
            before=before,
            after=after,
            first=first,
            last=last,
        )

    @strawberry.field
    async def child_runs(
        self,
        info: Info[GraphQLContext, None],
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> "RunConnection":
        """Child runs (supervisor sub-runs), via the loader.

        One batched ``load_many`` over the child ids: no sequential
        loader loop.
        """
        ctx = info.context
        rows = await ctx.loaders.run_by_id.load_many(
            [str(child_id) for child_id in self.child_run_ids]
        )
        runs = [Run.from_row(row, redact_content=ctx.is_guest) for row in rows if row is not None]
        return build_connection(
            RunConnection,
            runs,
            len(runs),
            info,
            before=before,
            after=after,
            first=first,
            last=last,
        )

    @strawberry.field
    async def parent_run(
        self, info: Info[GraphQLContext, None]
    ) -> "Run | None":
        """The parent run, if this run is a supervisor sub-run."""
        if self.parent_run_id is None:
            return None
        ctx = info.context
        row = await ctx.loaders.run_by_id.load(str(self.parent_run_id))
        if row is None:
            return None
        return Run.from_row(row, redact_content=ctx.is_guest)

    @strawberry.field
    async def telemetry_events(
        self,
        info: Info[GraphQLContext, None],
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> TelemetryEventConnection:
        """Telemetry events recorded against this run, via the loader."""
        ctx = info.context
        rows = await ctx.loaders.events_by_run_id.load(str(self.id))
        return build_connection(
            TelemetryEventConnection,
            [TelemetryEvent.from_row(row, redact_content=ctx.is_guest) for row in rows],
            len(rows),
            info,
            before=before,
            after=after,
            first=first,
            last=last,
        )

    @strawberry.field
    async def trace(
        self, info: Info[GraphQLContext, None]
    ) -> ExecutionTrace | None:
        """The full trace for this run, from the trace service.

        The parent resolver already checked this run's workspace, so
        no second check here. A run with no trace row answers null.
        """
        from app.services import execution_graph_service

        ctx = info.context
        trace = await execution_graph_service.get_execution_trace(
            ctx.db, str(self.id)
        )
        if trace is None:
            return None
        return ExecutionTrace.from_dict(trace, redact_content=ctx.is_guest)


RunConnection = CountedConnection[Run]
