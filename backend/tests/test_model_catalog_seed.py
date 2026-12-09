"""Bug 15: the seeded model catalog must be deterministic.

Two sessions saw two different 12-model catalogues: the old seed only
ran when the registry was empty (so whatever an older deploy seeded
stayed forever) while the empty-registry fallback returned a different
hardcoded set. The seed is now an idempotent upsert of ONE canonical
catalog, and the fallback returns that same set.
"""

import pytest

from app.core.db import stamp
from app.services import mcp_service
from app.services.model_pricing import CANONICAL_DEFAULT_MODELS, MODEL_PRICING

CANONICAL_NAMES = [e["model_name"] for e in CANONICAL_DEFAULT_MODELS]


def _row(provider, model_name, input_price=0.001, output_price=0.002,
         context=128000, is_active=True, is_deprecated=False):
    return {
        "provider": provider,
        "model_name": model_name,
        "input_price_per_1k": input_price,
        "output_price_per_1k": output_price,
        "context_window": context,
        "max_output_tokens": 8192,
        "is_active": is_active,
        "is_deprecated": is_deprecated,
        "capabilities": ["chat"],
        "description": None,
        "registry_metadata": None,
    }


class TestCanonicalSeed:
    async def test_seed_writes_canonical_set_and_second_seed_is_zero(self, db_session):
        assert await mcp_service.seed_default_models(db_session) == 12
        rows = db_session.query(mcp_service.MODEL_REGISTRY)
        assert sorted(r["model_name"] for r in rows) == sorted(CANONICAL_NAMES)
        # Every canonical model is priced from the one price table.
        for row in rows:
            price = MODEL_PRICING[row["model_name"]]
            assert row["input_price_per_1k"] == pytest.approx(price["input"], abs=1e-9)
            assert row["output_price_per_1k"] == pytest.approx(price["output"], abs=1e-9)
        assert await mcp_service.seed_default_models(db_session) == 0
        assert db_session.count(mcp_service.MODEL_REGISTRY) == 12

    async def test_seed_converges_an_old_catalog(self, db_session):
        """A registry seeded by the old set converges to the canonical one.

        Old rows stay (never delete what a user may rely on), the retired
        Groq model is deprecated, a provider-prefixed spelling is healed
        to the canonical row, and a custom row is untouched.
        """
        for row in [
            _row("openai", "gpt-4-turbo", 0.01, 0.03),
            _row("openai", "gpt-3.5-turbo", 0.0005, 0.0015),
            _row("anthropic", "claude-3-5-sonnet", 0.003, 0.015),
            _row("google", "gemini-1.5-pro", 0.00125, 0.005),
            _row("openai", "gpt-4o", 0.0025, 0.01),
            # Stale price + provider-prefixed spelling, as seen live.
            _row("openai", "openai/gpt-oss-120b", 0.009, 0.009),
            # Retired by Groq 2026-08-16: must leave the catalogue.
            _row("groq", "llama-3.3-70b-versatile", 0.00059, 0.00079),
            # A genuinely custom row: hands off.
            _row("custom", "my-custom-model", 0.005, 0.005),
        ]:
            db_session.add(mcp_service.MODEL_REGISTRY, stamp(dict(row)))

        added = await mcp_service.seed_default_models(db_session)
        # 12 canonical - 2 already present (gpt-4o, gpt-oss-120b) = 10 added.
        assert added == 10
        # Second seed converges: nothing more to add.
        assert await mcp_service.seed_default_models(db_session) == 0

        rows = db_session.query(mcp_service.MODEL_REGISTRY)
        by_name = {r["model_name"]: r for r in rows}
        # Canonical set present exactly once each, with canonical prices.
        for name in CANONICAL_NAMES:
            assert name in by_name, f"missing canonical model {name}"
        assert len([r for r in rows if r["model_name"] in CANONICAL_NAMES]) == 12
        gpt_oss = by_name["gpt-oss-120b"]
        assert gpt_oss["provider"] == "groq"
        assert gpt_oss["input_price_per_1k"] == pytest.approx(0.00015, abs=1e-9)
        # No provider-prefixed duplicate spelling survives.
        assert "openai/gpt-oss-120b" not in by_name
        # Retired model deprecated, so get_available_models hides it.
        assert by_name["llama-3.3-70b-versatile"]["is_deprecated"] is True
        # Old rows and the custom row are untouched.
        assert by_name["gpt-4-turbo"]["input_price_per_1k"] == pytest.approx(0.01, abs=1e-9)
        assert by_name["my-custom-model"]["provider"] == "custom"
        available = await mcp_service.get_available_models(db_session)
        available_names = [r["model_name"] for r in available]
        assert "llama-3.3-70b-versatile" not in available_names
        assert "my-custom-model" in available_names

    async def test_seed_refreshes_stale_canonical_prices(self, db_session):
        db_session.add(
            mcp_service.MODEL_REGISTRY,
            stamp(_row("openai", "gpt-5", 9.99, 9.99)),
        )
        assert await mcp_service.seed_default_models(db_session) == 11
        rows = db_session.query(mcp_service.MODEL_REGISTRY, "model_name", "gpt-5")
        assert len(rows) == 1
        assert rows[0]["input_price_per_1k"] == pytest.approx(
            MODEL_PRICING["gpt-5"]["input"], abs=1e-9
        )

    async def test_fallback_matches_seeded_catalog(self, db_session):
        """The empty-registry fallback and the seeded registry agree."""
        fallback = mcp_service.canonical_fallback_models()
        assert [m["model_name"] for m in fallback] == CANONICAL_NAMES
        assert [m["provider"] for m in fallback] == [
            e["provider"] for e in CANONICAL_DEFAULT_MODELS
        ]
        await mcp_service.seed_default_models(db_session)
        seeded = await mcp_service.get_available_models(db_session)
        assert sorted(r["model_name"] for r in seeded) == sorted(
            m["model_name"] for m in fallback
        )
        seeded_by_name = {r["model_name"]: r for r in seeded}
        for entry in fallback:
            row = seeded_by_name[entry["model_name"]]
            assert row["provider"] == entry["provider"]
            assert row["input_price_per_1k"] == pytest.approx(
                entry["input_price_per_1k"], abs=1e-9
            )
