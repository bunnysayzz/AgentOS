"""Evaluation framework service - LLM judges, regression detection, eval runs."""

import difflib
import json
import math
import time

from app.services.code_evaluators import (
    code_evaluator_summary,
    normalize_code_evaluators,
    run_code_evaluators,
)

from app.core import deployment
from app.core.collections import EVAL_RUNS, EVAL_SUITES
from app.core.db import AnyDB, new_id, now_iso

_JUDGE_PROMPT = """You are an evaluation judge. Score how well the assistant's response answers the input.

Input:
{input_text}

Expected output:
{expected}

Evaluation criteria:
{criteria}

Assistant response:
{actual}

Reply with JSON only, no markdown, in exactly this shape:
{{"score": <number 0.0 to 1.0>, "passed": <true or false>, "reasoning": "<one or two sentences>"}}"""


# ─── Eval Suites ─────────────────────────────────────

def create_eval_suite(
    db: AnyDB,
    workspace_id: str,
    name: str,
    description: str | None = None,
    test_cases: list[dict] | None = None,
    agent_id: str | None = None,
) -> dict:
    """Create an evaluation suite, optionally linked to its agent.

    The link is what makes a seeded suite usable in one click: the
    Evaluations page preselects this agent for a run instead of
    asking the user to guess which agent the cases were written for.
    """
    normalized_cases = []
    for tc in test_cases or []:
        row = dict(tc or {})
        row.setdefault("id", new_id())
        row["code_evaluators"] = normalize_code_evaluators(
            row.get("code_evaluators")
        )
        normalized_cases.append(row)
    suite = {
        "id": new_id(),
        "workspace_id": workspace_id,
        "agent_id": str(agent_id) if agent_id else None,
        "name": name,
        "description": description,
        "test_cases": normalized_cases,
        "created_at": now_iso(),
        "updated_at": now_iso(),
    }
    db.add(EVAL_SUITES, suite)
    return suite


def list_eval_suites(db: AnyDB, workspace_id: str) -> list[dict]:
    """List all eval suites for a workspace."""
    rows = db.query(EVAL_SUITES, "workspace_id", workspace_id)
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows


def get_eval_suite(db: AnyDB, suite_id: str) -> dict | None:
    """Get an eval suite by ID."""
    return db.get(EVAL_SUITES, suite_id)


def delete_eval_suite(db: AnyDB, workspace_id: str, suite_id: str) -> dict | None:
    """Delete a suite and every run that belongs to it (#438).

    Returns the deleted suite row with ``deleted_runs`` counted, or
    None when the suite does not exist in this workspace. Runs are
    deleted first so a failure mid-way never leaves orphan runs
    pointing at a suite that is gone. Spend ledger rows are not
    touched: deleting a suite cleans up the suite, it does not
    rewrite what past runs cost.
    """
    suite = db.get(EVAL_SUITES, suite_id)
    if not suite or str(suite.get("workspace_id") or "") != str(workspace_id):
        return None
    runs = [
        r for r in db.query(EVAL_RUNS, "suite_id", suite_id)
        if str(r.get("workspace_id") or "") == str(workspace_id)
    ]
    for run in runs:
        db.delete(EVAL_RUNS, str(run["id"]))
    db.delete(EVAL_SUITES, suite_id)
    return {**suite, "deleted_runs": len(runs)}


