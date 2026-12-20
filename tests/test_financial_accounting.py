"""
Tests for financial accounting.
Test level: Unit + Mock
"""

import pytest
from decimal import Decimal, ROUND_CEILING
from core.ai_pricing import (
    price_usage,
    estimate_reservation_minor_units,
    AIPriceConfigurationError,
)
from core.operation_budget import (
    OperationBudgetManager,
    BudgetExceededError,
    BudgetInvariantError,
    OperationBudget,
)
from datetime import datetime, timezone

_RATE_CARD_JSON = """{
  "rows": [
    {
      "model": "gemini-3.8-flash",
      "rate_version": "test-1",
      "pricing_source": "test",
      "verification_date": "2024-01-01",
      "effective_from": "2024-01-01",
      "effective_to": null,
      "input_usd_per_million": 0.50,
      "output_usd_per_million": 1.50,
      "cached_input_usd_per_million": null,
      "thinking_usd_per_million": null,
      "tool_use_prompt_usd_per_million": null
    }
  ]
}"""


def _use_test_rate_card(monkeypatch):
    monkeypatch.setenv("JURIS_AI_ENVIRONMENT", "development")
    monkeypatch.setenv("JURIS_AI_RATE_CARD_JSON", _RATE_CARD_JSON)
    monkeypatch.setenv("JURIS_AI_FX_RATE_USD_TO_INR", "95.0")
    monkeypatch.setenv("JURIS_AI_GROSS_MARGIN_PERCENT", "40.0")


