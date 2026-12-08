"""OpenTelemetry export of finished run traces (T21, G20).

A finished or parked run (completed, failed, cancelled, paused,
awaiting_approval) becomes one root span plus one child span per run
step, sent to any OTel collector (Langfuse speaks OTLP, so it works
there too). Off by default: with the toggle off no provider is built,
no span is created, and runs behave exactly as before.

Settings, and where each one lives:

- ``otel_enabled`` is a deployment setting (``SETTING_KEYS`` in
  ``app.core.deployment``): env ``OTEL_ENABLED`` beats the config file
  beats the saved Admin UI value beats the mode default (False). It is
  re-read on every finished run, so flipping it in Admin Settings
  takes effect without a restart.
- The endpoint is env-only, like ``DATABASE_URL`` and the SSO secret:
  ``OTEL_EXPORTER_OTLP_ENDPOINT`` (or the standard
  ``OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`` fallback), read straight from
  ``os.environ`` at export time. It is never read from stored settings
  or the config file, and never logged. Same for
  ``OTEL_EXPORTER_OTLP_HEADERS`` (``k=v,k2=v2``), which is how a
  collector that needs auth (Langfuse uses a Basic auth header) gets
  its credential: env only, never stored, never logged.
- With the toggle on but no endpoint configured, nothing is exported
  and a warning is logged once: an enabled toggle with nowhere to send
  must not silently drop traces, but it must not break runs either.

Span contents: run and step metadata only (ids, agent, workspace,
status, tokens, cost, durations, tool names). Run input and output
text are never put on a span: they can hold user data and secrets,
and a collector is a third party.

Robustness: export is best-effort and synchronous-safe. Any failure
(missing exporter package, unreachable collector, a span processor
that raises) is logged and swallowed, so a broken collector can never
fail a run. The OTLP exporter package is imported lazily, so this
module imports fine on an install without it.

The tracer provider is owned by this module, not registered as the
global provider: the app never sets a global provider, and tests can
inject an in-memory exporter through :func:`configure_otel` without
fighting the SDK's set-once global.
"""

import logging
import os

from app.core.collections import RUN_STEPS

logger = logging.getLogger(__name__)

SERVICE_NAME = "agentos"
# Finished and parked runs export: a paused or approval-parked run is
# visible in the trace backend at once, and a run that later resumes
# and finishes exports a second span carrying its final status, told
# apart by the status attribute.
TERMINAL_STATUSES = ("completed", "failed", "cancelled", "paused", "awaiting_approval")
ERROR_MESSAGE_MAX_CHARS = 500

# Module state: the provider/exporter built by configure_otel, plus
# the endpoint/headers they were built for. The endpoint is read at
# first configure; changing it needs a restart (or reset_otel): the
# OTel provider is a boot-time object, like the rest of the config.
_state: dict = {
    "provider": None,
    "exporter": None,
    "endpoint": None,
    "headers": None,
    "warned_no_endpoint": False,
}


def is_enabled(db=None) -> bool:
    """True when the otel_enabled deployment setting resolves on."""
    try:
        from app.core import deployment

        return bool(deployment.effective_values(db).get("otel_enabled", False))
    except Exception as e:
        logger.warning("OTel enabled check failed, treating as off: %s", e)
        return False


def endpoint() -> str:
    """The OTLP endpoint, from the environment only.

    Never from stored settings or the config file: the endpoint (and
    the headers) may point at a collector that needs credentials.
    """
    return (
        os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
        or os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
    )


def headers() -> dict:
    """OTLP headers from the environment only (``k=v,k2=v2``).

    Values are returned as-is; the caller never logs them.
    """
    raw = os.environ.get("OTEL_EXPORTER_OTLP_HEADERS", "").strip()
    parsed: dict[str, str] = {}
    if not raw:
        return parsed
    for pair in raw.split(","):
        if "=" not in pair:
            continue
        key, value = pair.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key:
            parsed[key] = value
    return parsed


def is_configured() -> bool:
    """True when a provider (and exporter) is built and ready."""
    return _state["provider"] is not None