def add_test_case(
    db: AnyDB,
    suite_id: str,
    input_text: str,
    expected_output: str | None = None,
    criteria: str | None = None,
    tags: list[str] | None = None,
    expected_tools: list[str] | None = None,
    forbidden_tools: list[str] | None = None,
    source_run_id: str | None = None,
    code_evaluators: list[dict] | None = None,
) -> dict:
    """Add a test case to an eval suite."""
    suite = db.get(EVAL_SUITES, suite_id)
    if not suite:
        from app.services.workspace_service import WorkspaceNotFoundError
        raise WorkspaceNotFoundError()
    
    test_case = {
        "id": new_id(),
        "input": input_text,
        "expected_output": expected_output,
        "criteria": criteria,
        "tags": tags or [],
        # Trajectory expectations: the path matters, not only the
        # final answer. Checked deterministically at eval time.
        "expected_tools": list(expected_tools or []),
        "forbidden_tools": list(forbidden_tools or []),
        # Batch 16 (#539): deterministic checks, no LLM spend.
        "code_evaluators": normalize_code_evaluators(code_evaluators),
        "source_run_id": source_run_id,
        "created_at": now_iso(),
    }
    
    test_cases = suite.get("test_cases") or []
    test_cases.append(test_case)
    suite["test_cases"] = test_cases
    suite["updated_at"] = now_iso()
    db.set(EVAL_SUITES, suite_id, suite)
    return test_case


def check_trajectory(tc: dict, actual_tools: list[str]) -> dict:
    """Deterministic trajectory verdict for one eval case.

    Passes when every expected tool ran at least once and no
    forbidden tool ran. Order is reported, not enforced: parallel
    calls legitimately reorder, a missing or banned call does not.
    """
    expected = [str(t) for t in (tc.get("expected_tools") or [])]
    forbidden = [str(t) for t in (tc.get("forbidden_tools") or [])]
    actual = [str(t) for t in (actual_tools or [])]
    missing = [t for t in expected if t not in actual]
    banned_hit = [t for t in forbidden if t in actual]
    return {
        "expected_tools": expected,
        "forbidden_tools": forbidden,
        "actual_tools": actual,
        "missing_tools": missing,
        "forbidden_tools_used": banned_hit,
        "passed": not missing and not banned_hit,
    }


def create_case_from_run(
    db: AnyDB,
    workspace_id: str,
    run: dict,
    suite_id: str | None = None,
    expected_output: str | None = None,
    input_text: str | None = None,
) -> dict:
    """Failure-to-test: turn a real run into a permanent eval case.

    Captures the exact input, the tools that actually ran as the
    trajectory expectation, and the output as expected only when the
    caller confirms it (a failed run's output is not ground truth).
    Without a suite, cases land in one reused "Regression from runs"
    suite per workspace so the button never asks for setup first.
    """
    from app.services.workspace_service import WorkspaceNotFoundError

    if suite_id:
        suite = get_eval_suite(db, suite_id)
        if not suite or str(suite.get("workspace_id")) != str(workspace_id):
            raise WorkspaceNotFoundError()
    else:
        suite = next(
            (x for x in list_eval_suites(db, workspace_id)
             if x.get("name") == "Regression from runs"),
            None,
        ) or create_eval_suite(
            db, workspace_id, "Regression from runs",
            "Cases captured from real runs with Make test. "
            "Each case replays the input and checks the tool trajectory.",
        )
    tools = [
        str(c.get("tool"))
        for c in (run.get("tool_calls") or [])
        if c.get("tool") and c.get("ok")
    ]
    # Trace to dataset (#502): the caller may edit the prefilled
    # input and expected output first, and secrets are stripped from
    # both either way, so a key pasted into a run input never lands
    # in a permanent dataset case.
    from app.services.quality_service import strip_secrets_from_text

    case = add_test_case(
        db, str(suite["id"]),
        input_text=strip_secrets_from_text(
            input_text if input_text is not None else str(run.get("input") or "")
        ),
        expected_output=(
            strip_secrets_from_text(expected_output)
            if expected_output is not None else None
        ),
        criteria=(
            f"Regression case from run {run.get('id')} "
            f"(status {run.get('status')})."
        ),
        tags=["from-run"],
        expected_tools=tools,
        source_run_id=str(run.get("id") or ""),
    )
    return {"suite_id": str(suite["id"]), "suite_name": suite.get("name"), "test_case": case}


# ─── Eval Runs ───────────────────────────────────────

