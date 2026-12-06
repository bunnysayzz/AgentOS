"""T12: A/B routing reaches agents.

The variant is a property of the prompt binding, so it is resolved at
run start in ``agent_runtime.run_agent_stream`` through the one shared
function ``ab_testing.resolve_variant`` and recorded on the run row,
the trace step, and the ledger row. The MCP gateway keeps consulting
the same function, so both paths agree.

The fake gateway stands in for the real one: it records the ledger row
the gateway would write, including the variant id the runtime passed
it. A separate test drives the real gateway ``route()`` with a stubbed
provider call.
"""

from datetime import UTC, datetime

import pytest

from app.core.db import FirestoreDB
from app.models.agent import AgentStatus
from app.models.mcp import LLMProvider
from app.schemas.agent import AgentCreate
from app.schemas.mcp import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    ProviderConfigCreate,
)
from app.schemas.prompt import PromptCreate
from app.services import (
    ab_testing,
    agent_runtime,
    agent_service,
    mcp_service,
    prompt_service,
    provider_service,
    run_store,
)
from tests.gateway_fake import record_ledger_row

CONTROL_CONTENT = "You are the control reviewer. Be brief."
CHALLENGER_CONTENT = "You are the challenger reviewer. Be thorough."


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="AB T12 WS", description="ab variant tests"),
        owner=test_user,
    )


async def _make_prompt(db_session, ws, name="Reviewer"):
    return await prompt_service.create_prompt(
        db_session,
        PromptCreate(name=name, initial_content="You are the v1 reviewer."),
        workspace_id=str(ws["id"]),
    )


