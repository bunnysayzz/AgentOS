"""Phase 8d interconnection tests: generated keys survive restarts.

Every test here proves the link between secret generation and the next
boot, instead of testing one function in isolation:

- on an ephemeral host (Heroku, Render, Fly, Railway, Vercel, or
  AGENTOS_EPHEMERAL_FS=1) with placeholder keys, startup refuses to
  generate throwaway values: it raises a clear error and writes nothing;
- on a durable host, generated values are persisted to .env and the
  next boot reuses the exact same values, so a provider key encrypted
  before the restart still decrypts after it;
- a real value anywhere (env var or .env) is left alone;
- a persist failure fails loudly instead of silently running on
  in-memory values that vanish on restart.
"""

import base64
import os

import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from app.core.secrets_gen import (
    DEFAULT_ENCRYPTION_KEY,
    DEFAULT_SECRET_KEY,
    ensure_generated_secrets,
)

EPHEMERAL_MARKERS = (
    "DYNO",
    "RENDER",
    "FLY_APP_NAME",
    "RAILWAY_ENVIRONMENT",
    "VERCEL",
)


def _clear_keys(monkeypatch):
    """Remove every key and ephemeral marker from the environment."""
    for key in (
        "SECRET_KEY",
        "ENCRYPTION_KEY",
        "AGENTOS_EPHEMERAL_FS",
        *EPHEMERAL_MARKERS,
    ):
        monkeypatch.delenv(key, raising=False)


def _fernet_for(encryption_key: str) -> Fernet:
    """The provider-config Fernet, derived exactly like LocalKeyProvider."""
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"agentos-provider-config",
        iterations=100_000,
    )
    return Fernet(base64.urlsafe_b64encode(kdf.derive(encryption_key.encode())))


def test_ephemeral_host_refuses_to_generate(monkeypatch, tmp_path):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("DYNO", "web.1")
    env_file = tmp_path / ".env"
    with pytest.raises(RuntimeError, match="ephemeral filesystem"):
        ensure_generated_secrets(env_file)
    assert not env_file.exists()
    assert "SECRET_KEY" not in os.environ
    assert "ENCRYPTION_KEY" not in os.environ


@pytest.mark.parametrize("marker", EPHEMERAL_MARKERS)
def test_each_ephemeral_marker_refuses(monkeypatch, tmp_path, marker):
    _clear_keys(monkeypatch)
    monkeypatch.setenv(marker, "1")
    with pytest.raises(RuntimeError, match="ephemeral filesystem"):
        ensure_generated_secrets(tmp_path / ".env")


def test_explicit_ephemeral_flag_refuses(monkeypatch, tmp_path):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("AGENTOS_EPHEMERAL_FS", "1")
    with pytest.raises(RuntimeError, match="AGENTOS_EPHEMERAL_FS"):
        ensure_generated_secrets(tmp_path / ".env")


def test_ephemeral_host_with_real_keys_is_fine(monkeypatch, tmp_path):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("DYNO", "web.1")
    monkeypatch.setenv("SECRET_KEY", "a-real-secret-key")
    monkeypatch.setenv("ENCRYPTION_KEY", "a-real-32-byte-encryption-key!!")
    assert ensure_generated_secrets(tmp_path / ".env") == {}


def test_durable_host_generates_and_reuses_across_restart(monkeypatch, tmp_path):
    _clear_keys(monkeypatch)
    env_file = tmp_path / ".env"
    generated = ensure_generated_secrets(env_file)
    assert set(generated) == {"SECRET_KEY", "ENCRYPTION_KEY"}
    assert generated["SECRET_KEY"] not in (DEFAULT_SECRET_KEY, "")
    assert generated["ENCRYPTION_KEY"] not in (DEFAULT_ENCRYPTION_KEY, "")
    assert env_file.exists()

    # Simulate a restart: drop the in-process values, boot again.
    monkeypatch.delenv("SECRET_KEY")
    monkeypatch.delenv("ENCRYPTION_KEY")
    assert ensure_generated_secrets(env_file) == {}
    assert os.environ["SECRET_KEY"] == generated["SECRET_KEY"]
    assert os.environ["ENCRYPTION_KEY"] == generated["ENCRYPTION_KEY"]


def test_restart_keeps_provider_keys_decryptable(monkeypatch, tmp_path):
    _clear_keys(monkeypatch)
    env_file = tmp_path / ".env"
    first = ensure_generated_secrets(env_file)

    # A provider key stored before the restart.
    stored = _fernet_for(first["ENCRYPTION_KEY"]).encrypt(
        b"sk-test-provider-key"
    )

    # Simulate a restart: fresh environ, boot again from the same .env.
    monkeypatch.delenv("SECRET_KEY")
    monkeypatch.delenv("ENCRYPTION_KEY")
    ensure_generated_secrets(env_file)
    after_restart = _fernet_for(os.environ["ENCRYPTION_KEY"])
    assert after_restart.decrypt(stored) == b"sk-test-provider-key"


def test_real_env_value_is_left_alone(monkeypatch, tmp_path):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("SECRET_KEY", "a-real-secret-key")
    monkeypatch.setenv("ENCRYPTION_KEY", "a-real-32-byte-encryption-key!!")
    env_file = tmp_path / ".env"
    assert ensure_generated_secrets(env_file) == {}
    assert not env_file.exists()


def test_real_file_value_is_reused(monkeypatch, tmp_path):
    _clear_keys(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "SECRET_KEY=file-secret-key\nENCRYPTION_KEY=file-encryption-key-32!\n",
        encoding="utf-8",
    )
    assert ensure_generated_secrets(env_file) == {}
    assert os.environ["SECRET_KEY"] == "file-secret-key"
    assert os.environ["ENCRYPTION_KEY"] == "file-encryption-key-32!"


def test_failed_persist_fails_loudly(monkeypatch, tmp_path):
    _clear_keys(monkeypatch)
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    with pytest.raises(RuntimeError, match="could not persist"):
        ensure_generated_secrets(blocker / ".env")
    # Nothing runs on throwaway in-memory values after the failure.
    assert "SECRET_KEY" not in os.environ
    assert "ENCRYPTION_KEY" not in os.environ