def configure_otel(db=None, exporter=None) -> bool:
    """Build (or rebuild) the tracer provider from current settings.

    ``exporter`` is the test hook: pass an in-memory exporter and no
    endpoint is needed. With no injected exporter the OTLP exporter is
    built from the env endpoint. Returns True when exporting is ready.
    A previous provider is shut down before a rebuild. Never raises.
    """
    try:
        if not is_enabled(db):
            _shutdown()
            return False
        if exporter is None and _state["exporter"] is not None:
            # Already configured with an injected (test) exporter: keep it.
            return True
        ep = endpoint()
        hdrs = headers()
        if exporter is None and not ep:
            if not _state["warned_no_endpoint"]:
                logger.warning(
                    "OTel export is on (otel_enabled) but no OTLP endpoint "
                    "is set (OTEL_EXPORTER_OTLP_ENDPOINT): run traces are "
                    "not being exported."
                )
                _state["warned_no_endpoint"] = True
            return False
        if (
            _state["provider"] is not None
            and _state["exporter"] is exporter
            and _state["endpoint"] == ep
            and _state["headers"] == hdrs
        ):
            return True
        _shutdown()
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import (
            BatchSpanProcessor,
            SimpleSpanProcessor,
        )

        if exporter is None:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter,
            )

            exporter = OTLPSpanExporter(endpoint=ep, headers=hdrs or None)
            processor = BatchSpanProcessor(exporter)
        else:
            # Injected exporter (tests): export synchronously on span
            # end so assertions can read spans right after the run.
            processor = SimpleSpanProcessor(exporter)
        provider = TracerProvider(
            resource=Resource.create({"service.name": SERVICE_NAME})
        )
        provider.add_span_processor(processor)
        _state["provider"] = provider
        _state["exporter"] = exporter
        _state["endpoint"] = ep
        _state["headers"] = hdrs
        _state["warned_no_endpoint"] = False
        return True
    except Exception as e:
        logger.warning("OTel exporter setup failed, traces disabled: %s", e)
        _shutdown()
        return False


def reset_otel() -> None:
    """Drop all OTel state (tests). Shuts the provider down first."""
    _shutdown()
    _state["warned_no_endpoint"] = False


def _shutdown() -> None:
    provider = _state.get("provider")
    _state["provider"] = None
    _state["exporter"] = None
    _state["endpoint"] = None
    _state["headers"] = None
    if provider is not None:
        try:
            provider.shutdown()
        except Exception:
            pass


def _parse_time(iso_value):
    """Parse an ISO timestamp to epoch nanoseconds, or None."""
    if not iso_value:
        return None
    try:
        from datetime import datetime

        dt = datetime.fromisoformat(str(iso_value).replace("Z", "+00:00"))
        return int(dt.timestamp() * 1_000_000_000)
    except Exception:
        return None


def _span_attrs(run: dict) -> dict:
    """Root-span attributes: run metadata only, never input/output."""
    attrs: dict = {
        "agentos.run_id": str(run.get("id") or ""),
        "agentos.agent_id": str(run.get("agent_id") or ""),
        "agentos.workspace_id": str(run.get("workspace_id") or ""),
        "agentos.status": str(run.get("status") or ""),
        "agentos.trigger_source": str(run.get("trigger_source") or "manual"),
        "agentos.total_tokens": int(run.get("total_tokens") or 0),
        "agentos.cost_usd": float(run.get("cost_usd") or 0.0),
    }
    if run.get("agent_name"):
        attrs["agentos.agent_name"] = str(run["agent_name"])
    if run.get("duration_ms") is not None:
        attrs["agentos.duration_ms"] = int(run["duration_ms"])
    if run.get("parent_run_id"):
        attrs["agentos.parent_run_id"] = str(run["parent_run_id"])
    if run.get("team_id"):
        attrs["agentos.team_id"] = str(run["team_id"])
    if run.get("orchestrator_id"):
        attrs["agentos.orchestrator_id"] = str(run["orchestrator_id"])
    if run.get("eval_run_id"):
        attrs["agentos.eval_run_id"] = str(run["eval_run_id"])
    return attrs


