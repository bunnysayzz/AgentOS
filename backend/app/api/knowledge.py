"""Workspace knowledge routes: parse preview, ingest, cited search.

Reading documents and searching is Member+ on a real workspace
(knowledge can hold private material). The one exception is the
public demo workspace: its documents are seeded preset content, so
guests may read and search them there, exactly like agents and
workflows. allow_demo_read only ever grants a guest on the is_demo
workspace; a guest on any other workspace still gets 403 and a
signed-in caller still gets 404 on the demo. Parse preview, ingest
and delete stay Member+ everywhere; the delete propagates to chunks
immediately.
"""

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status

from app.api.deps import get_current_active_user
from app.api.workspaces import workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import UserRow, WorkspaceRow
from app.services import knowledge_service

router = APIRouter(
    prefix="/workspaces/{workspace_id}/knowledge",
    tags=["Knowledge"],
)


def _raise(exc: knowledge_service.KnowledgeError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.message)


@router.get("/documents")
@router.get("/documents/")
async def list_documents(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
):
    """Documents in this workspace, newest first (Member+, guest on demo)."""
    return {"documents": knowledge_service.list_documents(db, str(workspace.id))}


@router.post("/parse-preview")
async def parse_preview(
    body: dict = Body(...),
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
):
    """Parse and chunk without storing anything (Member+).

    The preview runs the exact parser ingest runs, so the chunks
    shown are the chunks that will be stored.
    """
    try:
        return knowledge_service.parse_preview(
            str(body.get("name") or ""), body.get("content") or ""
        )
    except knowledge_service.KnowledgeError as exc:
        raise _raise(exc) from None


@router.post("/documents", status_code=status.HTTP_201_CREATED)
async def ingest_document(
    body: dict = Body(...),
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
):
    """Ingest a text document as cited chunks (Member+)."""
    try:
        return knowledge_service.ingest(
            db,
            str(workspace.id),
            str(body.get("name") or ""),
            body.get("content") or "",
            user_id=str(current_user.id),
        )
    except knowledge_service.KnowledgeError as exc:
        raise _raise(exc) from None


@router.get("/documents/{document_id}/chunks")
async def document_chunks(
    document_id: str,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
):
    """The stored chunks of one document, in order (Member+, guest on demo)."""
    doc = knowledge_service.get_document(db, str(workspace.id), document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return {
        "document": doc,
        "chunks": knowledge_service.document_chunks(
            db, str(workspace.id), document_id
        ),
    }


@router.delete("/documents/{document_id}")
async def delete_document(
    document_id: str,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    """Delete a document and its chunks at once (Member+)."""
    if not knowledge_service.delete_document(db, str(workspace.id), document_id):
        raise HTTPException(status_code=404, detail="Document not found")
    return {"deleted": True, "document_id": document_id}


@router.get("/search")
async def search_knowledge(
    q: str = Query(..., min_length=1),
    limit: int = Query(5, ge=1, le=20),
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
):
    """Keyword search returning numbered citations (Member+, guest on demo).

    No match returns an empty citation list and sufficient=false,
    never a fabricated source.
    """
    try:
        return knowledge_service.search(db, str(workspace.id), q, limit=limit)
    except knowledge_service.KnowledgeError as exc:
        raise _raise(exc) from None
