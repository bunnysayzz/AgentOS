"""Tests for T21 (G20): OTel export of run traces, off by default.

Covers: with OTEL off (the default) a finished run produces no spans
and no exporter is initialized; with the toggle on and an endpoint in
env, a completed run exports one root span plus one span per step to
the injected in-memory exporter (no real collector); the endpoint and
headers come from env only, never from stored settings; a failed run
still exports its spans with an error status; a cancelled run exports;
a paused or approval-parked run exports too, so it shows up in the
trace backend at once; a broken exporter never breaks the run;
the toggle lives in the settings inventory and defaults off.
"""

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from opentelemetry.trace import StatusCode

from app.core import deployment
from app.core.config import settings
from app.core.db import FirestoreDB
from app.services import otel_export, run_store

DUMMY_ENDPOINT = "http://127.0.0.1:4318/v1/traces"


@pytest.fixture(autouse=True)
def _reset_otel():
    otel_export.reset_otel()
    deployment.reset_config_file_cache()
    yield
    otel_export.reset_otel()
    deployment.reset_config_file_cache()


@pytest.fixture(autouse=True)
def _clean_otel_env(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_HEADERS", raising=False)


def _agent():
    return {
        "id": "agent-t21",
        "version": 1,
        "name": "T21 Agent",
        "workspace_id": "ws-t21",
    }


async def _run_with_steps(db_session, status="completed", error=None):
    """A run with one model step and one tool step, finished as given."""
    run = await run_store.create_run(db_session, _agent(), "do the thing")
    await run_store.add_step(
        db_session,
        run,
        {
            "kind": "model",
            "name": "llm call",
            "model": "llama-3.3-70b-versatile",
            "provider": "groq",
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "cost_usd": 0.0001,
            "duration_ms": 250,
        },
    )
    await run_store.add_step(
        db_session,
        run,
        {
            "kind": "tool",
            "name": "get_weather",
            "tool_name": "get_weather",
            "tool_args": {"city": "Paris"},
            "duration_ms": 120,
        },
    )
    run_store.finish_run(
        db_session,
        run,
        status,
        output="done" if status == "completed" else None,
        error_message=error,
    )
    return run


def _enable(db_session, monkeypatch):
    """Turn the toggle on (stored setting) and point env at a dummy
    collector; return an in-memory exporter wired in place of OTLP."""
    deployment.save_stored_settings(db_session, {"otel_enabled": True})
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", DUMMY_ENDPOINT)
    mem = InMemorySpanExporter()
    assert otel_export.configure_otel(db_session, exporter=mem) is True
    return mem


class TestOffByDefault:
    async def test_off_by_default_no_spans_no_provider(
        self, db_session: FirestoreDB
    ):
        assert otel_export.is_enabled(db_session) is False
        run = await _run_with_steps(db_session)
        assert run["status"] == "completed"
        assert otel_export.is_configured() is False
        assert otel_export.endpoint() == ""

    async def test_off_with_exporter_injected_still_exports_nothing(
        self, db_session: FirestoreDB
    ):
        mem = InMemorySpanExporter()
        assert otel_export.configure_otel(db_session, exporter=mem) is False
        await _run_with_steps(db_session)
        assert list(mem.get_finished_spans()) == []
        assert otel_export.is_configured() is False


class TestOnExportsSpans:
    async def test_completed_run_exports_root_and_step_spans(
        self, db_session: FirestoreDB, monkeypatch
    ):
        mem = _enable(db_session, monkeypatch)
        run = await _run_with_steps(db_session)

        spans = mem.get_finished_spans()
        assert len(spans) == 3
        roots = [s for s in spans if s.name == "agent.run"]
        assert len(roots) == 1
        root = roots[0]
        assert root.parent is None
        assert root.status.status_code == StatusCode.OK
        assert root.attributes["agentos.run_id"] == str(run["id"])
        assert root.attributes["agentos.agent_id"] == "agent-t21"
        assert root.attributes["agentos.workspace_id"] == "ws-t21"
        assert root.attributes["agentos.status"] == "completed"
        assert root.attributes["agentos.agent_name"] == "T21 Agent"
        assert root.attributes["agentos.total_tokens"] == 0

        children = [s for s in spans if s is not root]
        assert {s.name for s in children} == {
            "agent.run.step.model",
            "agent.run.step.tool",
        }
        for child in children:
            assert child.context.trace_id == root.context.trace_id
            assert child.parent.span_id == root.context.span_id
        model = next(s for s in children if s.name == "agent.run.step.model")
        assert model.attributes["agentos.step_kind"] == "model"
        assert model.attributes["agentos.model"] == "llama-3.3-70b-versatile"
        assert model.attributes["agentos.prompt_tokens"] == 10
        tool = next(s for s in children if s.name == "agent.run.step.tool")
        assert tool.attributes["agentos.tool_name"] == "get_weather"

    async def test_failed_run_still_exports_with_error_status(
        self, db_session: FirestoreDB, monkeypatch
    ):
        mem = _enable(db_session, monkeypatch)
        run = await _run_with_steps(
            db_session, status="failed", error="provider boom"
        )

        spans = mem.get_finished_spans()
        assert len(spans) == 3
        root = next(s for s in spans if s.name == "agent.run")
        assert root.status.status_code == StatusCode.ERROR
        assert root.attributes["agentos.status"] == "failed"
        assert root.attributes["agentos.error_message"] == "provider boom"
        assert root.attributes["agentos.run_id"] == str(run["id"])

    async def test_cancelled_run_exports(self, db_session: FirestoreDB, monkeypatch):
        mem = _enable(db_session, monkeypatch)
        await _run_with_steps(db_session, status="cancelled")
        spans = mem.get_finished_spans()
        assert len(spans) == 3
        root = next(s for s in spans if s.name == "agent.run")
        assert root.attributes["agentos.status"] == "cancelled"
        assert root.status.status_code == StatusCode.UNSET

    async def test_paused_run_exports(
        self, db_session: FirestoreDB, monkeypatch
    ):
        mem = _enable(db_session, monkeypatch)
        await _run_with_steps(db_session, status="paused")
        spans = mem.get_finished_spans()
        assert len(spans) == 3
        root = next(s for s in spans if s.name == "agent.run")
        assert root.attributes["agentos.status"] == "paused"
        assert root.status.status_code == StatusCode.UNSET

    async def test_awaiting_approval_run_exports(
        self, db_session: FirestoreDB, monkeypatch
    ):
        mem = _enable(db_session, monkeypatch)
        await _run_with_steps(db_session, status="awaiting_approval")
        spans = mem.get_finished_spans()
        assert len(spans) == 3
        root = next(s for s in spans if s.name == "agent.run")
        assert root.attributes["agentos.status"] == "awaiting_approval"
        assert root.status.status_code == StatusCode.UNSET

    async def test_run_content_never_lands_on_spans(
        self, db_session: FirestoreDB, monkeypatch
    ):
        mem = _enable(db_session, monkeypatch)
        run = await run_store.create_run(
            db_session, _agent(), "my secret prompt text"
        )
        await run_store.add_step(
            db_session, run, {"kind": "model", "name": "llm call"}
        )
        run_store.finish_run(db_session, run, "completed", output="my secret answer")

        spans = mem.get_finished_spans()
        assert len(spans) == 2
        for span in spans:
            for value in span.attributes.values():
                assert "my secret prompt text" not in str(value)
                assert "my secret answer" not in str(value)
            assert "agentos.input" not in span.attributes
            assert "agentos.output" not in span.attributes


class TestEnvOnly:
    def test_endpoint_never_read_from_stored_settings(
        self, db_session: FirestoreDB, monkeypatch
    ):
        # A stored doc that tries to name an endpoint (and headers) is
        # ignored: the exporter only ever reads os.environ.
        doc = deployment.get_stored_settings(db_session)
        doc.update(
            {
                "otel_endpoint": "http://stored.example/v1/traces",
                "otel_headers": "Authorization=Basic stored",
            }
        )
        db_session.set(
            deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID, doc
        )
        assert otel_export.endpoint() == ""
        assert otel_export.headers() == {}
        deployment.save_stored_settings(db_session, {"otel_enabled": True})
        assert otel_export.configure_otel(db_session) is False
        assert otel_export.is_configured() is False

        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", DUMMY_ENDPOINT)
        assert otel_export.endpoint() == DUMMY_ENDPOINT
        mem = InMemorySpanExporter()
        assert otel_export.configure_otel(db_session, exporter=mem) is True

    def test_headers_parsed_from_env_only(self, monkeypatch):
        assert otel_export.headers() == {}
        monkeypatch.setenv(
            "OTEL_EXPORTER_OTLP_HEADERS",
            "Authorization=Basic abc123,X-Custom=value",
        )
        assert otel_export.headers() == {
            "Authorization": "Basic abc123",
            "X-Custom": "value",
        }

    def test_traces_endpoint_env_is_accepted_as_fallback(self, monkeypatch):
        monkeypatch.setenv(
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", DUMMY_ENDPOINT
        )
        assert otel_export.endpoint() == DUMMY_ENDPOINT


class TestSettingsInventory:
    def test_toggle_is_in_inventory_and_off_by_default(
        self, db_session: FirestoreDB
    ):
        assert "otel_enabled" in deployment.SETTING_KEYS
        assert deployment.ENV_FOR_KEY["otel_enabled"] == "OTEL_ENABLED"
        for mode in ("shared", "local", "demo", "server"):
            assert deployment.MODE_DEFAULTS[mode]["otel_enabled"] is False
        assert deployment.effective_values(db_session)["otel_enabled"] is False

    def test_saved_toggle_is_read(self, db_session: FirestoreDB):
        deployment.save_stored_settings(db_session, {"otel_enabled": True})
        assert otel_export.is_enabled(db_session) is True

    def test_env_toggle_is_read(self, db_session: FirestoreDB, monkeypatch):
        monkeypatch.setattr(settings, "OTEL_ENABLED", True)
        assert otel_export.is_enabled(db_session) is True


class TestRobustness:
    async def test_broken_exporter_never_breaks_the_run(
        self, db_session: FirestoreDB, monkeypatch
    ):
        from opentelemetry.sdk.trace.export import SpanExporter

        class RaisingExporter(SpanExporter):
            def export(self, spans):
                raise RuntimeError("collector is down")

            def shutdown(self):
                pass

        deployment.save_stored_settings(db_session, {"otel_enabled": True})
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", DUMMY_ENDPOINT)
        assert (
            otel_export.configure_otel(db_session, exporter=RaisingExporter())
            is True
        )
        run = await _run_with_steps(db_session)
        assert run["status"] == "completed"
        assert run["completed_at"] is not None

    async def test_on_but_no_endpoint_exports_nothing(
        self, db_session: FirestoreDB
    ):
        deployment.save_stored_settings(db_session, {"otel_enabled": True})
        assert otel_export.configure_otel(db_session) is False
        assert otel_export.is_configured() is False
        await _run_with_steps(db_session)
        assert otel_export.is_configured() is False
