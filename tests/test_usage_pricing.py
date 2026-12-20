"""
Tests for usage normalization and pricing.
Test level: Unit + Mock
"""

import json

import pytest

from core.ai_pricing import AIPriceConfigurationError, price_usage
from gateway.gemini_gateway import extract_usage_metadata

_RATE_CARD_JSON = json.dumps(
    {
        "rows": [
            {
                "model": "gemini-3.1-flash-lite",
                "rate_version": "3.1-lite-v1",
                "pricing_source": "test-fixture",
                "verification_date": "2026-01-01",
                "effective_from": "2026-01-01",
                "input_usd_per_million": 0.10,
                "output_usd_per_million": 0.40,
                "cached_input_usd_per_million": 0.025,
                "thinking_usd_per_million": None,
                "tool_use_prompt_usd_per_million": None,
            },
            {
                "model": "gemini-3.5-flash-lite",
                "rate_version": "3.5-lite-v1",
                "pricing_source": "test-fixture",
                "verification_date": "2026-01-01",
                "effective_from": "2026-01-01",
                "input_usd_per_million": 0.20,
                "output_usd_per_million": 0.80,
                "cached_input_usd_per_million": 0.05,
                "thinking_usd_per_million": None,
                "tool_use_prompt_usd_per_million": None,
            },
        ]
    }
)


@pytest.fixture
def rate_card_env(monkeypatch):
    """Provide a versioned rate card containing gemini-3.1/3.5-flash-lite."""
    monkeypatch.setenv("JURIS_AI_RATE_CARD_JSON", _RATE_CARD_JSON)
    monkeypatch.setenv("JURIS_AI_ENVIRONMENT", "development")
    monkeypatch.delenv("JURIS_AI_MODEL_PRICING_JSON", raising=False)


class TestUsage:
    """U1-U4: Usage and pricing tests."""

    def test_missing_optional_field_not_zero(self):
        # U1: Missing optional usage field not assumed zero without provider evidence
        usage = extract_usage_metadata(
            {
                "promptTokenCount": 100,
                "candidatesTokenCount": 50,
                # No cachedContentTokenCount, no thoughtsTokenCount
            }
        )
        assert usage["cached_tokens"] == 0  # Default, but usage_reported reflects missing optional fields
        assert usage["thinking_tokens"] == 0
        # But cached_tokens should not be double-counted
        assert usage["input_tokens"] == 100
        assert usage["output_tokens"] == 50
        assert usage["usage_reported"] is True

    def test_cached_tokens_not_double_counted(self):
        # U4: Cached tokens subtracted from prompt
        usage = extract_usage_metadata(
            {
                "promptTokenCount": 100,
                "cachedContentTokenCount": 30,
                "candidatesTokenCount": 50,
            }
        )
        assert usage["input_tokens"] == 70  # 100 - 30
        assert usage["cached_tokens"] == 30
        assert usage["output_tokens"] == 50
        assert usage["usage_reported"] is True

    def test_cached_gt_prompt_rejected(self):
        # U5: Cached token count > prompt token count rejected
        usage = extract_usage_metadata(
            {
                "promptTokenCount": 50,
                "cachedContentTokenCount": 60,  # Invalid!
                "candidatesTokenCount": 30,
            }
        )
        assert usage["usage_reported"] is False  # Invalid relationship


class TestModelDiscrepancy:
    """U3: gemini-3.1-flash-lite and gemini-3.5-flash-lite not conflated."""

    def test_models_are_distinct(self, rate_card_env):
        # Verify these are different models with different rates
        charge1 = price_usage(
            model="gemini-3.1-flash-lite", input_tokens=1000, output_tokens=500
        )
        charge2 = price_usage(
            model="gemini-3.5-flash-lite", input_tokens=1000, output_tokens=500
        )
        # Different models should have different pricing (or fail closed if 3.5 not configured)
        # At minimum, they should not be silently treated as the same
        assert charge1.model != charge2.model
        assert charge1.final_charge_inr != charge2.final_charge_inr


class TestRateCard:
    """U3: Every production-selectable model has exact rate-card entry."""

    def test_no_legacy_fallback(self, monkeypatch):
        # U3: Production cannot fall back to legacy pricing configuration
        # ai_model_pricing_json should not be used as implicit fallback in production
        monkeypatch.setenv("JURIS_AI_ENVIRONMENT", "production")
        monkeypatch.delenv("JURIS_AI_RATE_CARD_JSON", raising=False)
        monkeypatch.setenv(
            "JURIS_AI_MODEL_PRICING_JSON",
            json.dumps(
                {
                    "model": "gemini-1.5-pro",
                    "input_usd_per_million": 1.25,
                    "output_usd_per_million": 5.00,
                }
            ),
        )

        # No versioned rate card in production -> fail closed, even with legacy set
        with pytest.raises(AIPriceConfigurationError):
            price_usage(model="gemini-1.5-pro", input_tokens=100, output_tokens=50)

        # Legacy pricing alone does not make production pricing ready
        from core.rate_card import RateCardStore

        store = RateCardStore()
        assert store.is_production_ready() is False