def create_eval_run(
    db: AnyDB,
    workspace_id: str,
    suite_id: str,
    agent_id: str | None = None,
    model_name: str | None = None,
    repeat_k: int = 1,
    prompt_id: str | None = None,
    prompt_label: str | None = None,
    experiment_id: str | None = None,
) -> dict:
    """Create an evaluation run.

    ``repeat_k`` runs every case k times for a pass^k reliability
    score: one good run proves little, k consistent runs prove more.
    Clamped to 1..8 so a typo cannot multiply spend without bound.
    """
    if not agent_id:
        # A suite linked to an agent runs against that agent by
        # default, on every transport.
        suite = get_eval_suite(db, suite_id)
        agent_id = (suite or {}).get("agent_id")
    try:
        repeat_k = max(1, min(8, int(repeat_k or 1)))
    except (TypeError, ValueError):
        repeat_k = 1
    run = {
        "id": new_id(),
        "workspace_id": workspace_id,
        "suite_id": suite_id,
        "agent_id": agent_id,
        "model_name": model_name,
        "repeat_k": repeat_k,
        # Batch 16 (#539) prompt experiments: the label arm this
        # run serves, recorded so results name what actually ran.
        "prompt_id": str(prompt_id) if prompt_id else None,
        "prompt_label": prompt_label,
        "experiment_id": str(experiment_id) if experiment_id else None,
        "status": "pending",
        "results": [],
        "summary": None,
        "created_at": now_iso(),
        "completed_at": None,
    }
    db.add(EVAL_RUNS, run)
    return run


def list_eval_runs(db: AnyDB, workspace_id: str, suite_id: str | None = None) -> list[dict]:
    """List eval runs for a workspace."""
    if suite_id:
        rows = db.query(EVAL_RUNS, "suite_id", suite_id)
    else:
        rows = db.query(EVAL_RUNS, "workspace_id", workspace_id)
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows


def get_eval_run(db: AnyDB, run_id: str) -> dict | None:
    """Get an eval run by ID."""
    return db.get(EVAL_RUNS, run_id)


def record_eval_result(
    db: AnyDB,
    run_id: str,
    test_case_id: str,
    input_text: str,
    actual_output: str,
    score: float,  # 0.0 - 1.0
    judge_reasoning: str | None = None,
    passed: bool | None = None,
) -> dict:
    """Record a single eval result."""
    run = db.get(EVAL_RUNS, run_id)
    if not run:
        from app.services.workspace_service import WorkspaceNotFoundError
        raise WorkspaceNotFoundError()
    
    result = {
        "id": new_id(),
        "run_id": run_id,
        "test_case_id": test_case_id,
        "input": input_text,
        "actual_output": actual_output,
        "score": score,
        "judge_reasoning": judge_reasoning,
        "passed": passed if passed is not None else score >= 0.7,
        "created_at": now_iso(),
    }
    
    results = run.get("results") or []
    results.append(result)
    run["results"] = results
    db.set(EVAL_RUNS, run_id, run)
    return result


def complete_eval_run(db: AnyDB, run_id: str) -> dict:
    """Mark an eval run as completed and compute summary."""
    run = db.get(EVAL_RUNS, run_id)
    if not run:
        from app.services.workspace_service import WorkspaceNotFoundError
        raise WorkspaceNotFoundError()

    run["status"] = "completed"
    run["completed_at"] = now_iso()
    run["summary"] = _build_summary(run.get("results") or [], _eval_spend(db, run_id), int(run.get("repeat_k") or 1))
    db.set(EVAL_RUNS, run_id, run)
    return run


def _eval_spend(db: AnyDB, run_id: str) -> dict:
    """Sum one eval run's ledger spend, written once at completion.

    T14 G14: every model call an eval run makes is tagged with
    ``eval_run_id`` in ``llm_calls``, so the run's spend is the sum
    of that ledger slice. Computed when the run completes and stored
    in the summary, never recomputed on read, the same write-once
    pattern as the workflow finish totals (G7). A ledger read that
    fails still leaves zeros instead of failing the completion.
    """
    from app.services import mcp_service

    total_cost = 0.0
    total_tokens = 0
    try:
        rows = db.query(mcp_service.LLM_CALLS, "eval_run_id", str(run_id))
    except Exception:
        rows = []
    for row in rows:
        total_cost += float(row.get("cost_usd") or 0)
        total_tokens += int(row.get("total_tokens") or 0)
    return {"total_cost_usd": round(total_cost, 8), "total_tokens": total_tokens}


