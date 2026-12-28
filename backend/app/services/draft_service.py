"""Draft / publish review for agents, workflows and prompts.

Editing a live agent or workflow used to change what the next run
does, instantly, with no review step. A draft is a separate set of
field values stored on the row itself (``draft``), so live runs,
triggers, the API and the gallery keep reading the published fields
and never see it. Publishing applies the draft through the same
update service a direct edit uses, so every validation a direct
edit gets (secret refs in instructions, DAG checks, cron checks,
prompt binding checks) still runs at publish time. Discarding just
drops the draft.

Prompts already version their content: a prompt draft holds new
content plus metadata, and publishing it creates the next prompt
version. Until then the current version is what agents run.

The review diff is semantic, field by field, with long text shown
as changed lines. It is computed from the stored draft against the
live row, never from what the client claims changed.
"""

from __future__ import annotations

import difflib
import json

from app.core.collections import AGENTS, PROMPTS, WORKFLOWS
from app.core.db import AnyDB, now_iso

# Fields a draft may carry, per kind. Anything else is refused at
# save time so a draft can never smuggle a status, workspace or
# ownership change into publish.
DRAFT_FIELDS: dict[str, tuple[str, ...]] = {
    "agent": (
        "name", "description", "system_prompt", "prompt_id",
        "prompt_version", "model_provider", "model_name",
        "temperature", "max_tokens", "config", "tool_ids",
        "save_output_as_artifact",
    ),
    "workflow": (
        "name", "description", "dag_definition", "trigger_type",
        "trigger_config", "schedule_cron", "schedule_timezone",
        "timeout_seconds",
    ),
    "prompt": ("name", "description", "tags", "content", "commit_message"),
}

COLLECTIONS = {"agent": AGENTS, "workflow": WORKFLOWS, "prompt": PROMPTS}

MAX_DRAFT_BYTES = 512_000


class DraftError(Exception):
    def __init__(self, message: str, status_code: int = 400, gate: dict | None = None):
        self.message = message
        self.status_code = status_code
        self.gate = gate
        super().__init__(self.message)


def _live_fields(kind: str, row: dict, prompt_content: str | None = None) -> dict:
    fields = {}
    for field in DRAFT_FIELDS[kind]:
        if kind == "prompt" and field == "content":
            fields[field] = prompt_content or ""
        elif kind == "prompt" and field == "commit_message":
            continue
        else:
            fields[field] = row.get(field)
    return fields


def _clean_fields(kind: str, fields: dict) -> dict:
    if not isinstance(fields, dict) or not fields:
        raise DraftError("Draft needs at least one field")
    unknown = sorted(set(fields) - set(DRAFT_FIELDS[kind]))
    if unknown:
        raise DraftError(
            f"These fields cannot be drafted for a {kind}: {', '.join(unknown)}"
        )
    try:
        size = len(json.dumps(fields, default=str).encode())
    except (TypeError, ValueError):
        raise DraftError("Draft fields must be JSON values") from None
    if size > MAX_DRAFT_BYTES:
        raise DraftError("Draft is too large (512 KB max)", status_code=413)
    if "name" in fields and not str(fields.get("name") or "").strip():
        raise DraftError("Name cannot be empty")
    if kind == "agent" and fields.get("system_prompt"):
        # Same rule as a direct edit, checked at save so a draft
        # cannot sit on a secret ref until publish day.
        from app.services import secret_service

        if secret_service.find_secret_refs(str(fields["system_prompt"])):
            raise DraftError(
                "Secret references cannot go in agent instructions: "
                "they would be sent to the model."
            )
    # Round-trip through JSON so the stored draft is exactly what a
    # later publish will apply, on every store backend.
    return json.loads(json.dumps(fields))


def save_draft(
    db: AnyDB, kind: str, row: dict, fields: dict, *, user_id: str | None,
    merge: bool = False,
) -> dict:
    """Store the draft on the row. Live fields untouched.

    With ``merge`` the given fields are layered onto the existing
    draft instead of replacing it, so the canvas can save just the
    DAG without wiping a name/trigger draft started elsewhere (and
    vice versa). The base version stays the version the draft was
    started from, so a live change mid-draft still reads as stale.
    """
    existing = row.get("draft") or {}
    if merge and existing.get("fields"):
        fields = {**existing["fields"], **fields}
    clean = _clean_fields(kind, fields)
    row["draft"] = {
        "fields": clean,
        "base_version": existing.get("base_version")
        or row.get("version") or row.get("current_version") or 1,
        "updated_by": str(user_id) if user_id else None,
        "updated_at": now_iso(),
        "created_at": existing.get("created_at") or now_iso(),
    }
    db.set(COLLECTIONS[kind], str(row["id"]), row)
    return row["draft"]


def discard_draft(db: AnyDB, kind: str, row: dict) -> bool:
    if not row.get("draft"):
        return False
    row["draft"] = None
    db.set(COLLECTIONS[kind], str(row["id"]), row)
    return True


