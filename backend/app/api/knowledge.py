"""Workspace knowledge routes: parse preview, ingest, cited search.

Search is keyword-only until a workspace admin opts in to
embeddings (PUT /embeddings/config, reusing an existing provider
key); then ingest embeds chunks and search merges semantic
similarity with the keyword score. Citations stay numbered real
chunks either way.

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

import asyncio

from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    HTTPException,
    Query,
    UploadFile,
    status,
)

from app.api.deps import get_current_active_user
from app.api.workspaces import workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import UserRow, WorkspaceRow
from app.services import embedding_service, knowledge_service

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
        return await asyncio.to_thread(
            knowledge_service.ingest,
            db,
            str(workspace.id),
            str(body.get("name") or ""),
            body.get("content") or "",
            user_id=str(current_user.id),
        )
    except knowledge_service.KnowledgeError as exc:
        raise _raise(exc) from None


async def _read_pdf_upload(file: UploadFile) -> tuple[str, bytes]:
    # Read one byte past the cap so an oversized upload is refused
    # by the service with a clear message, not truncated silently.
    data = await file.read(knowledge_service.MAX_PDF_BYTES + 1)
    return (file.filename or "document.pdf"), data


@router.post("/parse-preview/pdf")
async def parse_preview_pdf(
    file: UploadFile = File(...),
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
):
    """Parse a PDF and chunk it without storing anything (Member+).

    Same extractor ingest runs, so previewed chunks (with page
    numbers) are the chunks that will be stored. Scanned PDFs with
    no text layer are refused: there is no OCR here.
    """
    name, data = await _read_pdf_upload(file)
    try:
        return await asyncio.to_thread(
            knowledge_service.parse_preview_pdf, name, data
        )
    except knowledge_service.KnowledgeError as exc:
        raise _raise(exc) from None


@router.post("/documents/pdf", status_code=status.HTTP_201_CREATED)
async def ingest_pdf_document(
    file: UploadFile = File(...),
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
):
    """Ingest a PDF as page-numbered cited chunks (Member+)."""
    name, data = await _read_pdf_upload(file)
    try:
        return await asyncio.to_thread(
            knowledge_service.ingest_pdf,
            db,
            str(workspace.id),
            name,
            data,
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
    """Search returning numbered citations (Member+, guest on demo).

    Keyword scoring, merged with semantic similarity when the
    workspace opted in to embeddings. No match returns an empty
    citation list and sufficient=false, never a fabricated source.
    """
    try:
        return await asyncio.to_thread(
            knowledge_service.search, db, str(workspace.id), q, limit=limit
        )
    except knowledge_service.KnowledgeError as exc:
        raise _raise(exc) from None


@router.get("/embeddings/status")
async def embedding_status(
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    """Embedding opt-in state and chunk coverage (Member+)."""
    return embedding_service.embedding_status(db, str(workspace.id))


@router.put("/embeddings/config")
async def set_embedding_config(
    body: dict = Body(...),
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.ADMIN)
    ),
    db: AnyDB = Depends(get_db),
):
    """Opt in to semantic search, or clear it with an empty body (Admin+).

    The provider must already have a stored API key; embeddings
    reuse that key and base URL. Choosing a provider/model spends
    that provider's quota on ingest and search, so it is Admin+,
    same as provider keys themselves.
    """
    try:
        return embedding_service.set_embedding_config(
            db,
            str(workspace.id),
            body.get("provider"),
            body.get("model"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/embeddings/reindex")
async def reindex_embeddings(
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    """Embed chunks missing a vector for the current model (Member+)."""
    try:
        return await asyncio.to_thread(
            knowledge_service.reindex, db, str(workspace.id)
        )
    except knowledge_service.KnowledgeError as exc:
        raise _raise(exc) from None
