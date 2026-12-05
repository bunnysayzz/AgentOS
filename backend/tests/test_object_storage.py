"""Object storage tests: local backend, S3 backend (moto), factory,
config resolution, admin endpoints, artifact upload/download.

S3 tests use moto's mock_aws, the same approach as Open WebUI's
test_provider.py. No real bucket, no network.
"""

import io
import time
from urllib.parse import parse_qs, urlparse

import pytest
from app.core.config import settings
from app.services import auth_service, object_storage
from app.services.object_storage import (
    LocalObjectStorage,
    S3ObjectStorage,
    StorageConfigError,
    get_named_storage,
    get_storage_provider,
    public_storage_settings,
    resolve_storage_settings,
    save_storage_settings,
    test_storage_connection,
)
from moto import mock_aws


@pytest.fixture(autouse=True)
def _clean_storage_env(monkeypatch):
    """The ambient shell may set STORAGE_PROVIDER/S3_* (this VM does);
    tests control them explicitly, so start from a clean slate."""
    for attr in (
        "STORAGE_PROVIDER",
        "S3_ENDPOINT_URL",
        "S3_BUCKET_NAME",
        "S3_REGION_NAME",
        "S3_ACCESS_KEY_ID",
        "S3_SECRET_ACCESS_KEY",
        "S3_ADDRESSING_STYLE",
        "S3_KEY_PREFIX",
    ):
        monkeypatch.setattr(settings, attr, "" if attr != "S3_REGION_NAME" else "us-east-1")
    monkeypatch.setattr(settings, "S3_KEY_PREFIX", "agentos/")


# ─── Local backend ───────────────────────────────────────────────────


class TestLocalBackend:
    def test_put_get_delete_exists(self, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "ARTIFACT_STORAGE_PATH", str(tmp_path))
        store = LocalObjectStorage()
        assert store.upload_file("a/b.txt", b"hello", "text/plain") == "a/b.txt"
        assert store.exists("a/b.txt") is True
        assert store.get_file("a/b.txt") == b"hello"
        assert store.get_file("missing.txt") is None
        assert store.download_url("a/b.txt") is None
        store.delete_file("a/b.txt")
        assert store.exists("a/b.txt") is False

    def test_path_traversal_rejected(self, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "ARTIFACT_STORAGE_PATH", str(tmp_path))
        store = LocalObjectStorage()
        with pytest.raises(ValueError):
            store.upload_file("../escape.txt", b"x")
        assert not (tmp_path.parent / "escape.txt").exists()

    def test_list_keys(self, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "ARTIFACT_STORAGE_PATH", str(tmp_path))
        store = LocalObjectStorage()
        store.upload_file("w/1.txt", b"1")
        store.upload_file("w/2.txt", b"2")
        assert store.list_keys("w") == ["w/1.txt", "w/2.txt"]


# ─── S3 backend (moto) ───────────────────────────────────────────────


def _s3_store(monkeypatch):
    """An S3 backend pointed at a moto-mocked bucket."""
    mock = mock_aws()
    mock.start()
    monkeypatch.setattr(mock, "stop", mock.stop, raising=False)
    import boto3

    client = boto3.client("s3", region_name="us-east-1")
    client.create_bucket(Bucket="agentos-test")
    store = S3ObjectStorage(client, "agentos-test", "agentos/")
    return mock, store


class TestS3Backend:
    def test_put_get_delete_exists(self, monkeypatch):
        mock, store = _s3_store(monkeypatch)
        try:
            assert store.upload_file("a/b.txt", b"hello", "text/plain") == "a/b.txt"
            assert store.exists("a/b.txt") is True
            assert store.get_file("a/b.txt") == b"hello"
            assert store.get_file("missing.txt") is None
            store.delete_file("a/b.txt")
            assert store.exists("a/b.txt") is False
        finally:
            mock.stop()

    def test_prefix_is_applied(self, monkeypatch):
        mock, store = _s3_store(monkeypatch)
        try:
            import boto3

            store.upload_file("a/b.txt", b"x")
            raw = boto3.client("s3", region_name="us-east-1")
            assert raw.get_object(Bucket="agentos-test", Key="agentos/a/b.txt")["Body"].read() == b"x"
        finally:
            mock.stop()

    def test_presigned_url(self, monkeypatch):
        mock, store = _s3_store(monkeypatch)
        try:
            store.upload_file("a/b.txt", b"x")
            url = store.download_url("a/b.txt")
            assert url is not None
            assert "agentos/a/b.txt" in url
            # Dify-style short expiry: 300s from now (moto signs v2-style
            # with an Expires epoch instead of X-Amz-Expires).
            expires = int(parse_qs(urlparse(url).query)["Expires"][0])
            assert 200 <= expires - int(time.time()) <= 360
        finally:
            mock.stop()


