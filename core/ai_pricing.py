"""AI usage pricing module for the JURIS billing system.

Prices Gemini AI usage against the versioned rate card
(``core.rate_card.RateCardStore``), applies GST/tax, and computes the customer
charge in INR together with the credit amount in minor units (paise).

All monetary calculations use :class:`decimal.Decimal`. Token counts are never
mixed with minor units. Production fails closed: an absent, malformed, expired
or model-missing rate card raises :class:`AIPriceConfigurationError`.
Hardcoded rate defaults are used only in development/test environments.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from typing import Optional

from core.rate_card import AIPriceConfigurationError, RateCardStore

logger = logging.getLogger(__name__)

_PRODUCTION_ENV = "production"
_ENVIRONMENT_ENVS = ("JURIS_AI_ENVIRONMENT", "ENVIRONMENT")

_FX_ENV = "JURIS_AI_FX_RATE_USD_TO_INR"
_MARGIN_ENV = "JURIS_AI_GROSS_MARGIN_PERCENT"
_GST_RATE_ENV = "JURIS_AI_GST_RATE_PERCENT"
_GST_APPLICABLE_ENV = "JURIS_AI_GST_APPLICABLE"
_TAX_MODE_ENV = "JURIS_AI_PRICING_TAX_MODE"
_BUFFER_BASIS_ENV = "JURIS_AI_RESERVATION_BUFFER_BASIS"

_VALID_TAX_MODES = ("exclusive", "inclusive", "none")

_ZERO = Decimal("0")
_ONE = Decimal("1")
_HUNDRED = Decimal("100")
_MILLION = Decimal("1_000_000")
_CENT = Decimal("0.01")

_USAGE_SOURCE_ESTIMATED = "estimated"


def _environment() -> str:
    for env_name in _ENVIRONMENT_ENVS:
        value = os.environ.get(env_name)
        if value:
            return value
    return "development"


def _is_production(environment: str) -> bool:
    return environment.strip().lower() == _PRODUCTION_ENV


def _to_decimal(value: Decimal | str | float | int) -> Decimal:
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise AIPriceConfigurationError(f"Invalid monetary value: {value!r}") from exc


def _opt_decimal(
    value: Optional[Decimal | str | float | int],
) -> Optional[Decimal]:
    if value is None:
        return None
    return _to_decimal(value)


def _resolve_decimal(
    value: Optional[Decimal | str | float | int],
    env_key: str,
    default: Decimal,
    is_production: bool,
    required_in_production: bool = False,
) -> Decimal:
    if value is not None:
        return _to_decimal(value)
    raw = os.environ.get(env_key)
    if raw is None or str(raw).strip() == "":
        if required_in_production and is_production:
            raise AIPriceConfigurationError(
                f"{env_key} is required in production"
            )
        logger.warning(
            "%s is not configured; using fallback default %s", env_key, default
        )
        return default
    return _to_decimal(raw)


def _resolve_bool_env(env_key: str, default: bool = False) -> bool:
    raw = os.environ.get(env_key)
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in ("true", "1", "yes", "on")


def _resolve_tax_mode(
    value: Optional[str], is_production: bool
) -> str:
    if value is not None:
        mode = str(value).strip().lower()
    else:
        raw = os.environ.get(_TAX_MODE_ENV)
        mode = str(raw).strip().lower() if raw else "exclusive"
    if mode not in _VALID_TAX_MODES:
        raise AIPriceConfigurationError(
            f"pricing_tax_mode must be one of {_VALID_TAX_MODES}, got {mode!r}"
        )
    return mode


@dataclass
class AIUsageCharge:
    """Result of pricing a single AI usage block.

    Token count fields are plain counts (never minor units). Monetary fields
    are :class:`decimal.Decimal` (INR unless noted). ``credits`` is the
    customer-facing charge rounded up to 0.01 INR; ``credits_minor_units`` is
    the same value expressed in paise.
    """

    # --- usage identity / volumes (token counts, never minor units) ---
    model: str
    input_tokens: int
    output_tokens: int

    # --- provider cost components ---
    provider_cost_usd: Decimal = field(default=_ZERO)
    provider_cost_inr: Decimal = field(default=_ZERO)

    # --- optional token volumes ---
    thinking_tokens: int = 0
    cached_tokens: int = 0
    tool_use_prompt_tokens: int = 0

    # --- commercials ---
    fx_rate_usd_to_inr: Decimal = field(default=_ZERO)
    rate_version: str = ""
    margin_percent: Decimal = field(default=_ZERO)
    sell_price_inr: Decimal = field(default=_ZERO)
    taxable_value_inr: Decimal = field(default=_ZERO)
    gst_rate_percent: Decimal = field(default=_ZERO)
    gst_amount_inr: Decimal = field(default=_ZERO)
    final_charge_inr: Decimal = field(default=_ZERO)

    # --- credits ---
    credits: Decimal = field(default=_ZERO)
    credits_minor_units: int = 0

    # --- usage verification / completeness ---
    usage_verified: bool = False
    usage_source: str = _USAGE_SOURCE_ESTIMATED
    total_provider_cost_status: str = "complete"
    known_provider_cost_inr: Decimal = field(default=_ZERO)
    unpriced_usage_token_count: int = 0


def price_usage(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    thinking_tokens: int = 0,
    cached_tokens: int = 0,
    tool_use_prompt_tokens: int = 0,
    usd_to_inr_rate: Optional[Decimal | str | float] = None,
    gross_margin_percent: Optional[Decimal | str | float] = None,
    gst_rate_percent: Optional[Decimal | str | float] = None,
    gst_applicable: bool = False,
    pricing_tax_mode: str = "exclusive",
    on_date: Optional[date] = None,
) -> AIUsageCharge:
    """Price AI usage and return a fully populated :class:`AIUsageCharge`.

    Production fails closed: the rate card must load and contain an effective
    rate for ``model`` at ``on_date`` (default ``date.today()``), otherwise
    :class:`AIPriceConfigurationError` is raised.
    """

    # ------------------------------------------------------------------ validate token volumes
    if input_tokens < 0:
        raise ValueError("input_tokens must be >= 0")
    if output_tokens < 0:
        raise ValueError("output_tokens must be >= 0")
    if thinking_tokens < 0:
        raise ValueError("thinking_tokens must be >= 0")
    if cached_tokens < 0 or cached_tokens > input_tokens:
        raise ValueError("cached_tokens must satisfy 0 <= cached_tokens <= input_tokens")
    if tool_use_prompt_tokens < 0:
        raise ValueError("tool_use_prompt_tokens must be >= 0")

    # ------------------------------------------------------------------ load rate card (fail closed in production)
    environment = _environment()
    is_production = _is_production(environment)
    store = RateCardStore()  # reads JURIS_AI_RATE_CARD_JSON; dev falls back to defaults

    timestamp: date | datetime = on_date if on_date is not None else datetime.now(timezone.utc).date()
    row = store.get_rate(model, timestamp)

    input_rate = row.input_rate()  # required
    output_rate = row.output_rate()  # required
    cached_rate = _opt_decimal(row.cached_input_usd_per_million)  # None -> unpriced
    thinking_rate = row.thinking_rate()  # explicit thinking rate or output-rate fallback
    tool_use_rate = _opt_decimal(row.tool_use_prompt_usd_per_million)  # None -> not billed

    cached_verified = cached_rate is not None
    tool_use_verified = tool_use_rate is not None

    # ------------------------------------------------------------------ resolve commercial configuration
    fx_rate = _resolve_decimal(
        usd_to_inr_rate, _FX_ENV, Decimal("1"), is_production,
        required_in_production=False,
    )
    margin = _resolve_decimal(
        gross_margin_percent, _MARGIN_ENV, _ZERO, is_production,
        required_in_production=False,
    )
    gst_rate = _resolve_decimal(
        gst_rate_percent, _GST_RATE_ENV, _ZERO, is_production,
        required_in_production=False,
    )
    tax_mode = _resolve_tax_mode(pricing_tax_mode, is_production)
    if gst_applicable is False:
        gst_applicable = _resolve_bool_env(_GST_APPLICABLE_ENV, False)

    # ------------------------------------------------------------------ provider cost (USD)
    regular_input_tokens = max(0, input_tokens - cached_tokens)

    provider_cost_usd = (
        regular_input_tokens * input_rate
        + (cached_tokens * cached_rate if cached_verified else _ZERO)
        + output_tokens * output_rate
        + thinking_tokens * thinking_rate
        + (tool_use_prompt_tokens * tool_use_rate if tool_use_verified else _ZERO)
    ) / _MILLION

    # ------------------------------------------------------------------ convert to INR and apply margin
    provider_cost_inr = provider_cost_usd * fx_rate
    margin_fraction = margin / _HUNDRED
    denominator = _ONE - margin_fraction
    if denominator <= _ZERO:
        raise AIPriceConfigurationError(
            "gross_margin_percent must be below 100 (denominator must be positive)"
        )
    sell_price_inr = provider_cost_inr / denominator

    # ------------------------------------------------------------------ tax / GST
    gst_applicable = bool(gst_applicable) and gst_rate > _ZERO
    gst_fraction = gst_rate / _HUNDRED

    if tax_mode == "exclusive":
        taxable_value_inr = sell_price_inr
        gst_amount_inr = taxable_value_inr * gst_fraction if gst_applicable else _ZERO
        final_charge_inr = taxable_value_inr + gst_amount_inr
    elif tax_mode == "inclusive":
        if gst_applicable:
            taxable_value_inr = sell_price_inr / (_ONE + gst_fraction)
            gst_amount_inr = sell_price_inr - taxable_value_inr
        else:
            taxable_value_inr = sell_price_inr
            gst_amount_inr = _ZERO
        final_charge_inr = sell_price_inr
    else:  # "none"
        taxable_value_inr = sell_price_inr
        gst_amount_inr = _ZERO
        final_charge_inr = sell_price_inr

    # ------------------------------------------------------------------ credits (round up to 0.01 INR, then to paise)
    credits = final_charge_inr.quantize(_CENT, rounding=ROUND_CEILING)
    credits_minor_units = int((credits * _HUNDRED).to_integral_value(rounding=ROUND_CEILING))

    # ------------------------------------------------------------------ cost completeness
    if not cached_verified and cached_tokens > 0:
        total_provider_cost_status = "partial"
    elif not tool_use_verified and tool_use_prompt_tokens > 0:
        total_provider_cost_status = "partial"
    else:
        total_provider_cost_status = "complete"

    # provider_cost_inr already excludes unpriced portions (cached / tool-use
    # contribute 0 when no rate exists), so it is the known priced portion.
    known_provider_cost_inr = provider_cost_inr

    unpriced_usage_token_count = 0
    if not cached_verified:
        unpriced_usage_token_count += cached_tokens
    if not tool_use_verified:
        unpriced_usage_token_count += tool_use_prompt_tokens

    return AIUsageCharge(
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        provider_cost_usd=provider_cost_usd,
        provider_cost_inr=provider_cost_inr,
        thinking_tokens=thinking_tokens,
        cached_tokens=cached_tokens,
        tool_use_prompt_tokens=tool_use_prompt_tokens,
        fx_rate_usd_to_inr=fx_rate,
        rate_version=row.rate_version,
        margin_percent=margin,
        sell_price_inr=sell_price_inr,
        taxable_value_inr=taxable_value_inr,
        gst_rate_percent=gst_rate,
        gst_amount_inr=gst_amount_inr,
        final_charge_inr=final_charge_inr,
        credits=credits,
        credits_minor_units=credits_minor_units,
        usage_verified=False,
        usage_source=_USAGE_SOURCE_ESTIMATED,
        total_provider_cost_status=total_provider_cost_status,
        known_provider_cost_inr=known_provider_cost_inr,
        unpriced_usage_token_count=unpriced_usage_token_count,
    )


def estimate_reservation_minor_units(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    thinking_tokens: int = 0,
    cached_tokens: int = 0,
    tool_use_prompt_tokens: int = 0,
    on_date: Optional[date] = None,
) -> int:
    """Estimate the reservation amount in INR minor units (paise).

    Prices the usage (tax inclusive via :func:`price_usage`) and applies the
    ``ai_reservation_buffer_basis`` setting (a percentage, default 100) to the
    final charge so the reservation covers the tax-inclusive customer charge
    plus any configured buffer. The result is rounded up to whole paise.
    """
    charge = price_usage(
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        thinking_tokens=thinking_tokens,
        cached_tokens=cached_tokens,
        tool_use_prompt_tokens=tool_use_prompt_tokens,
        on_date=on_date,
    )

    environment = _environment()
    is_production = _is_production(environment)
    buffer_basis = _resolve_decimal(
        None, _BUFFER_BASIS_ENV, _HUNDRED, is_production,
        required_in_production=False,
    )

    reserved_inr = charge.final_charge_inr * buffer_basis / _HUNDRED
    reserved_minor_units = int((reserved_inr * _HUNDRED).to_integral_value(rounding=ROUND_CEILING))
    return max(0, reserved_minor_units)


__all__ = [
    "AIUsageCharge",
    "AIPriceConfigurationError",
    "price_usage",
    "estimate_reservation_minor_units",
]