def _step_attrs(step: dict) -> dict:
    """Step-span attributes: step metadata only, never input/output."""
    attrs: dict = {
        "agentos.step_seq": int(step.get("seq") or 0),
        "agentos.step_kind": str(step.get("kind") or ""),
        "agentos.step_status": str(step.get("status") or ""),
        "agentos.prompt_tokens": int(step.get("prompt_tokens") or 0),
        "agentos.completion_tokens": int(step.get("completion_tokens") or 0),
        "agentos.cost_usd": float(step.get("cost_usd") or 0.0),
    }
    if step.get("name"):
        attrs["agentos.step_name"] = str(step["name"])
    if step.get("model"):
        attrs["agentos.model"] = str(step["model"])
    if step.get("provider"):
        attrs["agentos.provider"] = str(step["provider"])
    if step.get("tool_name"):
        attrs["agentos.tool_name"] = str(step["tool_name"])
    if step.get("duration_ms") is not None:
        attrs["agentos.duration_ms"] = int(step["duration_ms"])
    return attrs


def export_run_trace(db, run: dict, steps: list[dict] | None = None) -> int:
    """Export one finished or parked run as a root span plus a span per step.

    Returns the number of spans exported (0 when disabled, skipped,
    or on any failure). Never raises: a broken exporter must never
    fail the run it is tracing.
    """
    try:
        status = str(run.get("status") or "")
        if status not in TERMINAL_STATUSES:
            return 0
        if not configure_otel(db):
            return 0
        provider = _state["provider"]
        if provider is None:
            return 0
        if steps is None:
            try:
                steps = db.query(
                    RUN_STEPS, "run_id", str(run.get("id"))
                )
            except Exception as e:
                logger.warning("OTel step read failed for run %s: %s", run.get("id"), e)
                steps = []
            steps = sorted(steps, key=lambda s: (s.get("seq") or 0))
        from opentelemetry import trace
        from opentelemetry.trace import SpanKind, Status, StatusCode

        tracer = provider.get_tracer("agentos.run_store")
        start_ns = _parse_time(run.get("started_at") or run.get("created_at"))
        end_ns = _parse_time(run.get("completed_at"))
        exported = 0
        with tracer.start_as_current_span(
            "agent.run",
            kind=SpanKind.INTERNAL,
            attributes=_span_attrs(run),
            start_time=start_ns,
            end_on_exit=False,
        ) as root:
            if status == "completed":
                root.set_status(Status(StatusCode.OK))
            elif status == "failed":
                error = str(run.get("error_message") or "run failed")
                root.set_status(
                    Status(StatusCode.ERROR, error[:ERROR_MESSAGE_MAX_CHARS])
                )
                root.set_attribute(
                    "agentos.error_message", error[:ERROR_MESSAGE_MAX_CHARS]
                )
            ctx = trace.set_span_in_context(root)
            for step in steps:
                step_start = _parse_time(step.get("created_at"))
                step_end = None
                if step_start is not None and step.get("duration_ms") is not None:
                    try:
                        step_end = step_start + int(step["duration_ms"]) * 1_000_000
                    except (TypeError, ValueError):
                        step_end = None
                kind = str(step.get("kind") or "step")
                with tracer.start_as_current_span(
                    f"agent.run.step.{kind}",
                    context=ctx,
                    kind=SpanKind.INTERNAL,
                    attributes=_step_attrs(step),
                    start_time=step_start,
                    end_on_exit=False,
                ) as child:
                    if str(step.get("status") or "") in ("failed", "error"):
                        child.set_status(Status(StatusCode.ERROR))
                    if step_end is not None:
                        child.end(end_time=step_end)
                    else:
                        child.end()
                    exported += 1
            if end_ns is not None:
                root.end(end_time=end_ns)
            else:
                root.end()
            exported += 1
        return exported
    except Exception as e:
        logger.warning(
            "OTel export failed for run %s: %s", run.get("id"), e
        )
        return 0
