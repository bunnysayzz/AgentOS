"""T22 (B16/B17): collection registry, typed rows, per-request get_db,
dead ORM deleted.

Every test here must FAIL on pre-fix source (proven by stashing the
fix and re-running): the registry, the moved enums, the per-request
handle, and the deleted ``app.models`` package do not exist there.
"""

import ast
import inspect
import pathlib
import sqlite3
import typing

import pytest

APP_DIR = pathlib.Path(__file__).resolve().parent.parent / "app"

# Collection names the app owns (mirrors app.core.collections).
EXPECTED = {
    "users": "USERS",
    "workspaces": "WORKSPACES",
    "workspace_members": "WORKSPACE_MEMBERS",
    "api_keys": "API_KEYS",
    "sessions": "SESSIONS",
    "agents": "AGENTS",
    "tools": "TOOLS",
    "prompts": "PROMPTS",
    "secrets": "SECRETS",
    "artifacts": "ARTIFACTS",
    "memory_entries": "MEMORY",
    "agent_runs": "RUNS",
    "agent_run_steps": "RUN_STEPS",
    "llm_calls": "LLM_CALLS",
    "telemetry_events": "EVENTS",
    "audit_logs": "AUDIT",
    "workflows": "WORKFLOWS",
    "workflow_executions": "WORKFLOW_EXECUTIONS",
    "model_registry": "MODEL_REGISTRY",
    "deployment_settings": "DEPLOYMENT_SETTINGS",
}

DB_METHODS = {
    "get", "set", "add", "delete", "exists", "count", "query",
    "query_since", "query_top", "get_first", "sum_field", "sum_since",
    "count_since", "avg_field", "group_sum", "set_if_absent",
    "set_document",
}

OLD_ORM_NAMES = {
    "User", "Workspace", "WorkspaceMember", "Agent", "AgentExecution",
    "Tool", "ToolExecution", "Workflow", "WorkflowExecution", "Prompt",
    "PromptVersion", "Secret", "ApiKey", "AgentTeam", "Orchestrator",
    "Artifact", "MemoryEntry", "TelemetryEvent", "AuditLog",
    "ExecutionGraphNode", "ProviderConfig", "ModelRegistry", "LLMCall",
}


def _all_py_files():
    backend = APP_DIR.parent
    for root in ("app", "tests"):
        for p in sorted((backend / root).rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            yield p


# ─── B16: one collection-name registry ───────────────────────────


def test_registry_spells_every_collection_once():
    import app.core.collections as coll
    from app.core.collections import ALL_COLLECTIONS

    for name, const in EXPECTED.items():
        assert getattr(coll, const) == name, f"{const} should be {name!r}"
        assert name in ALL_COLLECTIONS
    # No duplicate spellings: the old aliases are gone from the registry.
    assert not hasattr(coll, "MODEL_REGISTRY_COLLECTION")
    assert not hasattr(coll, "RUN_STEPS_COLLECTION")


def test_no_string_literal_collection_name_in_db_calls():
    """A typo in a collection string used to silently hit a different
    collection. Now every db call takes the registry constant: no
    literal collection name may appear as a db-call first argument
    (or in an all-string tuple, like the demo reset list) anywhere
    in app/."""
    from app.core.collections import ALL_COLLECTIONS

    offenders = []
    for path in _all_py_files():
        if "app" not in path.parts:
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                recv = node.func.value
                recv_name = recv.id if isinstance(recv, ast.Name) else getattr(recv, "attr", "")
                if (
                    node.func.attr in DB_METHODS
                    and recv_name in ("db", "store")
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value in ALL_COLLECTIONS
                ):
                    offenders.append(f"{path}:{node.lineno} {node.args[0].value!r}")
            elif isinstance(node, ast.Tuple):
                for elt in node.elts:
                    if isinstance(elt, ast.Constant) and elt.value in ALL_COLLECTIONS:
                        offenders.append(f"{path}:{elt.lineno} tuple {elt.value!r}")
    assert offenders == [], "\n".join(offenders)


def test_no_collection_string_defined_outside_registry():
    """The string for a collection is spelled in exactly one place:
    app/core/collections.py. No other module may define
    ``NAME = "<collection>"``."""
    from app.core.collections import ALL_COLLECTIONS

    offenders = []
    for path in _all_py_files():
        if path.name == "collections.py":
            continue
        tree = ast.parse(path.read_text())
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Constant)
                and node.value.value in ALL_COLLECTIONS
            ):
                offenders.append(f"{path}:{node.lineno} {node.targets[0].id}")
    assert offenders == [], "\n".join(offenders)