async def _make_agent(db_session, ws, **overrides):
    fields = {
        "name": "Bound Agent",
        "description": "ab variant test agent",
        "system_prompt": "You are a raw fallback agent.",
        "model_provider": "groq",
        "model_name": "llama-3.3-70b-versatile",
        "temperature": 0.2,
        "max_tokens": 256,
        "config": {"memory_mode": "off"},
    }
    fields.update(overrides)
    created = await agent_service.create_agent(db_session, ws["id"], AgentCreate(**fields))
    created["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, created["id"], created)
    return created


async def _make_running_test(db_session, ws, prompt, traffic_split=50):
    test = ab_testing.create_ab_test(
        db_session,
        str(ws["id"]),
        name="Prompt v2 test",
        prompt_id=str(prompt["id"]),
        variants=[
            {"name": "Control", "content": CONTROL_CONTENT},
            {"name": "Challenger", "content": CHALLENGER_CONTENT},
        ],
        traffic_split=traffic_split,
    )
    ab_testing.start_ab_test(db_session, test["id"])
    variants = ab_testing.list_variants(db_session, test["id"])
    return test, variants


def _control(variants):
    return next(v for v in variants if v.get("is_control"))


def _challenger(variants):
    return next(v for v in variants if not v.get("is_control"))


def _fake_reply(calls):
    """Stand-in for the gateway: records the ledger row it would write."""

    async def fake_plain(db, request, **kwargs):
        calls.append({
            "messages": [(m.role, m.content) for m in (request.messages or [])],
            "kwargs": dict(kwargs),
        })
        resp = ChatCompletionResponse(
            id="chatcmpl-fake",
            model=request.model,
            provider=LLMProvider.GROQ,
            choices=[{"index": 0, "message": {"role": "assistant", "content": "done"}, "finish_reason": "stop"}],
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            cost_usd=0.0001,
            created=datetime.now(UTC),
        )
        record_ledger_row(db, request, resp, kwargs)
        return resp

    return fake_plain


def _system_text(calls, index=0):
    for role, content in calls[index]["messages"]:
        if role == "system":
            return content
    return None


def _ledger_rows(db_session, run_id):
    return db_session.query(run_store.LLM_CALLS, "trace_id", str(run_id))


async def _trace(db_session, run_id):
    run = await run_store.get_run(db_session, str(run_id))
    assert run is not None
    steps = await run_store.list_steps(db_session, str(run_id))
    return run_store.public_run(run, steps)


class TestRuntimeResolvesVariant:
    async def test_run_records_variant_on_row_trace_and_ledger(
        self, db_session, ws, monkeypatch
    ):
        prompt = await _make_prompt(db_session, ws)
        test, variants = await _make_running_test(db_session, ws, prompt, traffic_split=100)
        agent = await _make_agent(db_session, ws, prompt_id=str(prompt["id"]), prompt_version=1)
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))

        result = await agent_runtime.run_agent(db_session, agent, "review this")
        assert result["status"] == "completed", result
        control = _control(variants)

        # The run row records which variant served.
        run = await run_store.get_run(db_session, result["run_id"])
        assert run["ab_variant_id"] == str(control["id"])
        assert run["ab_test_id"] == str(test["id"])
        assert result["ab_variant_id"] == str(control["id"])

        # The runtime hands the variant to the gateway instead of
        # letting it pick a second one.
        assert calls[0]["kwargs"].get("ab_variant_id") == str(control["id"])

        # The model actually saw the variant content, not the bound
        # prompt version's.
        assert _system_text(calls) == CONTROL_CONTENT

        # The trace shows which variant served, on the run and the step.
        trace = await _trace(db_session, result["run_id"])
        assert trace["ab_variant_id"] == str(control["id"])
        assert trace["ab_test_id"] == str(test["id"])
        model_steps = [s for s in trace["steps"] if s["kind"] == "model"]
        assert len(model_steps) == 1
        assert model_steps[0]["ab_variant_id"] == str(control["id"])

        # The ledger records the variant per run.
        rows = _ledger_rows(db_session, result["run_id"])
        assert len(rows) == 1
        assert rows[0]["ab_variant_id"] == str(control["id"])

        # The completion event carries it too.
        completed = [e for e in result["events"] if e["type"] == "run_completed"]
        assert len(completed) == 1
        assert completed[0]["ab_variant_id"] == str(control["id"])

    async def test_two_runs_serve_different_variants(self, db_session, ws, monkeypatch):
        prompt = await _make_prompt(db_session, ws)
        test, variants = await _make_running_test(db_session, ws, prompt, traffic_split=100)
        agent = await _make_agent(db_session, ws, prompt_id=str(prompt["id"]), prompt_version=1)
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))

        first = await agent_runtime.run_agent(db_session, agent, "review this")
        assert first["status"] == "completed", first

        # Flip the split: the second run must serve the other variant.
        # Re-fetch first: the local copy predates start_ab_test, so
        # writing it back would un-start the test.
        test = ab_testing.get_ab_test(db_session, test["id"])
        test["traffic_split"] = 0
        db_session.set(ab_testing.AB_TESTS, test["id"], test)

        second = await agent_runtime.run_agent(db_session, agent, "review this again")
        assert second["status"] == "completed", second

        control = _control(variants)
        challenger = _challenger(variants)
        assert first["ab_variant_id"] == str(control["id"])
        assert second["ab_variant_id"] == str(challenger["id"])
        assert _system_text(calls, 0) == CONTROL_CONTENT
        assert _system_text(calls, 1) == CHALLENGER_CONTENT

        first_rows = _ledger_rows(db_session, first["run_id"])
        second_rows = _ledger_rows(db_session, second["run_id"])
        assert [r["ab_variant_id"] for r in first_rows] == [str(control["id"])]
        assert [r["ab_variant_id"] for r in second_rows] == [str(challenger["id"])]

    async def test_no_running_test_records_no_variant(self, db_session, ws, monkeypatch):
        prompt = await _make_prompt(db_session, ws)
        # Draft test, never started: no running test for this prompt.
        ab_testing.create_ab_test(
            db_session,
            str(ws["id"]),
            name="Draft test",
            prompt_id=str(prompt["id"]),
            variants=[
                {"name": "Control", "content": CONTROL_CONTENT},
                {"name": "Challenger", "content": CHALLENGER_CONTENT},
            ],
            traffic_split=100,
        )
        agent = await _make_agent(db_session, ws, prompt_id=str(prompt["id"]), prompt_version=1)
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))

        result = await agent_runtime.run_agent(db_session, agent, "review this")
        assert result["status"] == "completed", result
        assert result["ab_variant_id"] is None
        assert calls[0]["kwargs"].get("ab_variant_id") is None
        # No test running: the bound prompt version runs as before.
        assert _system_text(calls) == "You are the v1 reviewer."

        run = await run_store.get_run(db_session, result["run_id"])
        assert run["ab_variant_id"] is None
        assert run["ab_test_id"] is None
        trace = await _trace(db_session, result["run_id"])
        assert trace["ab_variant_id"] is None
        assert trace["steps"][0]["ab_variant_id"] is None
        rows = _ledger_rows(db_session, result["run_id"])
        assert len(rows) == 1
        assert rows[0]["ab_variant_id"] is None

    async def test_stopped_test_records_no_variant(self, db_session, ws, monkeypatch):
        prompt = await _make_prompt(db_session, ws)
        test, _variants = await _make_running_test(db_session, ws, prompt, traffic_split=100)
        ab_testing.stop_ab_test(db_session, test["id"])
        agent = await _make_agent(db_session, ws, prompt_id=str(prompt["id"]), prompt_version=1)
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))

        result = await agent_runtime.run_agent(db_session, agent, "review this")
        assert result["status"] == "completed", result
        assert result["ab_variant_id"] is None
        assert _system_text(calls) == "You are the v1 reviewer."