def _build_summary(results: list[dict], spend: dict | None = None, repeat_k: int = 1) -> dict:
    """Aggregate eval results into the run summary shape.

    ``spend`` is the run's ledger totals at completion time
    (``total_cost_usd``, ``total_tokens``); runs completed before T14
    have no spend and read as zeros.
    """
    total = len(results)
    passed = sum(1 for r in results if r.get("passed"))
    scores = [r.get("score", 0) for r in results]
    avg_score = sum(scores) / total if total > 0 else 0
    spend = spend or {"total_cost_usd": 0.0, "total_tokens": 0}
    # pass^k: per case, the chance k independent trials all pass,
    # estimated as C(c, k) / C(n, k) for c passes in n trials, then
    # averaged across cases. Cases with fewer trials than k cannot
    # support the estimate and are left out, named by their trial
    # count in per_case so a small sample never reads as a claim.
    by_case: dict[str, list[dict]] = {}
    for r in results:
        by_case.setdefault(str(r.get("test_case_id") or ""), []).append(r)
    per_case = []
    estimates = []
    for case_id, rows in by_case.items():
        n = len(rows)
        c = sum(1 for r in rows if r.get("passed"))
        estimate = None
        if n >= repeat_k:
            estimate = (
                math.comb(c, repeat_k) / math.comb(n, repeat_k)
                if c >= repeat_k else 0.0
            )
            estimates.append(estimate)
        per_case.append({
            "test_case_id": case_id,
            "trials": n,
            "passed_trials": c,
            "pass_hat_k": round(estimate, 4) if estimate is not None else None,
            "avg_score": round(
                sum(float(r.get("score") or 0) for r in rows) / n, 3
            ) if n else 0,
        })
    code_checks = [
        check
        for r in results
        for check in (r.get("code_evaluators") or [])
    ]
    cases_with_code = [
        r for r in results if r.get("code_evaluators")
    ]
    return {
        "code_evaluators": {
            "checks_total": len(code_checks),
            "checks_passed": sum(1 for c in code_checks if c.get("passed")),
            "cases_with_code": len(cases_with_code),
            "cases_code_passed": sum(
                1 for r in cases_with_code
                if all(c.get("passed") for c in r.get("code_evaluators") or [])
            ),
        },
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "pass_rate": round(passed / total * 100, 1) if total > 0 else 0,
        "avg_score": round(avg_score, 3),
        "min_score": min(scores) if scores else 0,
        "max_score": max(scores) if scores else 0,
        "total_cost_usd": spend.get("total_cost_usd", 0.0),
        "total_tokens": spend.get("total_tokens", 0),
        "repeat_k": repeat_k,
        "pass_at_1": round(passed / total, 4) if total > 0 else None,
        "pass_hat_k": (
            round(sum(estimates) / len(estimates), 4) if estimates else None
        ),
        "per_case": per_case,
    }


# ─── Auto-execution (run the agent, then LLM-judge) ──