def _short(value: object, limit: int = 2000) -> object:
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + f"\n... ({len(value) - limit} more chars)"
    return value


def _dag_diff(before: object, after: object) -> dict:
    """Node/edge level summary of a DAG change for the review screen.

    Whole-DAG JSON before/after is unreadable on a real canvas, so
    the review names what was added, removed or edited instead.
    Position-only moves count as changed (they publish too) but are
    flagged so a tidy-up does not read like a logic change.
    """
    def nodes_of(dag: object) -> dict[str, dict]:
        if not isinstance(dag, dict):
            return {}
        return {
            str(n.get("id")): n
            for n in dag.get("nodes") or []
            if isinstance(n, dict) and n.get("id") is not None
        }

    def edges_of(dag: object) -> set[str]:
        if not isinstance(dag, dict):
            return set()
        out = set()
        for e in dag.get("edges") or []:
            if isinstance(e, dict) and e.get("source") and e.get("target"):
                label = f"{e['source']} -> {e['target']}"
                if e.get("sourceHandle"):
                    label += f" ({e['sourceHandle']})"
                out.add(label)
        return out

    def label(node: dict) -> dict:
        return {
            "id": str(node.get("id")),
            "name": node.get("name") or str(node.get("id")),
            "type": node.get("type"),
        }

    before_nodes, after_nodes = nodes_of(before), nodes_of(after)
    changed = []
    for node_id in sorted(set(before_nodes) & set(after_nodes)):
        old, new = before_nodes[node_id], after_nodes[node_id]
        if json.dumps(old, sort_keys=True, default=str) == json.dumps(
            new, sort_keys=True, default=str
        ):
            continue
        rest_old = {k: v for k, v in old.items() if k != "position"}
        rest_new = {k: v for k, v in new.items() if k != "position"}
        entry = label(new)
        entry["position_only"] = json.dumps(
            rest_old, sort_keys=True, default=str
        ) == json.dumps(rest_new, sort_keys=True, default=str)
        changed.append(entry)
    before_edges, after_edges = edges_of(before), edges_of(after)
    extra_before = {
        k: v for k, v in (before or {}).items() if k not in ("nodes", "edges")
    } if isinstance(before, dict) else {}
    extra_after = {
        k: v for k, v in (after or {}).items() if k not in ("nodes", "edges")
    } if isinstance(after, dict) else {}
    return {
        "nodes_added": [label(after_nodes[i]) for i in sorted(set(after_nodes) - set(before_nodes))],
        "nodes_removed": [label(before_nodes[i]) for i in sorted(set(before_nodes) - set(after_nodes))],
        "nodes_changed": changed,
        "edges_added": sorted(after_edges - before_edges),
        "edges_removed": sorted(before_edges - after_edges),
        "settings_changed": json.dumps(extra_before, sort_keys=True, default=str)
        != json.dumps(extra_after, sort_keys=True, default=str),
    }


def diff_fields(kind: str, live: dict, draft_fields: dict) -> list[dict]:
    """Semantic diff: one entry per changed field.

    Long text gets a unified line diff (capped), structured values
    are compared as JSON so a reordered dict is not a change.
    """
    changes = []
    for field in DRAFT_FIELDS[kind]:
        if field not in draft_fields or field == "commit_message":
            continue
        before = live.get(field)
        after = draft_fields[field]
        if json.dumps(before, sort_keys=True, default=str) == json.dumps(
            after, sort_keys=True, default=str
        ):
            continue
        if field == "dag_definition":
            # Summary counts plus the node/edge diff, not the whole
            # DAG twice: the review screen renders dag_diff.
            def _counts(dag: object) -> dict:
                dag = dag if isinstance(dag, dict) else {}
                return {
                    "nodes": len(dag.get("nodes") or []),
                    "edges": len(dag.get("edges") or []),
                }

            entry = {
                "field": field,
                "before": _counts(before),
                "after": _counts(after),
                "dag_diff": _dag_diff(before, after),
            }
            changes.append(entry)
            continue
        entry = {
            "field": field,
            "before": _short(before),
            "after": _short(after),
        }
        if isinstance(before, str) and isinstance(after, str) and (
            "\n" in before or "\n" in after
        ):
            lines = list(
                difflib.unified_diff(
                    before.splitlines(), after.splitlines(),
                    fromfile="live", tofile="draft", lineterm="",
                )
            )
            entry["line_diff"] = lines[:200]
            if len(lines) > 200:
                entry["line_diff"].append(f"... ({len(lines) - 200} more lines)")
        changes.append(entry)
    return changes


