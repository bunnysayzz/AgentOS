"""Deployment config precedence + setup token + validation tests.

Precedence (highest first): explicit env var > agentos.yaml (file) >
Admin UI (DB, saved) > built-in mode default. Local mode forces
guest/demo/registration off regardless of the other layers.
"""

import os

import pytest
import yaml

from app.core import deployment, setup_token
from app.core.config import settings


@pytest.fixture(autouse=True)
def _reset_config_file_cache():
    """The YAML config cache is module-global: never let one test's file
    leak into another test (or into the app's own defaults)."""
    deployment.reset_config_file_cache()
    yield
    deployment.reset_config_file_cache()


def _write_yaml(tmp_path, values: dict) -> str:
    path = tmp_path / "agentos.yaml"
    path.write_text(yaml.safe_dump(values))
    return str(path)


def test_precedence_env_beats_file_beats_saved_beats_default(
    tmp_path, monkeypatch, db_session
):
    path = _write_yaml(tmp_path, {"guest_enabled": False, "default_provider": "ollama"})
    monkeypatch.setattr(settings, "AGENTOS_CONFIG_FILE", path)
    deployment.reset_config_file_cache()

    # File wins over the built-in default (shared: guest on, openai).
    values = deployment.effective_values(db_session)
    assert values["guest_enabled"] is False
    assert (
        deployment.get_effective_settings(db_session)["guest_enabled"]["source"]
        == "file"
    )
    assert values["default_provider"] == "ollama"

    # A saved Admin-UI value loses to the file, but wins over the default.
    # (guest_enabled is file-locked, so it cannot be saved at all while the
    # file sets it - that refusal is tested below.)
    deployment.save_stored_settings(db_session, {"demo_budget_monthly_usd": 10.0})
    values = deployment.effective_values(db_session)
    assert values["guest_enabled"] is False  # file still wins
    assert values["demo_budget_monthly_usd"] == 10.0
    assert (
        deployment.get_effective_settings(db_session)["demo_budget_monthly_usd"][
            "source"
        ]
        == "saved"
    )

    # An explicit env var wins over everything.
    monkeypatch.setattr(settings, "AGENTOS_GUEST_ENABLED", True)
    values = deployment.effective_values(db_session)
    assert values["guest_enabled"] is True
    assert (
        deployment.get_effective_settings(db_session)["guest_enabled"]["source"]
        == "env"
    )

    # Env-locked keys cannot be saved from the Admin UI.
    with pytest.raises(ValueError, match="guest_enabled"):
        deployment.save_stored_settings(db_session, {"guest_enabled": False})

    # An unset env var never overrides a DB/file value.
    monkeypatch.setattr(settings, "AGENTOS_GUEST_ENABLED", None)
    values = deployment.effective_values(db_session)
    assert values["guest_enabled"] is False


def test_persistent_config_off_skips_db_layer(tmp_path, monkeypatch, db_session):
    deployment.save_stored_settings(db_session, {"guest_enabled": False})
    assert deployment.effective_values(db_session)["guest_enabled"] is False

    monkeypatch.setattr(settings, "AGENTOS_ENABLE_PERSISTENT_CONFIG", False)
    # DB layer skipped: back to the built-in default (shared: guest on).
    assert deployment.effective_values(db_session)["guest_enabled"] is True
    with pytest.raises(ValueError, match="Persistent config is disabled"):
        deployment.save_stored_settings(db_session, {"guest_enabled": True})


def test_effective_mode_prefers_env_then_stored(monkeypatch, db_session):
    # No env, no stored mode: the boot default (shared).
    assert deployment.effective_mode(db_session) == "shared"

    # Wizard-stored mode governs when no env is set.
    db_session.set(
        deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID, {"mode": "demo"}
    )
    assert deployment.effective_mode(db_session) == "demo"
    assert deployment.effective_values(db_session)["guest_enabled"] is True

    # Explicit env wins over the stored mode.
    monkeypatch.setenv("AGENTOS_MODE", "server")
    monkeypatch.setattr(settings, "AGENTOS_MODE", "server")
    assert deployment.effective_mode(db_session) == "server"


def test_mode_defaults_differ_by_mode(db_session):
    db_session.set(
        deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID, {"mode": "server"}
    )
    server = deployment.effective_values(db_session)
    assert server["registration_open"] is False
    assert server["guest_enabled"] is False
    assert server["demo_enabled"] is False

    db_session.set(
        deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID, {"mode": "demo"}
    )
    demo = deployment.effective_values(db_session)
    assert demo["guest_enabled"] is True
    assert demo["default_provider"] == "agentrouter"
    assert demo["default_model"] == "deepseek/deepseek-v4-flash"