# ─── Factory ─────────────────────────────────────────────────────────


class TestFactory:
    def test_default_is_local(self, db_session, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "ARTIFACT_STORAGE_PATH", str(tmp_path))
        monkeypatch.setattr(settings, "STORAGE_PROVIDER", "")
        name, store = get_storage_provider(db_session)
        assert name == "local"
        assert isinstance(store, LocalObjectStorage)

    def test_unknown_provider_raises(self, db_session, monkeypatch):
        monkeypatch.setattr(settings, "STORAGE_PROVIDER", "gcs")
        with pytest.raises(RuntimeError, match="Unknown storage provider type"):
            get_storage_provider(db_session)

    def test_s3_without_bucket_raises(self, db_session, monkeypatch):
        monkeypatch.setattr(settings, "STORAGE_PROVIDER", "s3")
        monkeypatch.setattr(settings, "S3_BUCKET_NAME", "")
        with pytest.raises(StorageConfigError, match="no bucket"):
            get_storage_provider(db_session)

    def test_named_storage_unknown_raises(self, db_session):
        with pytest.raises(RuntimeError, match="Unknown storage provider type"):
            get_named_storage("azure", db_session)


# ─── Resolution precedence ───────────────────────────────────────────


class TestResolution:
    def test_env_beats_saved(self, db_session, monkeypatch):
        save_storage_settings(db_session, {"storage_provider": "s3", "s3_bucket_name": "saved-bucket"})
        monkeypatch.setattr(settings, "STORAGE_PROVIDER", "local")
        resolved = resolve_storage_settings(db_session)
        assert resolved["storage_provider"] == "local"
        assert resolved["sources"]["storage_provider"] == "env"
        assert resolved["locked"]["storage_provider"] is True

    def test_saved_value_used_when_no_env(self, db_session, monkeypatch):
        save_storage_settings(db_session, {"storage_provider": "s3", "s3_bucket_name": "saved-bucket"})
        resolved = resolve_storage_settings(db_session)
        assert resolved["storage_provider"] == "s3"
        assert resolved["s3_bucket_name"] == "saved-bucket"
        assert resolved["sources"]["storage_provider"] == "saved"

    def test_invalid_provider_rejected_on_save(self, db_session):
        with pytest.raises(ValueError, match="must be 'local' or 's3'"):
            save_storage_settings(db_session, {"storage_provider": "gcs"})

    def test_invalid_addressing_rejected_on_save(self, db_session):
        with pytest.raises(ValueError, match="addressing_style"):
            save_storage_settings(db_session, {"s3_addressing_style": "sideways"})

    def test_secret_never_in_public_view(self, db_session, monkeypatch):
        monkeypatch.setattr(settings, "STORAGE_PROVIDER", "")
        monkeypatch.setattr(settings, "S3_SECRET_ACCESS_KEY", "")
        save_storage_settings(db_session, {"secret": "shh-secret"})
        view = public_storage_settings(db_session)
        assert view["secret_configured"] is True
        assert "shh-secret" not in str(view)
        assert "secret" not in str(view).replace("secret_configured", "").replace("secret_source", "")

    def test_secret_round_trips_encrypted(self, db_session, monkeypatch):
        monkeypatch.setattr(settings, "S3_SECRET_ACCESS_KEY", "")
        save_storage_settings(db_session, {"secret": "shh-secret"})
        assert object_storage.resolve_storage_secret(db_session) == "shh-secret"


# ─── Connection test ─────────────────────────────────────────────────


class TestConnectionCheck:
    def test_local_ok(self, db_session, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "ARTIFACT_STORAGE_PATH", str(tmp_path))
        monkeypatch.setattr(settings, "STORAGE_PROVIDER", "local")
        result = test_storage_connection(db_session)
        assert result["ok"] is True
        assert result["backend"] == "local"

    def test_s3_missing_bucket(self, db_session, monkeypatch):
        monkeypatch.setattr(settings, "STORAGE_PROVIDER", "s3")
        monkeypatch.setattr(settings, "S3_BUCKET_NAME", "")
        result = test_storage_connection(db_session)
        assert result["ok"] is False

    def test_s3_moto_round_trip(self, db_session, monkeypatch):
        mock = mock_aws()
        mock.start()
        try:
            import boto3

            boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="agentos-test")
            monkeypatch.setattr(settings, "STORAGE_PROVIDER", "s3")
            monkeypatch.setattr(settings, "S3_BUCKET_NAME", "agentos-test")
            monkeypatch.setattr(settings, "S3_REGION_NAME", "us-east-1")
            monkeypatch.setattr(settings, "S3_ACCESS_KEY_ID", "test")
            monkeypatch.setattr(settings, "S3_SECRET_ACCESS_KEY", "test")
            monkeypatch.setattr(settings, "S3_ENDPOINT_URL", "")
            monkeypatch.setattr(settings, "S3_ADDRESSING_STYLE", "auto")
            monkeypatch.setattr(settings, "S3_KEY_PREFIX", "agentos/")
            result = test_storage_connection(db_session)
            assert result["ok"] is True
            assert result["backend"] == "s3"
        finally:
            mock.stop()