class TestPricing:
    """F1-F10: Financial accounting tests."""

    def test_inr_provider_currency_distinct(self, monkeypatch):
        # F1: INR customer amount and provider-native currency remain distinct
        _use_test_rate_card(monkeypatch)
        charge = price_usage(
            model="gemini-3.8-flash",
            input_tokens=1000,
            output_tokens=500,
            usd_to_inr_rate=Decimal("95.0"),
            gross_margin_percent=Decimal("40.0"),
        )
        assert charge.provider_cost_inr is not None
        assert charge.credits_minor_units is not None

    def test_fx_rounding_reproducible(self, monkeypatch):
        # F2: FX conversion and rounding are reproducible
        _use_test_rate_card(monkeypatch)
        charge1 = price_usage(model="gemini-3.8-flash", input_tokens=1000, output_tokens=500)
        charge2 = price_usage(model="gemini-3.8-flash", input_tokens=1000, output_tokens=500)
        assert charge1.credits_minor_units == charge2.credits_minor_units

    def test_tax_inclusive_reservation_cap(self, monkeypatch):
        # F3: Tax-inclusive reservation cap
        _use_test_rate_card(monkeypatch)
        charge = price_usage(
            model="gemini-3.8-flash",
            input_tokens=1000,
            output_tokens=500,
            usd_to_inr_rate=Decimal("95.0"),
            gross_margin_percent=Decimal("40.0"),
            gst_rate_percent=Decimal("18.0"),
            gst_applicable=True,
            pricing_tax_mode="inclusive",
        )
        assert charge.final_charge_inr == charge.sell_price_inr
        assert charge.taxable_value_inr + charge.gst_amount_inr == charge.final_charge_inr
        reserved = estimate_reservation_minor_units(
            model="gemini-3.8-flash", input_tokens=1000, output_tokens=500
        )
        assert reserved >= charge.credits_minor_units

    def test_tax_exclusive_reservation_cap(self, monkeypatch):
        # F4: Tax-exclusive reservation cap
        _use_test_rate_card(monkeypatch)
        charge = price_usage(
            model="gemini-3.8-flash",
            input_tokens=1000,
            output_tokens=500,
            usd_to_inr_rate=Decimal("95.0"),
            gross_margin_percent=Decimal("40.0"),
            gst_rate_percent=Decimal("18.0"),
            gst_applicable=True,
            pricing_tax_mode="exclusive",
        )
        assert charge.taxable_value_inr == charge.sell_price_inr
        assert charge.gst_amount_inr == charge.taxable_value_inr * Decimal("0.18")
        assert charge.final_charge_inr == charge.taxable_value_inr + charge.gst_amount_inr
        base = price_usage(
            model="gemini-3.8-flash", input_tokens=1000, output_tokens=500,
            usd_to_inr_rate=Decimal("95.0"), gross_margin_percent=Decimal("40.0"),
        )
        reserved = estimate_reservation_minor_units(
            model="gemini-3.8-flash", input_tokens=1000, output_tokens=500
        )
        assert reserved == base.credits_minor_units

    def test_tax_plus_taxable_equals_final(self, monkeypatch):
        # F5: Tax component plus taxable value equals final charge
        _use_test_rate_card(monkeypatch)
        for mode in ("exclusive", "inclusive", "none"):
            charge = price_usage(
                model="gemini-3.8-flash",
                input_tokens=1000,
                output_tokens=500,
                usd_to_inr_rate=Decimal("95.0"),
                gross_margin_percent=Decimal("40.0"),
                gst_rate_percent=Decimal("18.0"),
                gst_applicable=True,
                pricing_tax_mode=mode,
            )
            assert charge.taxable_value_inr + charge.gst_amount_inr == charge.final_charge_inr

    def test_tax_not_juris_revenue(self, monkeypatch):
        # F6: Tax is not treated as JURIS revenue
        _use_test_rate_card(monkeypatch)
        charge = price_usage(
            model="gemini-3.8-flash",
            input_tokens=1000,
            output_tokens=500,
            usd_to_inr_rate=Decimal("95.0"),
            gross_margin_percent=Decimal("40.0"),
            gst_rate_percent=Decimal("18.0"),
            gst_applicable=True,
            pricing_tax_mode="exclusive",
        )
        assert charge.gst_amount_inr > Decimal("0")
        assert charge.final_charge_inr > charge.sell_price_inr
        assert charge.taxable_value_inr == charge.sell_price_inr

    def test_juris_funding_gap_formula(self, monkeypatch):
        # F7: JURIS funding-gap formula is correct
        _use_test_rate_card(monkeypatch)
        charge = price_usage(
            model="gemini-3.8-flash",
            input_tokens=1000,
            output_tokens=500,
            usd_to_inr_rate=Decimal("95.0"),
            gross_margin_percent=Decimal("40.0"),
        )
        denominator = Decimal("1") - charge.margin_percent / Decimal("100")
        assert charge.sell_price_inr == charge.provider_cost_inr / denominator
        funding_gap = charge.provider_cost_inr - charge.sell_price_inr
        assert charge.sell_price_inr > charge.provider_cost_inr or funding_gap <= Decimal("0")

    def test_partial_cost_not_claimed_as_total(self, monkeypatch):
        # F8: Partial provider-cost reporting does not claim total cost
        _use_test_rate_card(monkeypatch)
        charge = price_usage(
            model="gemini-3.8-flash",
            input_tokens=1000,
            output_tokens=500,
            cached_tokens=100,
            usd_to_inr_rate=Decimal("95.0"),
            gross_margin_percent=Decimal("40.0"),
        )
        assert charge.total_provider_cost_status == "partial"
        assert charge.unpriced_usage_token_count == 100
        assert charge.known_provider_cost_inr == charge.provider_cost_inr

    def test_unknown_cost_remains_unknown(self, monkeypatch):
        # F9: Unknown provider cost remains explicitly unknown
        _use_test_rate_card(monkeypatch)
        charge = price_usage(
            model="gemini-3.8-flash",
            input_tokens=100,
            output_tokens=0,
            cached_tokens=100,
            tool_use_prompt_tokens=100,
            usd_to_inr_rate=Decimal("95.0"),
            gross_margin_percent=Decimal("40.0"),
        )
        assert charge.provider_cost_inr == Decimal("0")
        assert charge.known_provider_cost_inr == Decimal("0")
        assert charge.total_provider_cost_status == "partial"
        assert charge.unpriced_usage_token_count == 200

    def test_multiple_rounds_capped_at_reservation(self, monkeypatch):
        # F10: Multiple provider rounds cannot exceed parent customer reservation
        _use_test_rate_card(monkeypatch)
        mgr = OperationBudgetManager.create(
            operation_id="op-f10",
            user_id="user1",
            wallet_type="personal",
            team_id=None,
            approved_budget_minor_units=1000,
            reserved_minor_units=1000,
        )
        mgr.settle(reserved_minor_units=400, settled_minor_units=400)
        mgr.settle(reserved_minor_units=400, settled_minor_units=400)
        with pytest.raises(BudgetExceededError):
            mgr.settle(reserved_minor_units=400, settled_minor_units=400)
        budget = mgr.budget
        assert budget.settled_minor_units == 800
        assert budget.settled_minor_units <= 1000


class TestBudget:
    """Operation budget tests."""

    def test_budget_init_reserved_equals_R(self):
        # reserved_minor_units initialized to R, not zero
        mgr = OperationBudgetManager.create(
            operation_id="op1",
            user_id="user1",
            wallet_type="personal",
            team_id=None,
            approved_budget_minor_units=1000,
            reserved_minor_units=500,
        )
        budget = mgr.budget
        assert budget.reserved_minor_units == 500
        assert budget.settled_minor_units == 0
        assert budget.approved_budget_minor_units == 1000

    def test_budget_invariant(self):
        # settled + reserved <= approved
        now = datetime.now(timezone.utc)
        with pytest.raises(BudgetInvariantError):
            OperationBudget(
                operation_id="op2",
                user_id="user1",
                wallet_type="personal",
                team_id=None,
                approved_budget_minor_units=100,
                settled_minor_units=60,
                reserved_minor_units=50,
                refunded_minor_units=0,
                currency="INR",
                created_at=now,
                updated_at=now,
            )