def test_fresh_setup_registration_closed_in_every_mode(db_session):
    """Fresh installs never open signup by default: the operator opens it
    deliberately from Admin Settings. Guest demo is untouched by this."""
    for mode in ("shared", "demo", "server", "local"):
        db_session.set(
            deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID, {"mode": mode}
        )
        values = deployment.effective_values(db_session)
        assert values["registration_open"] is False, mode
        assert deployment.is_registration_open(db_session) is False

    # Guest demo stays on for the public modes even with signup closed.
    db_session.set(
        deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID, {"mode": "shared"}
    )
    shared = deployment.effective_values(db_session)
    assert shared["guest_enabled"] is True
    assert shared["demo_enabled"] is True


def test_stored_registration_choice_survives_default_change(db_session):
    """An instance that already opened signup keeps it: the stored value
    wins over the mode default, so existing instances are untouched."""
    db_session.set(
        deployment.DEPLOYMENT_SETTINGS,
        deployment.DEPLOYMENT_DOC_ID,
        {"mode": "shared", "registration_open": True},
    )
    assert deployment.effective_values(db_session)["registration_open"] is True
    assert deployment.is_registration_open(db_session) is True


def test_setup_token_env_and_generated(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTOS_SETUP_TOKEN", "env-token")
    assert setup_token.get_setup_token() == "env-token"
    assert setup_token.token_source() == "env"
    assert setup_token.check_setup_token("env-token") is True
    assert setup_token.check_setup_token("wrong") is False
    assert setup_token.check_setup_token(None) is False

    monkeypatch.delenv("AGENTOS_SETUP_TOKEN", raising=False)
    monkeypatch.delenv("AGENTOS_INIT_PASSWORD", raising=False)
    monkeypatch.setattr(setup_token, "TOKEN_FILE", tmp_path / ".setup-token")
    token = setup_token.get_setup_token()
    assert token and len(token) >= 32
    assert setup_token.token_source() == "generated"
    # Persisted: a second read returns the same token.
    assert setup_token.get_setup_token() == token
    assert setup_token.check_setup_token(token) is True
    # Invalidated after setup.
    setup_token.invalidate_setup_token()
    assert not (tmp_path / ".setup-token").exists()


def test_invalid_mode_and_auth_mode_fail_fast(monkeypatch):
    monkeypatch.setattr(settings, "AGENTOS_MODE", "bogus")
    with pytest.raises(ValueError):
        _ = settings.mode
    monkeypatch.setattr(settings, "AGENTOS_MODE", "")

    monkeypatch.setattr(settings, "AGENTOS_AUTH_MODE", "sso")
    # "sso" is still not an auth mode: SSO is an extra login path
    # configured with AGENTOS_SSO_*, not a mode value.
    with pytest.raises(ValueError, match="SSO is configured with"):
        _ = settings.effective_auth_mode
    monkeypatch.setattr(settings, "AGENTOS_AUTH_MODE", "")


def test_local_mode_bind_refuses_public_without_flag(monkeypatch):
    monkeypatch.setattr(settings, "AGENTOS_MODE", "local")
    monkeypatch.setattr(settings, "AGENTOS_HOST", "0.0.0.0")
    monkeypatch.setattr(
        settings, "AGENTOS_PUBLIC_UNAUTHENTICATED_I_UNDERSTAND_THE_RISK", False
    )
    with pytest.raises(RuntimeError, match="0.0.0.0"):
        settings.validate_local_mode_bind()

    monkeypatch.setattr(
        settings, "AGENTOS_PUBLIC_UNAUTHENTICATED_I_UNDERSTAND_THE_RISK", True
    )
    settings.validate_local_mode_bind()  # explicit opt-in: allowed


def test_bad_yaml_is_ignored_not_fatal(tmp_path, monkeypatch):
    path = tmp_path / "agentos.yaml"
    path.write_text("guest_enabled: [unclosed\nunknown_key: true\n")
    monkeypatch.setattr(settings, "AGENTOS_CONFIG_FILE", str(path))
    deployment.reset_config_file_cache()
    values = deployment.load_config_file()
    assert isinstance(values, dict)
    # Unknown keys are dropped; the app still boots with defaults.
    assert "unknown_key" not in values