async def review(db: AnyDB, kind: str, row: dict) -> dict:
    """The review payload: draft, live values, and the diff."""
    draft = row.get("draft") or None
    prompt_content = None
    if kind == "prompt":
        from app.services import prompt_service

        current = await prompt_service.get_current_version(db, row)
        prompt_content = current.get("content") if current else ""
    live = _live_fields(kind, row, prompt_content)
    changes = diff_fields(kind, live, (draft or {}).get("fields") or {})
    eval_gate = None
    if kind == "agent":
        from app.services import eval_service

        eval_gate = eval_service.eval_gate_for_agent(
            db, str(row.get("workspace_id") or ""), str(row["id"])
        )
    return {
        "eval_gate": eval_gate,
        "kind": kind,
        "id": str(row["id"]),
        "has_draft": draft is not None,
        "draft": draft,
        "live": live,
        "changes": changes,
        "live_version": row.get("version") or row.get("current_version") or 1,
        "stale_base": bool(
            draft
            and draft.get("base_version") is not None
            and int(draft["base_version"])
            != int(row.get("version") or row.get("current_version") or 1)
        ),
    }


async def publish(db: AnyDB, kind: str, row: dict, *, user_id: str | None, override_reason: str | None = None) -> dict:
    """Apply the draft to the live row through the normal update path.

    The draft is cleared only after the update succeeds, so a
    validation failure at publish leaves the draft in place to fix.
    A draft based on an older live version still publishes (the
    review screen flags it as stale first); silently refusing would
    strand work, and the diff the reviewer saw was against current
    live values either way.
    """
    draft = row.get("draft") or None
    if not draft or not draft.get("fields"):
        raise DraftError("There is no draft to publish", status_code=404)
    fields = _clean_fields(kind, dict(draft["fields"]))

    # Eval publish gate (agents): a clear regression on saved evals
    # blocks publish. Override needs a typed reason and lands in
    # the audit log, so shipping past a red gate is a recorded
    # decision, not a silent click. No evals never blocks.
    gate = None
    if kind == "agent":
        from app.services import eval_service

        gate = eval_service.eval_gate_for_agent(
            db, str(row.get("workspace_id") or ""), str(row["id"])
        )
        if gate["status"] == "blocked" and not str(override_reason or "").strip():
            raise DraftError(
                "Eval gate blocked publish: " + gate["reason"]
                + " Fix the regression or publish with an override reason.",
                status_code=409, gate=gate,
            )

    if kind == "agent":
        from app.schemas.agent import AgentUpdate
        from app.services import agent_service

        try:
            updated = await agent_service.update_agent(
                db, row, AgentUpdate(**fields)
            )
        except agent_service.AgentError as exc:
            raise DraftError(exc.message, status_code=exc.status_code) from None
        except Exception as exc:  # pydantic validation of draft values
            raise DraftError(f"Draft is not valid: {exc}") from None
    elif kind == "workflow":
        from app.schemas.workflow import WorkflowUpdate
        from app.services import workflow_service

        try:
            updated = await workflow_service.update_workflow(
                db, row, WorkflowUpdate(**fields)
            )
        except workflow_service.WorkflowError as exc:
            raise DraftError(
                exc.message, status_code=getattr(exc, "status_code", 400)
            ) from None
        except Exception as exc:
            raise DraftError(f"Draft is not valid: {exc}") from None
    else:  # prompt
        from app.schemas.prompt import PromptUpdate, PromptVersionCreate
        from app.services import prompt_service

        meta = {k: v for k, v in fields.items() if k in ("name", "description", "tags")}
        if meta:
            try:
                row = await prompt_service.update_prompt(
                    db, row, PromptUpdate(**meta)
                )
            except Exception as exc:
                raise DraftError(f"Draft is not valid: {exc}") from None
        if "content" in fields:
            await prompt_service.create_version(
                db,
                row,
                PromptVersionCreate(
                    content=str(fields["content"] or ""),
                    commit_message=fields.get("commit_message")
                    or "Published from draft",
                ),
            )
        updated = row

    if kind == "workflow" and str(updated.get("status") or "") == "draft":
        # Publishing is what makes a workflow live (#488): create
        # writes status draft and there is no separate activate
        # control, so a published draft stayed draft forever and
        # triggers/manual runs refused it. Paused/archived rows keep
        # their status; only a draft goes active on publish.
        updated["status"] = "active"
    updated["draft"] = None
    if gate is not None:
        updated["last_eval_gate"] = gate
        if gate["status"] == "blocked":
            updated["eval_gate_override"] = {
                "reason": str(override_reason).strip(),
                "by": str(user_id) if user_id else None,
                "at": now_iso(),
                "eval_run_id": gate.get("eval_run_id"),
            }
            from app.services import audit_service

            audit_service.record_security_event(
                db, "eval_gate_override",
                user_id=user_id,
                workspace_id=str(row.get("workspace_id") or "") or None,
                resource_type="agent", resource_id=str(row["id"]),
                details={
                    "reason": str(override_reason).strip(),
                    "latest_pass_rate": gate.get("latest_pass_rate"),
                    "previous_pass_rate": gate.get("previous_pass_rate"),
                    "eval_run_id": gate.get("eval_run_id"),
                },
            )
    updated["draft_published_at"] = now_iso()
    updated["draft_published_by"] = str(user_id) if user_id else None
    db.set(COLLECTIONS[kind], str(updated["id"]), updated)
    return updated