def test_registry_reexports_match():
    """Modules that used to define their own constant now re-export the
    registry one, so `module.NAME` keeps working and equals the registry."""
    from app.core import collections as coll
    from app.core import deployment
    from app.services import run_store, telemetry_service, workspace_service

    assert run_store.RUNS is coll.RUNS
    assert run_store.RUN_STEPS is coll.RUN_STEPS
    assert telemetry_service.EVENTS is coll.EVENTS
    assert workspace_service.WORKSPACES is coll.WORKSPACES
    assert deployment.DEPLOYMENT_SETTINGS is coll.DEPLOYMENT_SETTINGS


# ─── B16: dead ORM deleted, enums moved intact ───────────────────


def test_orm_package_is_gone():
    with pytest.raises(ModuleNotFoundError):
        import app.models  # noqa: F401


def test_no_router_or_service_imports_a_model():
    offenders = []
    for path in _all_py_files():
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and (
                node.module == "app.models" or node.module.startswith("app.models.")
            ):
                offenders.append(f"{path}:{node.lineno}")
    assert offenders == [], "\n".join(offenders)


def test_enums_moved_intact():
    from app.core.enums import (
        AgentStatus,
        AuditAction,
        EventSeverity,
        ExecutionStatus,
        LLMProvider,
        MembershipRole,
        NodeStatus,
        NodeType,
        PromptType,
        SecretProvider,
        ToolAuthType,
        ToolType,
        WorkflowExecutionStatus,
        WorkflowStatus,
    )

    assert MembershipRole.ADMIN == "admin"
    assert MembershipRole.OWNER == "owner"
    assert AgentStatus.ARCHIVED == "archived"
    assert ExecutionStatus.RUNNING == "running"
    assert LLMProvider.OPENAI == "openai"
    assert LLMProvider.SARVAM == "sarvam"
    assert PromptType.TEMPLATE == "template"
    assert SecretProvider.VAULT == "vault"
    assert ToolType.HTTP == "http"
    assert ToolAuthType.BEARER == "bearer"
    assert EventSeverity.CRITICAL == "critical"
    assert AuditAction.ROLE_CHANGE == "role_change"
    assert WorkflowStatus.DISABLED == "disabled"
    assert WorkflowExecutionStatus.AWAITING_APPROVAL == "awaiting_approval"
    assert NodeType.APPROVAL_GATE == "approval_gate"
    assert NodeStatus.AWAITING_INPUT == "awaiting_input"


def test_no_orm_class_names_in_annotations():
    """Routers/services annotate rows as dict / TypedDict now; the dead
    ORM class names must not appear in any annotation there. (GraphQL
    is excluded on purpose: its Strawberry types legitimately share
    these names, e.g. ``-> Agent`` means the GraphQL type.)"""
    offenders = []
    roots = [APP_DIR / "api", APP_DIR / "services", APP_DIR / "core", APP_DIR / "scripts"]
    files = [APP_DIR / "main.py"]
    for root in roots:
        files += sorted(root.rglob("*.py"))
    for path in files:
        if "__pycache__" in path.parts or path.name in ("enums.py", "collections.py", "rows.py"):
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                anns = [a.annotation for a in list(node.args.posonlyargs) + list(node.args.args) + list(node.args.kwonlyargs) if a.annotation]
                if node.returns is not None:
                    anns.append(node.returns)
                for ann in anns:
                    for sub in ast.walk(ann):
                        if isinstance(sub, ast.Name) and sub.id in OLD_ORM_NAMES:
                            offenders.append(f"{path}:{node.lineno} {sub.id}")
    assert offenders == [], "\n".join(offenders)


