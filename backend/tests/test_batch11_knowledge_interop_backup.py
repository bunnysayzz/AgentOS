"""Batch 11: PDF knowledge ingest, A2A card import, backup artifacts.

PDF fixtures are generated here (minimal hand-built PDF with a real
text layer, plus blank pages for the scanned case). A2A fetch is
mocked, no live external calls. Backup tests round-trip real bytes
through the local object storage in a temp dir.
"""

import base64
import hashlib

import pytest

from app.core.collections import AGENTS, ARTIFACTS
from app.core.db import stamp
from app.services import backup_service, knowledge_service
from app.services import governance_service as gov


def make_pdf(pages):
    """Minimal valid PDF; each entry is page text or None (blank)."""
    objects = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    font_id = 3 + 2 * len(pages)
    page_ids = [3 + 2 * i for i in range(len(pages))]
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    add(b"<< /Type /Catalog /Pages 2 0 R >>")
    add(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    for i, text in enumerate(pages):
        content_id = page_ids[i] + 1
        add(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Contents {content_id} 0 R /Resources "
            f"<< /Font << /F1 {font_id} 0 R >> >> >>".encode()
        )
        if text:
            escaped = (
                text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            )
            stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode()
        else:
            stream = b""
        add(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
            + stream + b"\nendstream")
    add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


# ─── PDF knowledge ingest ────────────────────────────────────────────


class TestPdfKnowledge:
    def test_preview_chunks_carry_page_numbers(self):
        data = make_pdf([
            "Refunds are paid within fourteen days of approval.",
            "Shipping leaves the warehouse in two business days.",
        ])
        preview = knowledge_service.parse_preview_pdf("policy.pdf", data)
        assert preview["source_format"] == "pdf"
        assert preview["page_count"] == 2
        assert preview["chunk_count"] == 2
        assert preview["chunks"][0]["page_number"] == 1
        assert "Refunds" in preview["chunks"][0]["text"]
        assert preview["chunks"][1]["page_number"] == 2
        assert "Shipping" in preview["chunks"][1]["text"]
        # Offsets are into the joined extracted text, in order.
        assert preview["chunks"][1]["char_start"] > preview["chunks"][0]["char_end"]

    async def test_ingest_and_search_citation_has_page(self, db_session):
        data = make_pdf([
            "Refunds are paid within fourteen days of approval.",
            "The warranty covers parts for two full years.",
        ])
        doc = knowledge_service.ingest_pdf(
            db_session, "ws-1", "policy.pdf", data,
            user_id="u1", resolve_embeddings=False,
        )
        assert doc["source_format"] == "pdf"
        assert doc["page_count"] == 2
        chunks = knowledge_service.document_chunks(
            db_session, "ws-1", doc["id"]
        )
        assert [c["page_number"] for c in chunks] == [1, 2]

        found = knowledge_service.search(
            db_session, "ws-1", "warranty", resolve_embeddings=False
        )
        assert found["citations"][0]["page_number"] == 2
        context = knowledge_service.citation_context(found["citations"])
        assert "page 2" in context

    def test_scanned_pdf_refused_honestly(self):
        with pytest.raises(knowledge_service.KnowledgeError, match="OCR"):
            knowledge_service.parse_preview_pdf("scan.pdf", make_pdf([None, None]))

    def test_blank_page_warns_but_text_pages_ingest(self):
        preview = knowledge_service.parse_preview_pdf(
            "mixed.pdf", make_pdf(["Real text lives on this page here.", None])
        )
        assert preview["chunk_count"] == 1
        assert any("no extractable text" in w for w in preview["warnings"])

    def test_non_pdf_and_corrupt_pdf_refused(self):
        with pytest.raises(knowledge_service.KnowledgeError, match="not a PDF"):
            knowledge_service.parse_preview_pdf("x.pdf", b"hello world")
        with pytest.raises(knowledge_service.KnowledgeError, match="parse"):
            knowledge_service.parse_preview_pdf("x.pdf", b"%PDF-1.4 garbage")

    def test_size_and_page_limits(self, monkeypatch):
        data = make_pdf(["One page of text for the limit test."])
        monkeypatch.setattr(knowledge_service, "MAX_PDF_BYTES", 10)
        with pytest.raises(knowledge_service.KnowledgeError) as exc:
            knowledge_service.parse_preview_pdf("x.pdf", data)
        assert exc.value.status_code == 413
        monkeypatch.setattr(knowledge_service, "MAX_PDF_BYTES", 10_000_000)
        monkeypatch.setattr(knowledge_service, "MAX_PDF_PAGES", 1)
        with pytest.raises(knowledge_service.KnowledgeError) as exc:
            knowledge_service.parse_preview_pdf(
                "x.pdf", make_pdf(["Page one text here.", "Page two text here."])
            )
        assert exc.value.status_code == 413

    def test_password_protected_pdf_refused(self):
        import io

        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(200, 200)
        writer.encrypt("secret-password")
        buf = io.BytesIO()
        writer.write(buf)
        with pytest.raises(knowledge_service.KnowledgeError, match="password"):
            knowledge_service.parse_preview_pdf("locked.pdf", buf.getvalue())

    async def test_pdf_api_preview_ingest_and_guest_blocked(
        self, client, auth_headers, test_workspace
    ):
        ws = test_workspace["id"]
        data = make_pdf(["Refunds are paid within fourteen days."])
        files = {"file": ("policy.pdf", data, "application/pdf")}
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/knowledge/parse-preview/pdf",
            files=files, headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["chunks"][0]["page_number"] == 1

        files = {"file": ("policy.pdf", data, "application/pdf")}
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/knowledge/documents/pdf",
            files=files, headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["source_format"] == "pdf"

        # No auth header: member-only route refuses.
        files = {"file": ("policy.pdf", data, "application/pdf")}
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/knowledge/documents/pdf", files=files
        )
        assert resp.status_code in (401, 403)