async def execute_eval_run(db: AnyDB, run_id: str) -> dict:
    """Execute every test case in a run's suite and judge the outputs.

    Each case runs through the run's agent (full tool loop via the runs
    API) or the run's bare model, then an LLM judge scores it. If the judge
    is unreachable or returns unparseable JSON, a deterministic heuristic
    scores the case instead. The run ends ``completed`` with the same summary
    shape as a manually-recorded run.
    """
    from app.services.workspace_service import WorkspaceNotFoundError

    run = db.get(EVAL_RUNS, run_id)
    if not run:
        raise WorkspaceNotFoundError()
    if run.get("status") == "completed":
        return run

    suite = db.get(EVAL_SUITES, run.get("suite_id") or "")
    if not suite:
        raise WorkspaceNotFoundError()

    run["status"] = "running"
    run["started_at"] = now_iso()
    run["error_message"] = None
    db.set(EVAL_RUNS, run_id, run)

    # The eval run itself is a run row too, under the eval run's own
    # id, so it shows in run history and the trace endpoint finds it
    # with its case runs linked underneath. Best effort: a row that
    # cannot be created never fails the eval.
    from app.services import run_store

    eval_run_row = None
    try:
        eval_run_row = await run_store.create_gateway_run(
            db,
            run.get("workspace_id"),
            f"Eval run: {suite.get('name') or 'suite'}",
            run_id=str(run["id"]),
            agent_name="eval",
        )
        eval_run_row["eval_run_id"] = str(run["id"])
        run_store.save_run(db, eval_run_row)
    except Exception:
        eval_run_row = None

    results: list[dict] = []
    repeat_k = max(1, min(8, int(run.get("repeat_k") or 1)))
    # Trial-major order: every case once, then again, so a budget
    # stop mid-set still leaves one full pass over the suite.
    trial_cases = [
        (trial, tc)
        for trial in range(repeat_k)
        for tc in (suite.get("test_cases") or [])
    ]
    for trial_index, tc in trial_cases:
        result = {
            "id": new_id(),
            "run_id": run_id,
            "test_case_id": tc.get("id"),
            "input": tc.get("input", ""),
            "actual_output": "",
            "score": 0.0,
            "passed": False,
            "judge_reasoning": "",
            "agent_run_id": None,
            "judge_run_id": None,
            "trial_index": trial_index,
            "created_at": now_iso(),
        }
        started = time.monotonic()
        try:
            actual, agent_run_id, actual_tools = await _execute_case(db, run, tc)
            result["agent_run_id"] = agent_run_id
            result["trajectory"] = check_trajectory(tc, actual_tools)
            if _is_all_providers_error(actual):
                raise RuntimeError("No LLM provider available to run this evaluation")
            result["actual_output"] = actual
            if not actual.strip():
                result["judge_reasoning"] = "Agent produced no output"
            else:
                result.update(await _judge_case(db, run, tc, actual))
            result["duration_ms"] = round((time.monotonic() - started) * 1000, 1)
            result["cost_usd"] = await _case_cost_usd(db, agent_run_id)
            # Batch 16 (#539): deterministic code checks run next to
            # the judge score and cost nothing. A failed hard check
            # fails the case even when the judge liked the answer.
            checks = run_code_evaluators(
                tc, actual,
                duration_ms=result["duration_ms"],
                cost_usd=result["cost_usd"],
            )
            if checks:
                result["code_evaluators"] = checks
                result["code_summary"] = code_evaluator_summary(checks)
                if not all(c.get("passed") for c in checks):
                    result["passed"] = False
                    result["score"] = min(float(result.get("score") or 0.0), 0.49)
                    failed = [
                        f"{c.get('type')}: {c.get('detail')}"
                        for c in checks if not c.get("passed")
                    ]
                    result["judge_reasoning"] = (
                        (result.get("judge_reasoning") or "")
                        + " Code evaluator failed (" + "; ".join(failed) + ")."
                    ).strip()
            traj = result.get("trajectory") or {}
            if (tc.get("expected_tools") or tc.get("forbidden_tools")) and not traj.get("passed", True):
                # Right answer, wrong path is still a failure.
                result["passed"] = False
                result["score"] = min(float(result.get("score") or 0.0), 0.49)
                bits = []
                if traj.get("missing_tools"):
                    bits.append("missing tools: " + ", ".join(traj["missing_tools"]))
                if traj.get("forbidden_tools_used"):
                    bits.append("forbidden tools used: " + ", ".join(traj["forbidden_tools_used"]))
                result["judge_reasoning"] = (
                    (result.get("judge_reasoning") or "") + " Trajectory failed (" + "; ".join(bits) + ")."
                ).strip()
        except Exception as exc:
            result["judge_reasoning"] = f"Execution failed: {exc}"
            result["score"] = 0.0
            result["passed"] = False
        results.append(result)

    run["results"] = results
    run["status"] = "completed"
    run["completed_at"] = now_iso()
    run["summary"] = _build_summary(results, _eval_spend(db, run_id), int(run.get("repeat_k") or 1))
    db.set(EVAL_RUNS, run_id, run)
    if eval_run_row is not None:
        # Finish the eval run's own row: its children are the case
        # runs (agent cases link at creation, bare-model and judge
        # runs link below), so its child totals are the eval spend
        # and its telemetry event carries the run's cost.
        try:
            child_ids: list[str] = []
            page = 1
            while True:
                children, _ = await run_store.list_runs(
                    db, parent_run_id=str(run["id"]), page=page, page_size=100,
                )
                if not children:
                    break
                child_ids.extend(str(c["id"]) for c in children)
                if len(children) < 100:
                    break
                page += 1
            eval_run_row["child_run_ids"] = child_ids
            run_store.refresh_child_usage(db, eval_run_row)
            summary = run["summary"]
            run_store.finish_run(
                db, eval_run_row, "completed",
                output=f"Eval {suite.get('name') or ''}: {summary['passed']}/{summary['total']} passed",
            )
            from app.services import agent_runtime

            await agent_runtime._record_run_telemetry(
                db, eval_run_row,
                {"id": "eval", "name": "eval", "workspace_id": run.get("workspace_id")},
                "completed", None,
            )
        except Exception:
            pass
    return run