class TestSharedResolveVariant:
    def test_resolve_variant_none_without_running_test(self, db_session, ws):
        prompt = {"id": "no-such-prompt"}
        assert ab_testing.resolve_variant(db_session, prompt["id"]) is None
        assert ab_testing.resolve_variant(db_session, prompt["id"], test_id="no-such-test") is None

    async def test_resolve_variant_same_run_same_variant(self, db_session, ws):
        prompt = await _make_prompt(db_session, ws)
        test, _variants = await _make_running_test(db_session, ws, prompt, traffic_split=50)
        run_id = "agree-run-1"
        # Runtime shape (by prompt), gateway shape (by test id), and
        # workspace shape all resolve the same variant for one run:
        # the run id seeds the pick, so both paths agree.
        by_prompt = ab_testing.resolve_variant(db_session, str(prompt["id"]), run_id=run_id)
        by_test = ab_testing.resolve_variant(
            db_session, str(prompt["id"]), test_id=str(test["id"]), run_id=run_id
        )
        by_workspace = ab_testing.resolve_variant(
            db_session, str(prompt["id"]), run_id=run_id, workspace_id=str(ws["id"])
        )
        assert by_prompt is not None and by_test is not None and by_workspace is not None
        assert by_prompt["id"] == by_test["id"] == by_workspace["id"]
        # And the same run id resolves the same variant every time.
        again = ab_testing.resolve_variant(db_session, str(prompt["id"]), run_id=run_id)
        assert again["id"] == by_prompt["id"]

    async def test_resolve_variant_both_variants_appear(self, db_session, ws):
        prompt = await _make_prompt(db_session, ws)
        _test, variants = await _make_running_test(db_session, ws, prompt, traffic_split=50)
        seen = {
            ab_testing.resolve_variant(db_session, str(prompt["id"]), run_id=f"sweep-{i}")["id"]
            for i in range(30)
        }
        assert seen == {str(v["id"]) for v in variants}