# ─── Admin endpoints ─────────────────────────────────────────────────


async def _make_superuser(client, auth_headers, db_session, test_user):
    user = db_session.get_first(auth_service.USERS, "email", test_user["email"])
    assert user is not None
    user["is_superuser"] = True
    db_session.set(auth_service.USERS, user["id"], user)


class TestAdminStorageEndpoints:
    async def test_get_storage_redacts_secret(self, client, auth_headers, db_session, test_user, monkeypatch):
        await _make_superuser(client, auth_headers, db_session, test_user)
        monkeypatch.setattr(settings, "S3_SECRET_ACCESS_KEY", "")
        resp = await client.patch(
            "/api/v1/admin/settings/storage",
            json={"provider": "s3", "bucket": "b1", "secret": "shh-secret"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert "shh-secret" not in resp.text
        resp = await client.get("/api/v1/admin/settings/storage", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["provider"] == "s3"
        assert data["bucket"] == "b1"
        assert data["secret_configured"] is True
        assert "shh-secret" not in resp.text

    async def test_non_superuser_forbidden(self, client, auth_headers):
        resp = await client.get("/api/v1/admin/settings/storage", headers=auth_headers)
        assert resp.status_code == 403

    async def test_test_endpoint_local(self, client, auth_headers, db_session, test_user, monkeypatch, tmp_path):
        await _make_superuser(client, auth_headers, db_session, test_user)
        monkeypatch.setattr(settings, "ARTIFACT_STORAGE_PATH", str(tmp_path))
        monkeypatch.setattr(settings, "STORAGE_PROVIDER", "local")
        resp = await client.post("/api/v1/admin/settings/storage/test", headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json()["ok"] is True


# ─── Artifact upload / download ──────────────────────────────────────


class TestArtifactUploadDownload:
    async def test_upload_then_download(self, client, auth_headers, test_workspace, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "ARTIFACT_STORAGE_PATH", str(tmp_path))
        monkeypatch.setattr(settings, "STORAGE_PROVIDER", "local")
        created = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/artifacts/",
            json={"name": "notes.txt", "content_type": "text/plain"},
            headers=auth_headers,
        )
        assert created.status_code == 201
        artifact = created.json()
        up = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/artifacts/{artifact['id']}/upload",
            files={"file": ("notes.txt", io.BytesIO(b"hello storage"), "text/plain")},
            headers=auth_headers,
        )
        assert up.status_code == 200
        assert up.json()["has_stored_bytes"] is True
        assert up.json()["storage_backend"] == "local"
        down = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/artifacts/{artifact['id']}/download",
            headers=auth_headers,
        )
        assert down.status_code == 200
        assert down.content == b"hello storage"

    async def test_download_without_bytes_404s(self, client, auth_headers, test_workspace, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "ARTIFACT_STORAGE_PATH", str(tmp_path))
        created = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/artifacts/",
            json={"name": "empty.txt", "content_type": "text/plain"},
            headers=auth_headers,
        )
        artifact = created.json()
        down = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/artifacts/{artifact['id']}/download",
            headers=auth_headers,
        )
        assert down.status_code == 404

    async def test_create_with_text_content_stores_bytes(self, client, auth_headers, test_workspace, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "ARTIFACT_STORAGE_PATH", str(tmp_path))
        monkeypatch.setattr(settings, "STORAGE_PROVIDER", "local")
        created = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/artifacts/",
            json={"name": "doc.txt", "content_type": "text/plain", "metadata": {"content": "stored text"}},
            headers=auth_headers,
        )
        assert created.status_code == 201
        assert created.json()["has_stored_bytes"] is True
        down = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/artifacts/{created.json()['id']}/download",
            headers=auth_headers,
        )
        assert down.status_code == 200
        assert down.content == b"stored text"

    async def test_upload_over_cap_rejected(self, client, auth_headers, test_workspace, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "ARTIFACT_STORAGE_PATH", str(tmp_path))
        created = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/artifacts/",
            json={"name": "big.bin", "content_type": "application/octet-stream"},
            headers=auth_headers,
        )
        artifact = created.json()
        big = b"x" * (26 * 1024 * 1024)
        up = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/artifacts/{artifact['id']}/upload",
            files={"file": ("big.bin", io.BytesIO(big), "application/octet-stream")},
            headers=auth_headers,
        )
        assert up.status_code == 413