# ─── B17: deps annotated as dict / TypedDict ─────────────────────


def test_user_deps_annotated_usertyped():
    from app.api import deps
    from app.core.rows import UserRow

    hints = typing.get_type_hints(deps.get_current_user)
    assert hints["return"] is UserRow
    hints = typing.get_type_hints(deps.get_current_active_user)
    assert hints["return"] is UserRow
    hints = typing.get_type_hints(deps.require_superuser)
    assert hints["return"] is UserRow
    hints = typing.get_type_hints(deps.get_optional_user)
    assert hints["return"] == (UserRow | None)


def test_router_user_param_annotated_usertyped():
    from app.api import workspaces as ws_api

    sig = inspect.signature(ws_api.list_workspaces)
    assert sig.parameters["current_user"].annotation.__name__ == "UserRow"
    sig = inspect.signature(ws_api.create_workspace)
    assert sig.parameters["current_user"].annotation.__name__ == "UserRow"


def test_workspace_dep_annotated_workspacetyped():
    from app.api import artifacts as artifacts_api

    sig = inspect.signature(artifacts_api.list_artifacts)
    assert sig.parameters["workspace"].annotation.__name__ == "WorkspaceRow"


# ─── B16: get_db per request ─────────────────────────────────────


def test_database_module_has_no_singleton():
    from app.core import database

    assert not hasattr(database, "_db"), "module singleton _db must be gone"
    assert not hasattr(database, "Base"), "ORM Base must be gone with the models"


def test_get_db_yields_a_fresh_handle_per_request():
    from app.core.database import get_db

    # The generator must be kept alive while the handle is used: dropping
    # it closes the handle (see the close test below). FastAPI holds the
    # dependency generator for the whole request; a bare next() caller
    # must do the same.
    gen_a, gen_b = get_db(), get_db()
    try:
        first = next(gen_a)
        second = next(gen_b)
        assert first is not second
        for handle in (first, second):
            assert hasattr(handle, "get") and hasattr(handle, "query") and hasattr(handle, "set")
    finally:
        gen_a.close()
        gen_b.close()


def test_get_db_closes_the_handle_when_the_request_ends(tmp_path, monkeypatch):
    """A SQLite handle opened by get_db is closed when the generator
    exits, so connections do not leak across requests."""
    from app.core.database import get_db
    from app.core.db import SQLiteDB

    db_path = tmp_path / "t22.sqlite"

    def _fake_make_db():
        return SQLiteDB(path=db_path)

    monkeypatch.setattr("app.core.database.make_db", _fake_make_db)
    gen = get_db()
    db = next(gen)
    db.set("workspaces", "ws-1", {"name": "T22"})
    assert db.get("workspaces", "ws-1")["name"] == "T22"
    gen.close()
    # Closed: the handle refuses further use, and a fresh handle on the
    # same file still reads the row. The second generator must be kept
    # alive while its handle is used: a bare next(get_db()) drops the
    # generator, which closes the handle at once (a generator holds its
    # finally until it is closed or collected).
    with pytest.raises(sqlite3.ProgrammingError):
        db.get("workspaces", "ws-1")
    gen2 = get_db()
    db2 = next(gen2)
    try:
        assert db2.get("workspaces", "ws-1")["name"] == "T22"
    finally:
        gen2.close()


def test_sqlite_handle_roundtrip_after_close(tmp_path):
    from app.core.db import SQLiteDB

    db = SQLiteDB(path=tmp_path / "roundtrip.sqlite")
    db.set("agents", "a-1", {"name": "demo"})
    db.close()
    db2 = SQLiteDB(path=tmp_path / "roundtrip.sqlite")
    try:
        assert db2.get("agents", "a-1")["name"] == "demo"
    finally:
        db2.close()


