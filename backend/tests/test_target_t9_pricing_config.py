"""T9 (G13 B11, B14): registry-first pricing, one config module.

Interconnection tests: a price changed in the model registry changes
the next calculate_cost call with no code change; the built-in table
is only seed and fallback; every default-model call site resolves
through deployment.resolve_default_model; config precedence is the
documented env > file > saved > mode-default order.
"""

from pathlib import Path

import pytest
import yaml

from app.core import deployment
from app.core.config import settings
from app.services import mcp_service
from app.services.model_pricing import (
    calculate_cost,
    calculate_cost_detailed,
    estimate_cost,
    price_call,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
APP_DIR = BACKEND_DIR / "app"

# Files whose runtime fallbacks used to hardcode the default model.
# After T9 none of them may contain the literal again.
MIGRATED_DEFAULT_FILES = [
    APP_DIR / "services" / "agent_runtime.py",
    APP_DIR / "services" / "eval_service.py",
    APP_DIR / "services" / "agent_service.py",
    APP_DIR / "services" / "iac_service.py",
    APP_DIR / "services" / "guardrails.py",
    APP_DIR / "graphql" / "types" / "agent.py",
    APP_DIR / "schemas" / "agent.py",
    APP_DIR / "schemas" / "mcp.py",
    APP_DIR / "models" / "agent.py",
    APP_DIR / "services" / "agent_templates.py",
]


@pytest.fixture(autouse=True)
def _reset_config_file_cache():
    deployment.reset_config_file_cache()
    yield
    deployment.reset_config_file_cache()


def _add_registry_row(db_session, model_name, input_price, output_price):
    """Insert one priced registry row; returns its doc id."""
    return db_session.add(
        mcp_service.MODEL_REGISTRY,
        {
            "provider": "openai",
            "model_name": model_name,
            "input_price_per_1k": input_price,
            "output_price_per_1k": output_price,
            "context_window": 128000,
            "max_output_tokens": 8192,
            "is_active": True,
            "is_deprecated": False,
        },
    )


def _write_yaml(tmp_path, values: dict) -> str:
    path = tmp_path / "agentos.yaml"
    path.write_text(yaml.safe_dump(values))
    return str(path)


class TestRegistryFirstPricing:
    def test_registry_price_change_changes_next_cost(self, db_session):
        """(1) A registry edit changes the next cost, no code change."""
        row_id = _add_registry_row(db_session, "gpt-4o-mini", 0.001, 0.002)
        assert calculate_cost("gpt-4o-mini", 1000, 1000, db=db_session) == pytest.approx(
            0.003, abs=1e-9
        )
        # Same model, new price, same code: the next call sees it.
        db_session.set(
            mcp_service.MODEL_REGISTRY,
            row_id,
            {
                "provider": "openai",
                "model_name": "gpt-4o-mini",
                "input_price_per_1k": 0.005,
                "output_price_per_1k": 0.010,
                "context_window": 128000,
                "max_output_tokens": 8192,
                "is_active": True,
                "is_deprecated": False,
            },
        )
        assert calculate_cost("gpt-4o-mini", 1000, 1000, db=db_session) == pytest.approx(
            0.015, abs=1e-9
        )
        # The estimate path reads the registry too.
        assert estimate_cost("gpt-4o-mini", 1000, 1000, db=db_session) == pytest.approx(
            0.015, abs=1e-9
        )

    def test_no_registry_row_falls_back_to_table(self, db_session):
        """(2) A model with no registry row still prices from the dict."""
        assert calculate_cost("gpt-4o-mini", 1000, 500, db=db_session) == pytest.approx(
            0.00045, abs=1e-9
        )
        detailed = calculate_cost_detailed("deepseek-chat", 1000, 1000, db=db_session)
        assert detailed["cost_usd"] == pytest.approx(0.00042, abs=1e-9)
        assert detailed["cost_source"] == "table"

    def test_registry_row_beats_table_when_they_disagree(self, db_session):
        """(3) Registry beats the dict when both exist and disagree."""
        _add_registry_row(db_session, "gpt-4o-mini", 0.001, 0.002)
        detailed = calculate_cost_detailed("gpt-4o-mini", 1000, 1000, db=db_session)
        assert detailed["cost_usd"] == pytest.approx(0.003, abs=1e-9)
        assert detailed["cost_source"] == "registry"
        # Provider-prefixed name finds the same bare row.
        assert calculate_cost("openai/gpt-4o-mini", 1000, 1000, db=db_session) == (
            pytest.approx(0.003, abs=1e-9)
        )
        # An explicit overrides row still wins over the registry lookup.
        priced = price_call(
            "gpt-4o-mini",
            1000,
            1000,
            overrides={"input_price_per_1k": 0.01, "output_price_per_1k": 0.02},
            db=db_session,
        )
        assert priced["cost_usd"] == pytest.approx(0.03, abs=1e-9)
        assert priced["cost_source"] == "registry"
        # A provider-reported cost still beats everything.
        priced = price_call(
            "gpt-4o-mini", 1000, 1000, usage={"cost": 0.001}, db=db_session
        )
        assert priced["cost_usd"] == pytest.approx(0.001, abs=1e-9)
        assert priced["cost_source"] == "provider"

    def test_groq_default_model_is_priced(self, db_session):
        """Groq's default (openai/gpt-oss-120b) no longer records $0."""
        assert calculate_cost("openai/gpt-oss-120b", 1000, 1000) == pytest.approx(
            0.00075, abs=1e-9
        )
        assert calculate_cost("gpt-oss-120b", 1000, 1000, db=db_session) == (
            pytest.approx(0.00075, abs=1e-9)
        )

    async def test_seed_covers_groq_default(self, db_session):
        """The dict seeds the registry, including the Groq default row."""
        count = await mcp_service.seed_default_models(db_session)
        assert count == 12
        rows = db_session.query(
            mcp_service.MODEL_REGISTRY, "model_name", "gpt-oss-120b"
        )
        assert len(rows) == 1
        assert rows[0]["provider"] == "groq"
        assert rows[0]["input_price_per_1k"] == pytest.approx(0.00015, abs=1e-9)
        assert rows[0]["output_price_per_1k"] == pytest.approx(0.0006, abs=1e-9)
        # Seeding twice seeds nothing: the dict is a seed, not a sync.
        assert await mcp_service.seed_default_models(db_session) == 0


class TestOneDefaultModel:
    def test_runtime_fallbacks_call_the_one_resolver(
        self, db_session, monkeypatch
    ):
        """(4) Every default-model call site goes through resolve_default_model."""
        from app.graphql.types.agent import Agent
        from app.services import guardrails, iac_service

        calls = []
        monkeypatch.setattr(
            deployment,
            "resolve_default_model",
            lambda db=None: calls.append(db) or "sentinel-model-xyz",
        )

        # Guardrails: no model given, the estimate is priced as the
        # sentinel (unpriced, so the conservative fallback rates apply:
        # 100 in tokens at $0.01/1k + 1024 out at $0.03/1k).
        cost = guardrails.estimate_call_cost_usd(
            "", [{"role": "user", "content": "x" * 400}], None
        )
        assert cost == pytest.approx(0.03172, abs=1e-9)

        # GraphQL: a row with no model renders the resolved default.
        agent = Agent.from_row({"id": "a1", "workspace_id": "w1", "name": "T"})
        assert agent.model_name == "sentinel-model-xyz"

        # IaC import: an agent with no model imports with the default.
        result = iac_service.import_iac_to_workspace(
            db_session,
            "ws-1",
            {
                "agentos_version": "1.0",
                "resources": {"agents": [{"name": "Imported", "tool_refs": []}]},
            },
        )
        assert result["success"] is True
        assert result["imported"]["agents"] == 1
        rows = db_session.query("agents", "workspace_id", "ws-1")
        assert len(rows) == 1
        assert rows[0]["model_name"] == "sentinel-model-xyz"

        assert calls, "no call site used resolve_default_model"

    def test_hardcoded_default_lives_in_one_module(self):
        """(4) The default-model literal lives only in deployment.py."""
        assert deployment.DEFAULT_MODEL == "gpt-4o"
        assert '"gpt-4o"' in (APP_DIR / "core" / "deployment.py").read_text()
        for path in MIGRATED_DEFAULT_FILES:
            assert '"gpt-4o"' not in path.read_text(), path


class TestConfigPrecedence:
    def test_default_model_precedence_env_file_saved_default(
        self, tmp_path, monkeypatch, db_session
    ):
        """(5) env beats file beats saved beats mode default, for real."""
        # Built-in mode default when nothing else sets it.
        mode = deployment.effective_mode(db_session)
        assert deployment.resolve_default_model(db_session) == (
            deployment.MODE_DEFAULTS[mode]["default_model"]
        )

        # A saved Admin-UI value beats the default.
        deployment.save_stored_settings(db_session, {"default_model": "deepseek-chat"})
        assert deployment.resolve_default_model(db_session) == "deepseek-chat"
        assert (
            deployment.get_effective_settings(db_session)["default_model"]["source"]
            == "saved"
        )

        # The config file beats the saved value.
        path = _write_yaml(tmp_path, {"default_model": "claude-3-5-sonnet"})
        monkeypatch.setattr(settings, "AGENTOS_CONFIG_FILE", path)
        deployment.reset_config_file_cache()
        assert deployment.resolve_default_model(db_session) == "claude-3-5-sonnet"
        assert (
            deployment.get_effective_settings(db_session)["default_model"]["source"]
            == "file"
        )

        # An explicit env var beats everything.
        monkeypatch.setattr(settings, "AGENTOS_DEFAULT_MODEL", "gpt-4o-mini")
        assert deployment.resolve_default_model(db_session) == "gpt-4o-mini"
        assert (
            deployment.get_effective_settings(db_session)["default_model"]["source"]
            == "env"
        )

        # Unsetting the env var drops back to the file value.
        monkeypatch.setattr(settings, "AGENTOS_DEFAULT_MODEL", "")
        assert deployment.resolve_default_model(db_session) == "claude-3-5-sonnet"
