"""Token ledger models for the JURIS billing system.

Immutable ledger entries record every token debit/credit together with optional
Gemini AI billing details. Historical entries lack the billing detail fields;
they remain None for old records.

Token counts (input_tokens, output_tokens, thinking_tokens, cached_tokens,
tool_use_prompt_tokens) are stored as separate token count fields and are NEVER
stored in ``*_minor_units`` fields.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class TokenLedgerEntry(BaseModel):
    """Immutable ledger entry for a token mutation.

    All billing detail fields are optional and default to None so historical
    ledger entries remain valid without them.
    """

    model_config = ConfigDict(frozen=True)

    entry_id: str = Field(..., description="Stable server-side ledger entry identity")
    user_id: str = Field(..., description="User the entry belongs to")
    team_id: Optional[str] = Field(
        None, description="Team the entry belongs to, when billed to a team"
    )
    transaction_id: str = Field(
        ..., description="Idempotency key for the originating transaction"
    )
    amount_minor_units: int = Field(
        ...,
        description="Signed amount in minor units (positive for credit, negative for debit)",
    )
    balance_after_minor_units: int = Field(
        ..., description="Balance after the mutation in minor units"
    )
    created_at: datetime = Field(..., description="When the entry was recorded")
    billing_source: Optional[Literal["personal", "team"]] = Field(
        None, description="Whether the charge was personal or team billed"
    )

    # --- Gemini AI billing detail fields (all optional, default None) ---

    model: Optional[str] = Field(
        None, description="Gemini model used (e.g. gemini-1.5-pro)"
    )
    provider: Optional[str] = Field(
        None, description="Provider name; always \"gemini\" for AI usage"
    )
    rate_version: Optional[str] = Field(
        None, description="Rate card version used to price the usage"
    )
    input_tokens: Optional[int] = Field(
        None, description="Prompt input token count"
    )
    output_tokens: Optional[int] = Field(
        None, description="Generated output token count"
    )
    thinking_tokens: Optional[int] = Field(
        None, description="Thinking token count"
    )
    cached_tokens: Optional[int] = Field(
        None, description="Cached input token count"
    )
    tool_use_prompt_tokens: Optional[int] = Field(
        None, description="Tool use prompt token count"
    )
    provider_cost_inr: Optional[float] = Field(
        None, description="Provider cost in INR (Decimal-equivalent stored as float)"
    )
    fx_rate_usd_to_inr: Optional[float] = Field(
        None, description="FX rate used to convert USD to INR"
    )
    margin_percent: Optional[float] = Field(
        None, description="JURIS margin applied to provider cost, in percent"
    )
    taxable_value_inr: Optional[float] = Field(
        None, description="Taxable value in INR before GST"
    )
    gst_rate_percent: Optional[float] = Field(
        None, description="GST rate applied, in percent"
    )
    gst_amount_inr: Optional[float] = Field(
        None, description="GST amount in INR"
    )
    final_charge_inr: Optional[float] = Field(
        None, description="Final charge to the customer in INR"
    )
    usage_verified: Optional[bool] = Field(
        None, description="Whether provider-reported usage was verified"
    )
    usage_source: Optional[
        Literal["provider_reported", "estimated", "unverified"]
    ] = Field(None, description="Source of the usage figures")
    total_provider_cost_status: Optional[
        Literal["complete", "partial", "unavailable"]
    ] = Field(None, description="Completeness of the total provider cost")
    customer_charge_minor_units: Optional[int] = Field(
        None, description="Amount charged to the customer in minor units"
    )
    juris_absorbed_minor_units: Optional[int] = Field(
        None, description="Amount absorbed by JURIS in minor units"
    )
    reservation_reference: Optional[str] = Field(
        None, description="Reference to the originating reservation"
    )
    settlement_reference: Optional[str] = Field(
        None, description="Reference to the settlement record"
    )


class TokenMutationResult(BaseModel):
    """Result of applying a token mutation."""

    entry: TokenLedgerEntry
    duplicate: bool = Field(
        False, description="True when the mutation was a no-op duplicate"
    )