"""Trash: list, restore and permanently delete soft-deleted rows.

Agents, workflows, prompts and tools already soft-delete by stamping
``deleted_at``; until now nothing could bring them back or finish the
job. This service is the one place that reads those rows back. It is
workspace-scoped by construction: every lookup filters on the
workspace id, so a row from another workspace is a 404, never a leak.
Global rows (workspace-less prompts and tools) are not listed here;
only a superuser can delete those and they stay out of workspace trash.

Retention is honest and simple: there is no auto-purge. A trashed row
stays until an admin restores it, permanently deletes it, or the
workspace or account is deleted. The UI says exactly that.
"""

from app.core.collections import AGENTS, PROMPTS, PROMPT_VERSIONS, TOOLS, WORKFLOWS
from app.core.db import AnyDB, now_iso

# type -> collection. The type names are the API contract.
TRASH_TYPES = {
    "agent": AGENTS,
    "workflow": WORKFLOWS,
    "prompt": PROMPTS,
    "tool": TOOLS,
}


class TrashError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _summary(item_type: str, row: dict) -> dict:
    """The trash list shape: names and dates only, never content or
    secrets (a deleted tool row still carries its auth config)."""
    return {
        "id": str(row["id"]),
        "type": item_type,
        "name": row.get("name") or row.get("slug") or "Untitled",
        "deleted_at": row.get("deleted_at"),
        "created_at": row.get("created_at"),
    }


def _find(db: AnyDB, workspace_id: str, item_type: str, item_id: str) -> dict:
    collection = TRASH_TYPES.get(item_type)
    if collection is None:
        raise TrashError("Unknown trash item type", 404)
    row = db.get(collection, str(item_id))
    if (
        row is None
        or not row.get("deleted_at")
        or str(row.get("workspace_id") or "") != str(workspace_id)
    ):
        raise TrashError("Trash item not found", 404)
    return row


def list_trash(db: AnyDB, workspace_id: str) -> list[dict]:
    items: list[dict] = []
    for item_type, collection in TRASH_TYPES.items():
        for row in db.query(collection, "workspace_id", str(workspace_id)):
            if row.get("deleted_at"):
                items.append(_summary(item_type, row))
    items.sort(key=lambda i: i.get("deleted_at") or "", reverse=True)
    return items


def restore_item(db: AnyDB, workspace_id: str, item_type: str, item_id: str) -> dict:
    row = _find(db, workspace_id, item_type, item_id)
    collection = TRASH_TYPES[item_type]

    # Prompts and tools are addressed by slug inside a workspace. If a
    # live row took the slug while this one sat in trash, restoring
    # would create two live rows with one slug, so refuse plainly.
    if item_type in ("prompt", "tool") and row.get("slug"):
        for other in db.query(collection, "workspace_id", str(workspace_id)):
            if (
                str(other["id"]) != str(row["id"])
                and not other.get("deleted_at")
                and other.get("slug") == row.get("slug")
            ):
                raise TrashError(
                    f"A live {item_type} already uses the slug "
                    f"'{row['slug']}'. Rename or delete it first.",
                    409,
                )

    row["deleted_at"] = None
    row["updated_at"] = now_iso()
    if item_type == "agent":
        # Back as a draft, unpublished: delete unpublished it and
        # dropped the gallery snapshots, restore must not silently
        # put it back in public or back to running.
        row["status"] = "draft"
        row["published"] = False
        row["published_at"] = None
    elif item_type == "workflow":
        # Draft, not active: schedules and triggers stay off until a
        # person turns the workflow back on.
        row["status"] = "draft"
    elif item_type == "tool":
        row["is_active"] = True
        # Note: delete pruned the tool from agent bindings. Restore
        # brings the tool back, not the bindings; the UI says so.
    db.set(collection, row["id"], row)
    return _summary(item_type, row)


def purge_item(db: AnyDB, workspace_id: str, item_type: str, item_id: str) -> dict:
    row = _find(db, workspace_id, item_type, item_id)
    summary = _summary(item_type, row)
    if item_type == "prompt":
        for version in db.query(PROMPT_VERSIONS, "prompt_id", str(row["id"])):
            db.delete(PROMPT_VERSIONS, str(version["id"]))
    db.delete(TRASH_TYPES[item_type], str(row["id"]))
    return summary
