"""
Tests for the versioned AI rate card.
Test level: Unit
"""

import json
from decimal import Decimal
import pytest
from core.rate_card import RateCardStore, AIPriceConfigurationError, VersionedRateCardRow


class TestRateCardStore:
    def test_dev_defaults_contain_known_models(self):
        store = RateCardStore()
        pro = store.get_rate("gemini-1.5-pro", "2024-06-01")
        flash = store.get_rate("gemini-1.5-flash", "2024-06-01")
        assert pro.rate_version
        assert flash.rate_version
        assert pro.input_rate() > 0
        assert flash.output_rate() > 0

    def test_missing_model_raises(self):
        store = RateCardStore()
        with pytest.raises(AIPriceConfigurationError):
            store.get_rate("gemini-3.8-flash", "2024-06-01")

    def test_custom_rate_card(self, monkeypatch):
        payload = json.dumps({
            "rows": [{
                "model": "gemini-3.8-flash",
                "rate_version": "custom-1",
                "pricing_source": "test",
                "verification_date": "2024-01-01",
                "effective_from": "2024-01-01",
                "effective_to": None,
                "input_usd_per_million": 0.50,
                "output_usd_per_million": 1.50,
            }]
        })
        monkeypatch.setenv("JURIS_AI_RATE_CARD_JSON", payload)
        monkeypatch.setenv("JURIS_AI_ENVIRONMENT", "development")
        store = RateCardStore()
        row = store.get_rate("gemini-3.8-flash", "2024-06-01")
        assert row.rate_version == "custom-1"
        assert row.input_rate() == Decimal("0.5")
        assert row.output_rate() == Decimal("1.5")

    def test_effective_range_boundaries(self):
        payload = json.dumps({
            "rows": [{
                "model": "gemini-1.5-flash",
                "rate_version": "bound-1",
                "pricing_source": "test",
                "verification_date": "2024-01-01",
                "effective_from": "2024-01-01",
                "effective_to": "2024-07-01",
                "input_usd_per_million": 0.10,
                "output_usd_per_million": 0.20,
            }]
        })
        import os
        os.environ["JURIS_AI_RATE_CARD_JSON"] = payload
        os.environ["JURIS_AI_ENVIRONMENT"] = "development"
        try:
            store = RateCardStore()
            assert store.get_rate("gemini-1.5-flash", "2024-06-01").rate_version == "bound-1"
            try:
                store.get_rate("gemini-1.5-flash", "2024-07-01")
                assert False, "expected no rate after effective_to"
            except AIPriceConfigurationError:
                pass
            try:
                store.get_rate("gemini-1.5-flash", "2023-12-31")
                assert False, "expected no rate before effective_from"
            except AIPriceConfigurationError:
                pass
        finally:
            os.environ.pop("JURIS_AI_RATE_CARD_JSON", None)
            os.environ.pop("JURIS_AI_ENVIRONMENT", None)

    def test_malformed_json_production_raises(self, monkeypatch):
        monkeypatch.setenv("JURIS_AI_ENVIRONMENT", "production")
        monkeypatch.setenv("JURIS_AI_RATE_CARD_JSON", "{not json")
        store = RateCardStore()
        with pytest.raises(AIPriceConfigurationError):
            store.get_rate("gemini-1.5-flash", "2024-06-01")

    def test_compute_cost(self):
        row = VersionedRateCardRow(
            model="gemini-1.5-pro",
            rate_version="v1",
            pricing_source="test",
            verification_date="2024-01-01",
            effective_from="2024-01-01",
            effective_to=None,
            input_usd_per_million=1.25,
            output_usd_per_million=5.00,
            cached_input_usd_per_million=0.3125,
            thinking_usd_per_million=None,
            tool_use_prompt_usd_per_million=None,
        )
        cost = row.compute_cost(input_tokens=1_000_000, output_tokens=1_000_000)
        assert cost == Decimal("6.25")