async def _case_cost_usd(db: AnyDB, agent_run_id: str | None) -> float:
    """Cost of one executed case from its run row, 0 when unknown."""
    if not agent_run_id:
        return 0.0
    try:
        from app.services import run_store

        row = await run_store.get_run(db, str(agent_run_id))
    except Exception:
        return 0.0
    if row is None:
        return 0.0
    return round(
        float(row.get("cost_usd") or 0.0)
        + float(row.get("child_cost_usd") or 0.0),
        8,
    )


async def _execute_case(db: AnyDB, run: dict, tc: dict) -> tuple[str, str | None, list[str]]:
    """Run one test case through the run's agent or model; return (output, run id).

    T7 (G16): the case runs on the runs API, not on a legacy execution
    row. The case run is one ``agent_runs`` row whose ``parent_run_id``
    is this eval run and whose ledger rows carry ``eval_run_id``, so
    the eval spend separates from user spend and the trace, telemetry
    and dashboard all read the same row.
    """
    from app.schemas.mcp import ChatCompletionRequest, ChatMessage
    from app.services import agent_runtime, agent_service, mcp_service

    agent_id = run.get("agent_id")
    if agent_id:
        agent = await agent_service.get_agent_by_id(db, agent_id)
        if agent is None:
            raise RuntimeError("Agent not found")
        if run.get("prompt_label"):
            # Prompt experiment arm (#539): same agent, prompt bound
            # to the arm label for this run only. The stored agent
            # row is never rewritten by an experiment.
            agent = {
                **agent,
                "prompt_id": run.get("prompt_id") or agent.get("prompt_id"),
                "prompt_label": run.get("prompt_label"),
            }
        result = await agent_runtime.run_agent(
            db, agent, tc.get("input", ""),
            parent_run_id=str(run["id"]),
            eval_run_id=str(run["id"]),
            # Trials must be independent: no memory written by one
            # trial may leak into the next, or pass^k is fake.
            store_memory=False,
        )
        if result.get("status") != "completed":
            raise RuntimeError(result.get("error") or "Agent execution failed")
        tools = [
            str(c.get("tool"))
            for c in (result.get("tool_calls") or [])
            if c.get("tool") and c.get("ok")
        ]
        return str(result.get("output") or ""), result.get("run_id"), tools

    response = await mcp_service.route_chat_completion(
        db,
        ChatCompletionRequest(
            model=run.get("model_name") or deployment.resolve_default_model(db),
            messages=[ChatMessage(role="user", content=tc.get("input", ""))],
        ),
        workspace_id=run.get("workspace_id"),
        eval_run_id=str(run["id"]),
    )
    content = response.choices[0]["message"]["content"] if response.choices else ""
    gateway_run_id = getattr(response, "run_id", None)
    if gateway_run_id:
        # The bare-model case ran on a gateway run row: link it under
        # this eval run so the eval trace lists it with the agent
        # cases, and the result keeps its run id for the trace link.
        try:
            from app.services import run_store

            gateway_run = await run_store.get_run(db, str(gateway_run_id))
            if gateway_run is not None:
                gateway_run["parent_run_id"] = str(run["id"])
                gateway_run["eval_run_id"] = str(run["id"])
                run_store.save_run(db, gateway_run)
        except Exception:
            pass
    return content, gateway_run_id, []