def test_sqlalchemy_engine_shared_per_url_but_not_for_memory(tmp_path):
    from app.core.db import SQLAlchemyDB

    url = f"sqlite:///{tmp_path}/shared.sqlite"
    a = SQLAlchemyDB(url=url)
    b = SQLAlchemyDB(url=url)
    try:
        assert a._engine is b._engine, "same URL must share one engine pool"
        a.set("agents", "a-1", {"name": "shared"})
        assert b.get("agents", "a-1")["name"] == "shared"
    finally:
        a.close()
        b.close()
    m1 = SQLAlchemyDB(url="sqlite:///:memory:")
    m2 = SQLAlchemyDB(url="sqlite:///:memory:")
    try:
        assert m1._engine is not m2._engine, "in-memory DBs must never share an engine"
    finally:
        m1.close()
        m2.close()


def test_borrowed_handle_survives_request_end(tmp_path, monkeypatch):
    """A handle borrowed by a background task stays usable after the
    request ends, and closes when the borrow is released (T22 follow-up:
    without the borrow, schedule() hands the task a handle get_db has
    already closed, so every scheduled run stalls in RUNNING)."""
    import asyncio

    from app.core.database import borrow_db, get_db, release_db
    from app.core.db import SQLiteDB

    db_path = tmp_path / "borrow.sqlite"

    def _fake_make_db():
        return SQLiteDB(path=db_path)

    monkeypatch.setattr("app.core.database.make_db", _fake_make_db)

    async def _main():
        gen = get_db()
        db = next(gen)
        borrow_db(db)
        gen.close()  # request ends while the task is still pending
        # Still usable: the request-end close must have skipped it.
        db.set("workspaces", "ws-1", {"name": "borrowed"})
        assert db.get("workspaces", "ws-1")["name"] == "borrowed"
        release_db(db)
        with pytest.raises(sqlite3.ProgrammingError):
            db.get("workspaces", "ws-1")

    asyncio.run(_main())


def test_schedule_borrows_handle_past_request_end(tmp_path, monkeypatch):
    """End to end through schedule(): the task writes through the
    request's handle after the request ends, then the handle closes."""
    import asyncio

    from app.core.database import get_db
    from app.core.db import SQLiteDB
    from app.services.execution_engine import schedule

    db_path = tmp_path / "sched.sqlite"

    def _fake_make_db():
        return SQLiteDB(path=db_path)

    monkeypatch.setattr("app.core.database.make_db", _fake_make_db)

    async def _main():
        gen = get_db()
        db = next(gen)

        async def _write():
            db.set("workflows", "wf-1", {"status": "done"})

        task = schedule(db, _write)
        gen.close()  # request ends before the task runs
        await task
        # The task wrote through the borrowed handle, which is closed now.
        with pytest.raises(sqlite3.ProgrammingError):
            db.get("workflows", "wf-1")
        db2 = SQLiteDB(path=db_path)
        try:
            assert db2.get("workflows", "wf-1")["status"] == "done"
        finally:
            db2.close()

    asyncio.run(_main())


def test_schedule_releases_handle_when_task_fails(tmp_path, monkeypatch):
    """A failing background task still releases (and closes) the handle."""
    import asyncio

    from app.core.database import get_db
    from app.core.db import SQLiteDB
    from app.services.execution_engine import schedule

    db_path = tmp_path / "sched-fail.sqlite"

    def _fake_make_db():
        return SQLiteDB(path=db_path)

    monkeypatch.setattr("app.core.database.make_db", _fake_make_db)

    async def _main():
        gen = get_db()
        db = next(gen)

        async def _boom():
            raise ValueError("boom")

        task = schedule(db, _boom)
        gen.close()
        await task  # _runner swallows the error; the task itself passes
        with pytest.raises(sqlite3.ProgrammingError):
            db.get("workflows", "wf-1")

    asyncio.run(_main())
