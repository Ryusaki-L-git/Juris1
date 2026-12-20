"""
models/chat.py — LED ↔ JURIS API contract for the /chat endpoint.

ChatRequest  — what LED Flutter sends to JURIS.
ChatResponse — what JURIS returns to LED Flutter.

Design rules:
  - All fields are typed and documented.
  - No AI provider types leak into this contract.
  - LED must not need to change when JURIS switches model providers.
  - The contract is stable; internals change behind it.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from models.context import RequestContext
from models.ai import AIConfigRequest


class ChatRequest(BaseModel):
    """
    A request from LED Flutter to JURIS.

    Fields:
        message         — The user's natural language message.
        session_id      — LED's identifier for the current conversation.
                          Used for context threading; not an auth token.
                          Defaults to a generated UUID if omitted.
        context         — Structured LED context (screen, case, item, history).
                          Optional — JURIS functions with or without it, but
                          accuracy improves when LED provides context.
    """

    message: str = Field(..., min_length=1, max_length=8000)
    session_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    context: RequestContext = Field(default_factory=RequestContext)
    client_version: str | None = Field(default=None, description="LED client application version.")
    confirmed_action_ids: list[str] = Field(default_factory=list, description="Server-issued IDs for write actions explicitly approved by the user.")
    billing_source: Literal["personal", "team"] | None = Field(default=None, description="Explicit personal/team wallet choice for this request when the user selected ask-before-charge.")
    ai: AIConfigRequest | None = Field(default=None, description="Optional provider/model preference. Credentials are never carried here.")
    billing_confirmation_token: str | None = Field(
        default=None,
        max_length=128,
        description="Single-use server-issued approval for the estimated JURIS AI Credit budget.",
    )


class ResponseStatus(str):
    """
    Machine-readable status codes LED can act on.
    Using plain strings rather than an Enum keeps the contract stable
    when new statuses are added.
    """

    OK = "ok"
    CLARIFICATION_NEEDED = "clarification_needed"
    PERMISSION_DENIED = "permission_denied"
    CONTEXT_MISSING = "context_missing"
    UNAUTHENTICATED = "unauthenticated"
    UNAVAILABLE = "unavailable"
    CONFIRMATION_REQUIRED = "confirmation_required"
    BILLING_SOURCE_REQUIRED = "billing_source_required"


class BillingQuote(BaseModel):
    """
    A server-issued, single-use quote for JURIS AI Credit usage.

    Returned when the client must confirm billing before JURIS invokes the
    model provider. The quote binds the estimated budget to the exact request
    content so it cannot be reused with a modified request.
    """

    quote_token: str = Field(..., description="Single-use server-issued approval token.")
    estimated_credits: float = Field(..., description="Estimated JURIS Credits for this request.")
    max_credits: float = Field(..., description="Maximum JURIS Credits that may be charged.")
    expires_in_seconds: int = Field(..., description="Seconds until the quote expires.")
    operation_id: str = Field(..., description="Unique operation identifier for idempotent retries.")


class SettlementResult(BaseModel):
    """
    The outcome of an atomic AI billing settlement.

    All monetary amounts are INR minor units (paise). Token counts are stored
    as plain counts and are never mixed with minor units.
    """

    settlement_id: str = Field(..., description="Deterministic settlement document id.")
    operation_id: str = Field(..., description="Billing operation identifier.")
    reservation_reference: str = Field(..., description="Reference to the originating reservation.")
    user_id: str = Field(..., description="User the charge was applied to.")
    customer_charge_minor_units: int = Field(
        ..., ge=0, description="Amount charged to the customer, INR paise."
    )
    juris_absorbed_minor_units: int = Field(
        ..., ge=0, description="Provider-cost overrun absorbed by JURIS, INR paise."
    )
    provider_cost_minor_units: int | None = Field(
        default=None, ge=0, description="Known provider cost, INR paise."
    )
    reserved_minor_units_released: int = Field(
        ..., ge=0, description="Reservation hold released, INR paise."
    )
    settled_minor_units: int = Field(
        ..., ge=0, description="Amount settled to the customer, INR paise."
    )
    available_minor_units_after: int = Field(
        ..., ge=0, description="Budget headroom remaining after settlement, INR paise."
    )
    actual_input_tokens: int = Field(default=0, ge=0)
    actual_output_tokens: int = Field(default=0, ge=0)
    actual_thinking_tokens: int = Field(default=0, ge=0)
    actual_cached_tokens: int = Field(default=0, ge=0)
    actual_tool_use_prompt_tokens: int = Field(default=0, ge=0)
    unpriced_usage_token_count: int = Field(default=0, ge=0)
    rate_version: str = Field(default="")
    usage_verified: bool = Field(default=False)
    usage_source: str = Field(default="estimated")
    total_provider_cost_status: str = Field(default="unavailable")
    created_at: datetime


class ChatResponse(BaseModel):
    """
    JURIS's response to LED Flutter.

    Fields:
        reply           — The natural language reply to show the user.
                          Empty string if JURIS cannot produce a reply.
        status          — Machine-readable outcome code (see ResponseStatus).
                          This is the *application* status, distinct from the
                          HTTP status code carried in `http_status`.
        http_status     — The HTTP status code for this response.
                          200 for all business outcomes; 401/403 for auth.
        session_id      — Echoed back so LED can match response to session.
        operation_id    — Billing operation identifier for idempotent retries.
                          Present when a billing quote or settlement is involved.
        suggested_action — Optional structured hint for LED to act on
                          (e.g. open a case screen, show a document).
                          Shape is intentionally flexible for now.
        billing_quote   — Populated when billing confirmation is required
                          before provider invocation (Phase A).
        settlement_result — Populated when an atomic settlement was performed.
        debug           — Internal debug info, only populated when
                          settings.debug is True.  Never shown to the user.
    """

    reply: str = ""
    status: str = ResponseStatus.OK
    http_status: int = 200
    session_id: str = ""
    operation_id: str | None = None
    suggested_action: dict | None = None
    billing_quote: BillingQuote | None = None
    settlement_result: SettlementResult | None = None
    debug: dict | None = None