# ─── A2A card import ─────────────────────────────────────────────────

CARD_V1 = {
    "name": "Weather Agent",
    "description": "Answers weather questions",
    "version": "1.2.0",
    "supportedInterfaces": [{
        "url": "https://weather.example.com/a2a",
        "protocolBinding": "JSONRPC",
        "protocolVersion": "1.0",
    }],
    "capabilities": {"streaming": False},
    "defaultInputModes": ["text/plain"],
    "defaultOutputModes": ["text/plain"],
    "skills": [{
        "id": "forecast",
        "name": "Forecast",
        "description": "Five day forecast",
        "tags": ["weather"],
        "examples": ["Will it rain tomorrow?"],
    }],
}

CARD_LEGACY = {
    "name": "Legacy Agent",
    "description": "Old shape card",
    "version": "0.9",
    "url": "https://legacy.example.com/rpc",
    "preferredTransport": "JSONRPC",
    "protocolVersion": "0.3.0",
    "skills": [{"id": "ping", "name": "Ping", "description": "Ping",
                "tags": []}],
}


class TestA2aImport:
    def test_normalize_card_url(self):
        assert gov.normalize_card_url("https://example.com") == (
            "https://example.com/.well-known/agent-card.json"
        )
        assert gov.normalize_card_url("https://example.com/") == (
            "https://example.com/.well-known/agent-card.json"
        )
        direct = "https://example.com/custom/card.json"
        assert gov.normalize_card_url(direct) == direct
        with pytest.raises(gov.GovernanceError):
            gov.normalize_card_url("ftp://example.com/card.json")
        with pytest.raises(gov.GovernanceError):
            gov.normalize_card_url("https://user:pass@example.com/card.json")

    def test_validate_both_card_shapes(self):
        card = gov.validate_agent_card(CARD_V1)
        assert card["endpoint"] == "https://weather.example.com/a2a"
        assert card["protocol_version"] == "1.0"
        assert card["skills"][0]["name"] == "Forecast"
        legacy = gov.validate_agent_card(CARD_LEGACY)
        assert legacy["endpoint"] == "https://legacy.example.com/rpc"
        assert legacy["protocol_version"] == "0.3.0"

    def test_validate_rejects_bad_cards(self):
        for bad in (
            "not a dict",
            {"description": "no name", "url": "https://x.example.com"},
            {"name": "No endpoint"},
            {"name": "Bad endpoint", "url": "ftp://x.example.com"},
            {"name": "Creds", "url": "https://u:p@x.example.com/rpc"},
            {"name": "Bad skills", "url": "https://x.example.com",
             "skills": "nope"},
        ):
            with pytest.raises(gov.GovernanceError):
                gov.validate_agent_card(bad)

    async def test_import_creates_draft_and_dedupes(self, db_session):
        seen = []

        def fetcher(url):
            seen.append(url)
            return CARD_V1

        result = gov.import_agent_card(
            db_session, "ws-1", "https://weather.example.com", "u1",
            fetcher=fetcher,
        )
        assert seen == ["https://weather.example.com/.well-known/agent-card.json"]
        assert result["created"] is True
        agent = result["agent"]
        assert agent["status"] == "draft"
        assert agent["published"] is False
        assert agent["workspace_id"] == "ws-1"
        assert agent["config"]["a2a"]["endpoint"] == (
            "https://weather.example.com/a2a"
        )
        assert agent["config"]["a2a"]["skills"][0]["id"] == "forecast"
        assert "Forecast" in agent["system_prompt"]

        again = gov.import_agent_card(
            db_session, "ws-1", "https://weather.example.com", "u1",
            fetcher=fetcher,
        )
        assert again["created"] is False
        assert again["duplicate"] is True
        assert again["agent"]["id"] == agent["id"]
        rows = db_session.query(AGENTS, "workspace_id", "ws-1")
        assert len(rows) == 1

        # Same card in another workspace is not a duplicate there.
        other = gov.import_agent_card(
            db_session, "ws-2", "https://weather.example.com", "u1",
            fetcher=fetcher,
        )
        assert other["created"] is True

    async def test_import_api_member_only(
        self, client, auth_headers, test_workspace, monkeypatch
    ):
        ws = test_workspace["id"]
        monkeypatch.setattr(
            gov, "fetch_agent_card", lambda url: CARD_LEGACY
        )
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/governance/a2a/import",
            json={"url": "https://legacy.example.com"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["created"] is True
        assert body["agent"]["status"] == "draft"
        assert body["card_url"].endswith("/.well-known/agent-card.json")

        resp = await client.post(
            f"/api/v1/workspaces/{ws}/governance/a2a/import",
            json={"url": "https://legacy.example.com"},
        )
        assert resp.status_code in (401, 403)



class _FakeStream:
    def __init__(self, status, body=b"", headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_bytes(self):
        yield self._body


class _FakeClient:
    responses = []

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def stream(self, method, url, headers=None, extensions=None):
        return _FakeClient.responses.pop(0)


class TestA2aFetch:
    """fetch_agent_card with mocked transport, no live calls."""

    def _setup(self, monkeypatch, responses):
        import httpx

        from app.services import ssrf_guard

        monkeypatch.setattr(
            ssrf_guard, "pinned_target",
            lambda url: ssrf_guard.PinnedTarget(url=url),
        )
        _FakeClient.responses = list(responses)
        monkeypatch.setattr(httpx, "Client", _FakeClient)

    def test_fetch_ok_and_redirect_rechecked(self, monkeypatch):
        import json as json_mod

        self._setup(monkeypatch, [
            _FakeStream(302, headers={
                "location": "https://weather.example.com/card.json"}),
            _FakeStream(200, json_mod.dumps(CARD_V1).encode()),
        ])
        card = gov.fetch_agent_card("https://weather.example.com")
        assert card["name"] == "Weather Agent"

    def test_fetch_http_error_and_non_json(self, monkeypatch):
        self._setup(monkeypatch, [_FakeStream(404)])
        with pytest.raises(gov.GovernanceError, match="HTTP 404"):
            gov.fetch_agent_card("https://weather.example.com/card.json")
        self._setup(monkeypatch, [_FakeStream(200, b"<html>nope</html>")])
        with pytest.raises(gov.GovernanceError, match="did not return JSON"):
            gov.fetch_agent_card("https://weather.example.com/card.json")

    def test_fetch_oversize_refused(self, monkeypatch):
        self._setup(monkeypatch, [_FakeStream(200, b"x" * (gov.MAX_CARD_BYTES + 1))])
        with pytest.raises(gov.GovernanceError, match="too large"):
            gov.fetch_agent_card("https://weather.example.com/card.json")

    def test_fetch_ssrf_blocked(self, monkeypatch):
        from app.services import ssrf_guard

        def blocked(url):
            raise ssrf_guard.SSRFBlockedError("private target")

        monkeypatch.setattr(ssrf_guard, "pinned_target", blocked)
        with pytest.raises(gov.GovernanceError, match="SSRF") as exc:
            gov.fetch_agent_card("https://weather.example.com/card.json")
        assert exc.value.status_code == 403

# ─── Backup artifact bytes ───────────────────────────────────────────


@pytest.fixture
def artifact_dir(tmp_path, monkeypatch):
    from app.services import object_storage

    monkeypatch.setattr(
        object_storage.settings, "ARTIFACT_STORAGE_PATH", str(tmp_path)
    )
    return tmp_path


def _seed_artifact(db, artifact_id="art-1", data=b"hello artifact bytes"):
    from app.services import object_storage

    key = f"workspaces/ws1/artifacts/{artifact_id}/v1"
    _, storage = object_storage.get_object_storage(db)
    storage.upload_file(key, data, "text/plain")
    row = stamp({
        "id": artifact_id,
        "workspace_id": "ws1",
        "name": "note.txt",
        "content_type": "text/plain",
        "storage_path": key,
        "storage_backend": "local",
        "size_bytes": len(data),
        "checksum": hashlib.sha256(data).hexdigest(),
        "version": 1,
    })
    db.add(ARTIFACTS, row)
    return row


class TestBackupArtifacts:
    async def test_artifact_bytes_round_trip(self, db_session, artifact_dir):
        from app.services import object_storage

        _seed_artifact(db_session)
        backup = backup_service.create_backup(db_session, created_by="u1")
        assert backup["manifest"]["artifact_files"]["count"] == 1
        assert backup["manifest"]["artifact_files_missing"] == []
        entry = backup["artifact_files"][0]
        assert base64.b64decode(entry["data_base64"]) == b"hello artifact bytes"
        assert entry["sha256"] == hashlib.sha256(
            b"hello artifact bytes"
        ).hexdigest()

        report = backup_service.verify_backup(backup)
        assert report["ok"] is True
        assert report["artifact_files"] == 1

        # Lose the file, restore, bytes come back.
        _, storage = object_storage.get_object_storage(db_session)
        storage.delete_file(entry["storage_path"])
        assert storage.get_file(entry["storage_path"]) is None
        result = backup_service.restore_backup(db_session, backup)
        assert result["artifact_files_restored"] == 1
        assert storage.get_file(entry["storage_path"]) == b"hello artifact bytes"

    async def test_missing_bytes_named_not_silent(self, db_session, artifact_dir):
        row = stamp({
            "id": "art-gone",
            "workspace_id": "ws1",
            "name": "gone.bin",
            "content_type": "application/octet-stream",
            "storage_path": "workspaces/ws1/artifacts/art-gone/v1",
            "storage_backend": "local",
            "size_bytes": 12,
            "checksum": "0" * 64,
            "version": 1,
        })
        db_session.add(ARTIFACTS, row)
        backup = backup_service.create_backup(db_session)
        assert backup["manifest"]["artifact_files_missing"] == ["art-gone"]
        assert backup["artifact_files"] == []
        report = backup_service.verify_backup(backup)
        assert report["ok"] is True
        assert report["artifact_files_missing"] == ["art-gone"]

    async def test_tampered_artifact_bytes_fail_verify(
        self, db_session, artifact_dir
    ):
        _seed_artifact(db_session)
        backup = backup_service.create_backup(db_session)
        backup["artifact_files"][0]["data_base64"] = base64.b64encode(
            b"evil bytes here!!"
        ).decode()
        report = backup_service.verify_backup(backup)
        assert report["ok"] is False
        assert any("artifact" in p for p in report["problems"])
        with pytest.raises(backup_service.BackupError):
            backup_service.restore_backup(db_session, backup)

    async def test_old_backup_without_artifacts_still_restores(
        self, db_session, artifact_dir
    ):
        _seed_artifact(db_session)
        backup = backup_service.create_backup(db_session)
        # Simulate a pre-batch-11 file: no artifact keys at all.
        del backup["artifact_files"]
        del backup["manifest"]["artifact_files"]
        del backup["manifest"]["artifact_files_missing"]
        del backup["manifest"]["artifact_files_omitted"]
        report = backup_service.verify_backup(backup)
        assert report["ok"] is True
        assert report["artifact_files"] == 0
        assert "old backup" in report["artifact_note"]
        result = backup_service.restore_backup(db_session, backup)
        assert result["artifact_files_restored"] == 0
        assert "old backup" in result["artifact_note"]
