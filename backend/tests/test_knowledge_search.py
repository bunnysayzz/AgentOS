"""Keyword search indexes document names, not just chunk text (#425)."""

from app.services import knowledge_service


async def test_search_matches_document_name_terms(db_session):
    knowledge_service.ingest(
        db_session, "ws-1", "refund-policy.md",
        "Money goes back within 14 days of approval, no questions asked.",
        user_id="u1", resolve_embeddings=False,
    )
    knowledge_service.ingest(
        db_session, "ws-1", "shipping.md",
        "Orders leave the warehouse in two business days by courier.",
        user_id="u1", resolve_embeddings=False,
    )

    # "refund" appears only in the document name, never in chunk text.
    found = knowledge_service.search(
        db_session, "ws-1", "refund", resolve_embeddings=False
    )
    assert found["sufficient"] is True
    assert found["citations"][0]["document_name"] == "refund-policy.md"

    # Hyphenated name parts are separate terms too.
    found = knowledge_service.search(
        db_session, "ws-1", "policy", resolve_embeddings=False
    )
    assert found["citations"][0]["document_name"] == "refund-policy.md"

    # A term in neither text nor name still misses honestly.
    missed = knowledge_service.search(
        db_session, "ws-1", "warranty", resolve_embeddings=False
    )
    assert missed["citations"] == []
    assert missed["sufficient"] is False


async def test_document_name_match_outranks_plain_text_mention(db_session):
    knowledge_service.ingest(
        db_session, "ws-1", "notes.md",
        "The refund window came up once in passing during standup today.",
        user_id="u1", resolve_embeddings=False,
    )
    knowledge_service.ingest(
        db_session, "ws-1", "refund-guide.md",
        "Money goes back within 14 days of approval, no questions asked.",
        user_id="u1", resolve_embeddings=False,
    )
    found = knowledge_service.search(
        db_session, "ws-1", "refund", resolve_embeddings=False
    )
    assert found["citations"][0]["document_name"] == "refund-guide.md"