async def _judge_case(db: AnyDB, run: dict, tc: dict, actual: str) -> dict:
    """Score an output with an LLM judge, falling back to heuristics."""
    try:
        verdict = await _llm_judge(
            db, run.get("workspace_id"), run.get("model_name") or deployment.resolve_default_model(db), tc, actual,
            eval_run_id=str(run.get("id") or "") if run.get("id") else None,
        )
        if verdict:
            return verdict
    except Exception:
        pass
    return _heuristic_judge(tc, actual)


async def _llm_judge(
    db: AnyDB,
    workspace_id: str | None,
    model_name: str,
    tc: dict,
    actual: str,
    eval_run_id: str | None = None,
) -> dict | None:
    """Ask the LLM to score a case; returns None if the verdict can't be parsed."""
    from app.schemas.mcp import ChatCompletionRequest, ChatMessage
    from app.services import mcp_service

    prompt = _JUDGE_PROMPT.format(
        input_text=tc.get("input", ""),
        expected=(tc.get("expected_output") or "(none)").strip(),
        criteria=(tc.get("criteria") or "(none)").strip(),
        actual=actual[:8000],
    )
    response = await mcp_service.route_chat_completion(
        db,
        ChatCompletionRequest(model=model_name, messages=[ChatMessage(role="user", content=prompt)]),
        workspace_id=workspace_id,
        eval_run_id=eval_run_id,
    )
    content = response.choices[0]["message"]["content"] if response.choices else ""
    judge_run_id = getattr(response, "run_id", None)
    if judge_run_id and eval_run_id:
        # The judge call ran on a gateway run row: link it under the
        # eval run so the eval trace lists it, and keep its id on the
        # verdict so the result links to the judge's trace.
        try:
            from app.services import run_store

            judge_run = await run_store.get_run(db, str(judge_run_id))
            if judge_run is not None:
                judge_run["parent_run_id"] = str(eval_run_id)
                judge_run["eval_run_id"] = str(eval_run_id)
                run_store.save_run(db, judge_run)
        except Exception:
            pass
    parsed = _parse_judge_json(content)
    if parsed is None:
        return None
    score = max(0.0, min(1.0, float(parsed.get("score", 0.0))))
    return {
        "score": score,
        "passed": bool(parsed.get("passed", score >= 0.7)),
        "judge_reasoning": str(parsed.get("reasoning") or "")[:1000],
        "judge_run_id": judge_run_id,
    }


def _parse_judge_json(content: str) -> dict | None:
    """Extract the JSON object from a judge response, tolerating prose."""
    if not content:
        return None
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(content[start : end + 1])
    except ValueError:
        return None
    if not isinstance(data, dict) or "score" not in data:
        return None
    return data


def _heuristic_judge(tc: dict, actual: str) -> dict:
    """Deterministic fallback when no LLM judge is reachable."""
    actual_norm = (actual or "").strip().lower()
    expected = (tc.get("expected_output") or "").strip().lower()
    if expected and actual_norm:
        score = 1.0 if expected in actual_norm else round(
            difflib.SequenceMatcher(None, expected, actual_norm).ratio(), 3
        )
    else:
        score = 1.0 if actual_norm else 0.0
    return {
        "score": score,
        "passed": score >= 0.7,
        "judge_reasoning": "Heuristic score (LLM judge unavailable)",
    }


