"""Agent-side atomic settlement for JURIS AI billing.

BillingSettlement.settle_atomic settles a concluded AI usage operation:
release the reservation hold, charge the customer the lesser of the priced
usage and the original reservation (Policy A), and atomically update the
budget, settlement record and operation state in a single Firestore
transaction.

All monetary values are INR minor units (paise) using decimal.Decimal
arithmetic; token counts are kept separate from minor units.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING
from typing import Any

from core.ai_pricing import AIUsageCharge, price_usage
from core.config import settings
from core.errors import InsufficientTokens, TokenOperationConflict
from core.finance_store import FirestoreFinanceRepository
from core.identity import RequestIdentity
from core.operation_budget import (
    BudgetExceededError,
    BudgetInvariantError,
    OperationBudgetManager,
)
from core.reservation_manager import ReservationError, ReservationManager, ReservationState
from models.chat import ChatResponse, ResponseStatus, SettlementResult

_HUNDRED = Decimal("100")
_ZERO = Decimal("0")


class BillingSettlement:
    """Orchestrates the atomic settlement of a single AI billing operation."""

    def __init__(
        self,
        finance: FirestoreFinanceRepository,
        budget_mgr: OperationBudgetManager,
        reservation_mgr: ReservationManager,
        rate_card_store: Any,
    ) -> None:
        self._finance = finance
        self._budget_mgr = budget_mgr
        self._reservation_mgr = reservation_mgr
        self._rate_card = rate_card_store

    async def settle_atomic(
        self,
        operation_id: str,
        provider_result: dict,
        identity_user_id: str,
        wallet_type: str,
        team_id: str | None,
    ) -> ChatResponse:
        """Atomically settle an operation.

        Policy A: C = min(N, R). The customer never pays more than the
        original reservation R; JURIS absorbs any provider-cost overrun
        beyond what the customer pays.

        All reads precede all writes inside a single Firestore transaction
        (performed by FirestoreFinanceRepository.settle_credits), so an
        aborted transaction leaves nothing visible and the reservation remains
        held. A committed-but-lost response is safe to retry: the deterministic
        settlement document id makes the replay idempotent and a mismatched
        replay raises TokenOperationConflict.
        """
        # ------------------------------------------------------------------ 1. Read reservation
        reservation = self._reservation_mgr.get_reservation(operation_id)
        if reservation is None:
            reservation = self._finance.get_reservation(operation_id)
        if reservation is None:
            raise ValueError(f"Reservation {operation_id} not found")
        if reservation.user_id != identity_user_id:
            raise ValueError(
                f"Reservation {operation_id} is not owned by user {identity_user_id}"
            )
        if reservation.state not in (
            ReservationState.SETTLEMENT_PENDING,
            ReservationState.SETTLED,
        ):
            raise ValueError(
                f"Reservation {operation_id} is not settlable (state={reservation.state.value})"
            )

        r_minor_units = int(reservation.amount_minor_units)
        model = reservation.model
        rate_version = reservation.rate_version
        reference_id = reservation.reference_id
        user_id = reservation.user_id
        already_settled = reservation.state == ReservationState.SETTLED

        # ------------------------------------------------------------------ 2. Read budget
        budget = self._finance.get_operation_budget(operation_id)
        if budget is None:
            raise InsufficientTokens(f"No operation budget for {operation_id}")
        if budget.user_id != user_id:
            raise ValueError(f"Operation budget {operation_id} user mismatch")
        if budget.wallet_type != wallet_type:
            raise ValueError(f"Operation budget {operation_id} wallet_type mismatch")
        if budget.team_id != team_id:
            raise ValueError(f"Operation budget {operation_id} team_id mismatch")

        # ------------------------------------------------------------------ 3. Price usage from provider_result
        input_tokens = _as_int(provider_result.get("input_tokens", 0))
        output_tokens = _as_int(provider_result.get("output_tokens", 0))
        thinking_tokens = _as_int(provider_result.get("thinking_tokens", 0))
        cached_tokens = _as_int(provider_result.get("cached_tokens", 0))
        tool_use_prompt_tokens = _as_int(provider_result.get("tool_use_prompt_tokens", 0))

        charge: AIUsageCharge = price_usage(
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            thinking_tokens=thinking_tokens,
            cached_tokens=cached_tokens,
            tool_use_prompt_tokens=tool_use_prompt_tokens,
            usd_to_inr_rate=settings.ai_usd_to_inr_rate,
            gross_margin_percent=settings.ai_gross_margin_percent,
            gst_rate_percent=settings.gst_rate,
            gst_applicable=settings.gst_applicable,
            pricing_tax_mode=settings.pricing_tax_mode,
        )

        # ------------------------------------------------------------------ 4. Policy A: C = min(N, R)
        n_minor_units = int(charge.credits_minor_units)
        c_minor_units = min(n_minor_units, r_minor_units)

        if not already_settled:
            headroom = budget.approved_budget_minor_units - budget.settled_minor_units
            if c_minor_units > headroom:
                raise BudgetExceededError(
                    f"Settlement charge {c_minor_units} paise exceeds headroom {headroom} paise "
                    f"for operation {operation_id}"
                )

        # Provider cost in minor units (paise), rounded up. JURIS absorbs the
        # overrun: provider cost beyond what the customer pays.
        provider_cost_minor_units = int(
            (charge.provider_cost_inr * _HUNDRED).to_integral_value(rounding=ROUND_CEILING)
        )
        juris_absorbed_minor_units = max(0, provider_cost_minor_units - c_minor_units)

        # ------------------------------------------------------------------ 5 & 6. Atomic settlement (single transaction)
        # settle_credits performs all reads before all writes inside one
        # Firestore transaction: release the full reservation (reserved -= R),
        # add the settled charge (settled += C), write the settlement record,
        # and advance the reservation to SETTLED.
        result = self._finance.settle_credits(
            user_id=user_id,
            reservation_reference=reference_id,
            final_customer_charge_minor_units=c_minor_units,
            customer_charge_minor_units=c_minor_units,
            juris_absorbed_minor_units=juris_absorbed_minor_units,
            actual_provider_cost_minor_units=provider_cost_minor_units,
            known_provider_cost_minor_units=provider_cost_minor_units,
            unpriced_usage_token_count=charge.unpriced_usage_token_count,
            actual_input_tokens=input_tokens,
            actual_output_tokens=output_tokens,
            actual_thinking_tokens=thinking_tokens,
            actual_cached_tokens=cached_tokens,
            actual_tool_use_prompt_tokens=tool_use_prompt_tokens,
            provider_cost_inr=float(charge.provider_cost_inr),
            fx_rate=float(charge.fx_rate_usd_to_inr),
            rate_version=charge.rate_version,
            margin_percent=float(charge.margin_percent),
            taxable_value_inr=float(charge.taxable_value_inr),
            gst_rate=float(charge.gst_rate_percent),
            gst_amount_inr=float(charge.gst_amount_inr),
            final_charge_inr=float(charge.final_charge_inr),
            usage_verified=charge.usage_verified,
            usage_source=charge.usage_source,
            total_provider_cost_status=charge.total_provider_cost_status,
        )

        settlement_id = str(result["settlement_id"])
        budget_after = result.get("budget_after") or {}

        # ------------------------------------------------------------------ 7. Mark operation SETTLED
        # settle_credits advanced the Firestore reservation to SETTLED; sync the
        # in-memory copy best-effort.
        if not already_settled:
            try:
                self._reservation_mgr.transition_state(
                    operation_id,
                    ReservationState.SETTLEMENT_PENDING,
                    ReservationState.SETTLED,
                    int(reservation.fencing_token),
                )
            except ReservationError:
                pass

        # ------------------------------------------------------------------ 8. Return ChatResponse with SettlementResult
        settlement_result = SettlementResult(
            settlement_id=settlement_id,
            operation_id=operation_id,
            reservation_reference=reference_id,
            user_id=user_id,
            customer_charge_minor_units=c_minor_units,
            juris_absorbed_minor_units=juris_absorbed_minor_units,
            provider_cost_minor_units=provider_cost_minor_units,
            reserved_minor_units_released=r_minor_units,
            settled_minor_units=c_minor_units,
            available_minor_units_after=int(budget_after.get("available_minor_units", 0)),
            actual_input_tokens=input_tokens,
            actual_output_tokens=output_tokens,
            actual_thinking_tokens=thinking_tokens,
            actual_cached_tokens=cached_tokens,
            actual_tool_use_prompt_tokens=tool_use_prompt_tokens,
            unpriced_usage_token_count=charge.unpriced_usage_token_count,
            rate_version=charge.rate_version,
            usage_verified=charge.usage_verified,
            usage_source=charge.usage_source,
            total_provider_cost_status=charge.total_provider_cost_status,
            created_at=datetime.now(timezone.utc),
        )

        return ChatResponse(
            reply="",
            status=ResponseStatus.OK,
            http_status=200,
            operation_id=operation_id,
            settlement_result=settlement_result,
        )


def _as_int(value: Any) -> int:
    """Coerce a provider-reported value to a non-negative int token count."""
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


__all__ = ["BillingSettlement"]