class TestGatewayPath:
    async def test_gateway_resolves_through_shared_function(
        self, db_session, ws, monkeypatch
    ):
        prompt = await _make_prompt(db_session, ws)
        test, variants = await _make_running_test(db_session, ws, prompt, traffic_split=100)
        await provider_service.upsert_provider_config(
            db_session,
            ProviderConfigCreate(provider=LLMProvider.OPENAI, api_key="sk-test-openai"),
        )
        seen_messages: list = []

        async def fake_call(api_key, messages, model, temperature, max_tokens, base_url="https://api.openai.com/v1", **kwargs):
            seen_messages.append(messages)
            return {
                "choices": [{"message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            }

        monkeypatch.setattr(mcp_service, "_call_openai_compatible", fake_call)

        calls = []
        real_resolve = ab_testing.resolve_variant

        def spy(db, prompt_id, test_id=None, run_id=None, **kwargs):
            calls.append((prompt_id, test_id, run_id))
            return real_resolve(db, prompt_id, test_id=test_id, run_id=run_id, **kwargs)

        monkeypatch.setattr(ab_testing, "resolve_variant", spy)

        resp = await mcp_service.route_chat_completion(
            db_session,
            ChatCompletionRequest(
                model="gpt-4o-mini",
                messages=[ChatMessage(role="user", content="ping")],
                prompt_id=str(prompt["id"]),
            ),
            workspace_id=str(ws["id"]),
        )
        control = _control(variants)
        assert resp.ab_variant_id == str(control["id"])
        # The gateway consulted the same shared function, once.
        assert len(calls) == 1
        assert calls[0][0] == str(prompt["id"])
        assert calls[0][1] is None
        assert calls[0][2]  # the gateway run id seeds the pick
        # The variant content replaced the system prompt.
        system = next(m["content"] for m in seen_messages[0] if m["role"] == "system")
        assert system == CONTROL_CONTENT

        # The gateway run row and the ledger row record the variant.
        # resp.id is chatcmpl-<llm_call_id>: the ledger row joins the
        # call to its run through trace_id.
        llm_call = db_session.get(run_store.LLM_CALLS, resp.id.replace("chatcmpl-", ""))
        assert llm_call is not None
        run = await run_store.get_run(db_session, llm_call["trace_id"])
        assert run is not None
        assert run["ab_variant_id"] == str(control["id"])
        assert run["ab_test_id"] == str(test["id"])
        rows = _ledger_rows(db_session, run["id"])
        assert len(rows) == 1
        assert rows[0]["ab_variant_id"] == str(control["id"])
        # The results ledger is fed by the real call, not by hand.
        results = db_session.query(ab_testing.AB_RESULTS, "variant_id", str(control["id"]))
        assert len(results) == 1
        assert results[0]["test_id"] == str(test["id"])

    async def test_gateway_trusts_runtime_variant_and_does_not_repick(
        self, db_session, ws, monkeypatch
    ):
        prompt = await _make_prompt(db_session, ws)
        _test, variants = await _make_running_test(db_session, ws, prompt, traffic_split=100)
        await provider_service.upsert_provider_config(
            db_session,
            ProviderConfigCreate(provider=LLMProvider.OPENAI, api_key="sk-test-openai"),
        )
        seen_messages: list = []

        async def fake_call(api_key, messages, model, temperature, max_tokens, base_url="https://api.openai.com/v1", **kwargs):
            seen_messages.append(messages)
            return {
                "choices": [{"message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            }

        monkeypatch.setattr(mcp_service, "_call_openai_compatible", fake_call)

        calls = []
        real_resolve = ab_testing.resolve_variant

        def spy(db, prompt_id, test_id=None, run_id=None, **kwargs):
            calls.append((prompt_id, test_id, run_id))
            return real_resolve(db, prompt_id, test_id=test_id, run_id=run_id, **kwargs)

        monkeypatch.setattr(ab_testing, "resolve_variant", spy)

        challenger = _challenger(variants)
        resp = await mcp_service.route_chat_completion(
            db_session,
            ChatCompletionRequest(
                model="gpt-4o-mini",
                messages=[
                    ChatMessage(role="system", content="caller system"),
                    ChatMessage(role="user", content="ping"),
                ],
                prompt_id=str(prompt["id"]),
            ),
            workspace_id=str(ws["id"]),
            ab_variant_id=str(challenger["id"]),
        )
        # The runtime already picked the challenger (split 100 would
        # have picked the control): the gateway trusts it, never
        # re-picks, and never swaps the system text the caller set.
        assert resp.ab_variant_id == str(challenger["id"])
        assert calls == []
        system = next(m["content"] for m in seen_messages[0] if m["role"] == "system")
        assert system == "caller system"

        llm_call = db_session.get(run_store.LLM_CALLS, resp.id.replace("chatcmpl-", ""))
        assert llm_call is not None
        run = await run_store.get_run(db_session, llm_call["trace_id"])
        assert run is not None
        assert run["ab_variant_id"] == str(challenger["id"])
        rows = _ledger_rows(db_session, run["id"])
        assert len(rows) == 1
        assert rows[0]["ab_variant_id"] == str(challenger["id"])