def _is_all_providers_error(content: str) -> bool:
    """Detect the MCP gateway's 'all providers unavailable' sentinel."""
    return bool(content) and content.startswith("\u26a0\ufe0f All providers unavailable")


def detect_regression(
    db: AnyDB,
    workspace_id: str,
    suite_id: str,
    current_run_id: str,
    threshold: float = 0.1,
) -> dict:
    """Compare current run against previous runs to detect regressions."""
    runs = list_eval_runs(db, workspace_id, suite_id)
    completed = [r for r in runs if r.get("status") == "completed" and r["id"] != current_run_id]
    
    if not completed:
        return {"regression_detected": False, "message": "No previous runs to compare against"}
    
    current = db.get(EVAL_RUNS, current_run_id)
    if not current or current.get("status") != "completed":
        return {"regression_detected": False, "message": "Current run not completed yet"}
    
    current_summary = current.get("summary") or {}
    previous_summary = completed[0].get("summary") or {}
    
    current_rate = current_summary.get("pass_rate", 0)
    previous_rate = previous_summary.get("pass_rate", 0)
    
    regression = previous_rate - current_rate > threshold * 100
    
    return {
        "regression_detected": regression,
        "current_pass_rate": current_rate,
        "previous_pass_rate": previous_rate,
        "threshold": threshold * 100,
        "message": f"Pass rate dropped from {previous_rate}% to {current_rate}%" if regression else "No regression detected",
    }


def eval_gate_for_agent(db: AnyDB, workspace_id: str, agent_id: str) -> dict:
    """Publish gate verdict from saved eval runs for one agent.

    No completed eval run for the agent means no gate: publish
    proceeds with a visible no-evals warning, never a fake green.
    With runs, the latest completed run is compared with the one
    before it on the same agent: a pass-rate drop over 10 points
    blocks, a smaller drop or any failed case warns. A single run
    with failed cases warns but does not block, there is no
    baseline to call it a regression yet.
    """
    runs = [
        r for r in db.query(EVAL_RUNS, "workspace_id", workspace_id)
        if str(r.get("agent_id") or "") == str(agent_id)
        and r.get("status") == "completed"
    ]
    runs.sort(key=lambda r: r.get("completed_at") or r.get("created_at") or "", reverse=True)
    if not runs:
        return {
            "status": "no_evals",
            "reason": "No saved eval runs for this agent yet. "
                      "Publish is not gated.",
            "latest_pass_rate": None,
            "previous_pass_rate": None,
            "failed_cases": [],
            "eval_run_id": None,
        }
    latest = runs[0]
    latest_summary = latest.get("summary") or {}
    latest_rate = latest_summary.get("pass_rate")
    failed = [
        str(r.get("input") or r.get("test_case_id") or "case")[:120]
        for r in (latest.get("results") or [])
        if not r.get("passed")
    ]
    previous_rate = None
    if len(runs) > 1:
        previous_rate = (runs[1].get("summary") or {}).get("pass_rate")
    if (
        latest_rate is not None and previous_rate is not None
        and previous_rate - latest_rate > 10
    ):
        return {
            "status": "blocked",
            "reason": f"Eval pass rate dropped from {previous_rate}% "
                      f"to {latest_rate}% on the latest run.",
            "latest_pass_rate": latest_rate,
            "previous_pass_rate": previous_rate,
            "failed_cases": failed,
            "eval_run_id": str(latest["id"]),
        }
    if failed or (
        latest_rate is not None and previous_rate is not None
        and latest_rate < previous_rate
    ):
        return {
            "status": "warning",
            "reason": "Latest eval run has failed cases. "
                      "Review before publishing.",
            "latest_pass_rate": latest_rate,
            "previous_pass_rate": previous_rate,
            "failed_cases": failed,
            "eval_run_id": str(latest["id"]),
        }
    return {
        "status": "passed",
        "reason": "Latest eval run passed with no regression.",
        "latest_pass_rate": latest_rate,
        "previous_pass_rate": previous_rate,
        "failed_cases": [],
        "eval_run_id": str(latest["id"]),
    }
