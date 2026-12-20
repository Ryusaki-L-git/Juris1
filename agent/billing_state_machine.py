"""Canonical billing state machine for JURIS AI credit billing.

Implements the quote -> confirm -> provider invocation -> settlement flow
with fenced reservation transitions, atomic budget settlement, idempotent
recovery, and pre-invocation failure release. All monetary amounts are INR
minor units (paise); token counts are kept separate from minor units.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING
from typing import Any, Optional

from core.ai_pricing import AIPriceConfigurationError, estimate_reservation_minor_units, price_usage
from core.config import settings
from core.errors import InsufficientTokens, TokenOperationConflict
from core.finance_store import FirestoreFinanceRepository
from core.identity import RequestIdentity
from core.operation_budget import (
    BudgetExceededError,
    BudgetInvariantError,
    OperationBudgetManager,
)
from core.quote_manager import QuoteManager
from core.reservation_manager import (
    ReservationError,
    ReservationManager,
    ReservationState,
)
from core.rate_card import RateCardStore
from gateway.gemini_gateway import GeminiGateway
from models.chat import (
    BillingQuote,
    ChatRequest,
    ChatResponse,
    ResponseStatus,
    SettlementResult,
)

_HUNDRED = Decimal("100")
_ZERO = Decimal("0")
_LEASE_TTL_MINUTES = 10

logger = logging.getLogger(__name__)


class BillingStateMachine:
    """Canonical billing state machine for JURIS AI credit billing."""

    def __init__(
        self,
        reservation_mgr: ReservationManager,
        budget_mgr: OperationBudgetManager,
        finance: FirestoreFinanceRepository,
        quote_store: QuoteManager,
    ) -> None:
        self._reservation_mgr = reservation_mgr
        self._budget_mgr = budget_mgr
        self._finance = finance
        self._quote_store = quote_store
        self._rate_card = RateCardStore()
        self._gateway = GeminiGateway(
            api_key=settings.effective_gemini_api_key,
            model=settings.effective_gemini_model,
            timeout_seconds=int(settings.model_timeout),
        )
        self._pending_quotes: dict[str, str] = {}
        self._pending_lock = threading.RLock()

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _resolve_user_id(identity: RequestIdentity) -> str:
        user = identity.user
        if isinstance(user, dict):
            return str(user.get("user_id") or "")
        user_id = getattr(user, "user_id", None) or getattr(user, "id", None)
        if user_id is None:
            return str(user) if user is not None else ""
        return str(user_id)

    @staticmethod
    def _worker_id(identity: RequestIdentity) -> str:
        return identity.request_id or str(uuid.uuid4())

    @staticmethod
    def _estimate_input_tokens(message: str) -> int:
        return max(1, len(message) // 4)

    @staticmethod
    def _minor_units(value: Decimal) -> int:
        return int((value * _HUNDRED).to_integral_value(rounding=ROUND_CEILING))

    @staticmethod
    def _settlement_id(user_id: str, reference_id: str) -> str:
        return hashlib.sha256(
            f"{user_id}:{reference_id}:settlement".encode("utf-8")
        ).hexdigest()

    def _get_reservation(self, operation_id: str):
        record = self._reservation_mgr.get_reservation(operation_id)
        if record is None:
            record = self._finance.get_reservation(operation_id)
        return record

    @staticmethod
    def _extract_usage(provider_result: dict[str, Any]) -> dict[str, Any]:
        raw = provider_result if isinstance(provider_result, dict) else {}
        raw_metadata = raw.get("raw_metadata", {})
        usage = raw_metadata.get("usage", {}) if isinstance(raw_metadata, dict) else {}
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        thinking_tokens = int(usage.get("thinking_tokens") or 0)
        cached_tokens = int(usage.get("cached_tokens") or 0)
        tool_use_prompt_tokens = int(usage.get("tool_use_prompt_tokens") or 0)
        usage_reported = bool(usage.get("usage_reported"))
        zero_evidence = (
            usage_reported
            and input_tokens == 0
            and output_tokens == 0
            and thinking_tokens == 0
        )
        return {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "thinking_tokens": thinking_tokens,
            "cached_tokens": cached_tokens,
            "tool_use_prompt_tokens": tool_use_prompt_tokens,
            "usage_reported": usage_reported,
            "usage_evidence": zero_evidence,
            "usage_verified": usage_reported,
            "usage_source": "provider_reported" if usage_reported else "estimated",
        }

    def _settlement_result(
        self,
        settlement: Any,
        reservation: Any,
        budget: Optional[Any],
        operation_id: str,
        reference_id: str,
        user_id: str,
    ) -> SettlementResult:
        available = 0
        if budget is not None:
            if isinstance(budget, dict):
                available = int(budget.get("available_minor_units", 0))
            else:
                available = int(budget.available_minor_units)
        released = int(reservation.amount_minor_units)
        return SettlementResult(
            settlement_id=settlement.settlement_id,
            operation_id=operation_id,
            reservation_reference=reference_id,
            user_id=user_id,
            customer_charge_minor_units=int(settlement.customer_charge_minor_units),
            juris_absorbed_minor_units=int(settlement.juris_absorbed_minor_units),
            provider_cost_minor_units=(
                int(settlement.actual_provider_cost_minor_units)
                if settlement.actual_provider_cost_minor_units is not None
                else None
            ),
            reserved_minor_units_released=released,
            settled_minor_units=int(settlement.customer_charge_minor_units),
            available_minor_units_after=available,
            actual_input_tokens=int(settlement.actual_input_tokens),
            actual_output_tokens=int(settlement.actual_output_tokens),
            actual_thinking_tokens=int(settlement.actual_thinking_tokens),
            actual_cached_tokens=int(settlement.actual_cached_tokens),
            actual_tool_use_prompt_tokens=int(settlement.actual_tool_use_prompt_tokens),
            unpriced_usage_token_count=int(settlement.unpriced_usage_token_count),
            rate_version=settlement.rate_version,
            usage_verified=bool(settlement.usage_verified),
            usage_source=settlement.usage_source,
            total_provider_cost_status=settlement.total_provider_cost_status,
            created_at=settlement.created_at,
        )

    def _settlement_chat_response(
        self,
        settlement: Any,
        reservation: Any,
        budget: Optional[Any],
        operation_id: str,
    ) -> ChatResponse:
        result = self._settlement_result(
            settlement,
            reservation,
            budget,
            operation_id,
            reservation.reference_id,
            reservation.user_id,
        )
        return ChatResponse(
            reply="",
            status=ResponseStatus.OK,
            http_status=200,
            operation_id=operation_id,
            settlement_result=result,
        )

    # ------------------------------------------------------------------ phase A: quote

    async def handle_quote_phase(self, request: ChatRequest, identity: RequestIdentity) -> ChatResponse:
        user_id = self._resolve_user_id(identity)
        if not user_id:
            raise ValueError("Unauthenticated request")
        wallet_type = request.billing_source or "personal"
        team_id: Optional[str] = None
        if wallet_type == "team":
            team_id = getattr(identity, "team_id", None)

        model = settings.effective_gemini_model
        input_tokens = self._estimate_input_tokens(request.message)
        output_tokens = settings.ai_max_output_tokens

        if settings.is_production and not self._rate_card.is_production_ready():
            raise AIPriceConfigurationError("AI rate card is not configured for production")

        charge = price_usage(
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            usd_to_inr_rate=settings.ai_usd_to_inr_rate,
            gross_margin_percent=settings.ai_gross_margin_percent,
            gst_rate_percent=settings.gst_rate,
            gst_applicable=settings.gst_applicable,
            pricing_tax_mode=settings.pricing_tax_mode.upper(),
        )

        reserved_minor_units = estimate_reservation_minor_units(
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

        message_identity = hashlib.sha256(request.message.encode("utf-8")).hexdigest()
        quote_record, raw_token = self._quote_store.create_quote(
            user_id=user_id,
            session_id=request.session_id,
            message_identity=message_identity,
            model=model,
            wallet_type=wallet_type,
            team_id=team_id,
            approved_max_debit_minor_units=reserved_minor_units,
            estimated_input_tokens=input_tokens,
            estimated_output_tokens=output_tokens,
            rate_version=charge.rate_version,
            fx_rate_usd_to_inr=float(charge.fx_rate_usd_to_inr),
            tax_mode=settings.pricing_tax_mode.upper(),
            tax_rate_percent=float(charge.gst_rate_percent),
        )

        operation_id = ReservationManager._operation_id(quote_record.quote_id)

        with self._pending_lock:
            if raw_token is not None:
                self._pending_quotes[raw_token] = quote_record.quote_id
            else:
                for token, stored_quote_id in self._pending_quotes.items():
                    if stored_quote_id == quote_record.quote_id:
                        raw_token = token
                        break

        expires_in_seconds = int(
            (quote_record.expires_at - quote_record.created_at).total_seconds()
        )

        billing_quote = BillingQuote(
            quote_token=raw_token or "",
            estimated_credits=float(charge.credits),
            max_credits=float(reserved_minor_units) / 100.0,
            expires_in_seconds=expires_in_seconds,
            operation_id=operation_id,
        )

        return ChatResponse(
            reply="",
            status=ResponseStatus.CONFIRMATION_REQUIRED,
            http_status=200,
            session_id=request.session_id,
            operation_id=operation_id,
            billing_quote=billing_quote,
        )

    # ------------------------------------------------------------------ phase B: confirmation

    async def handle_confirmation_phase(self, request: ChatRequest, identity: RequestIdentity) -> dict[str, Any]:
        quote_token = request.billing_confirmation_token
        if not quote_token:
            raise ValueError("Billing confirmation token is required")

        user_id = self._resolve_user_id(identity)
        with self._pending_lock:
            quote_id = self._pending_quotes.get(quote_token)
        if quote_id is None:
            raise ValueError("Unknown or expired billing confirmation token")

        existing_quote = self._quote_store.get_quote(quote_id)
        if existing_quote is None:
            raise ValueError("Quote not found")
        quote_record = self._quote_store.consume_quote(
            quote_id=quote_id,
            quote_token=quote_token,
            user_id=user_id,
            session_id=request.session_id,
            model=existing_quote.model,
            wallet_type=existing_quote.wallet_type,
            team_id=existing_quote.team_id,
        )

        operation_id = ReservationManager._operation_id(quote_id)
        wallet_type = quote_record.wallet_type
        team_id = quote_record.team_id
        reference_id = operation_id
        reserved_minor_units = int(quote_record.approved_max_debit_minor_units)
        model = quote_record.model

        reservation = self._get_reservation(operation_id)
        recovered = reservation is not None
        if reservation is None:
            charge = price_usage(
                model=model,
                input_tokens=quote_record.estimated_input_tokens,
                output_tokens=quote_record.estimated_output_tokens,
                usd_to_inr_rate=settings.ai_usd_to_inr_rate,
                gross_margin_percent=settings.ai_gross_margin_percent,
                gst_rate_percent=settings.gst_rate,
                gst_applicable=settings.gst_applicable,
                pricing_tax_mode=settings.pricing_tax_mode.upper(),
            )
            estimated_minor_units = self._minor_units(charge.final_charge_inr)
            reservation = self._finance.create_reservation(
                quote_id=quote_id,
                user_id=user_id,
                source=wallet_type,
                reference_id=reference_id,
                amount_minor_units=reserved_minor_units,
                estimated_minor_units=estimated_minor_units,
                rate_version=quote_record.rate_version,
                model=model,
                team_id=team_id,
            )
            budget = self._finance.create_operation_budget(
                operation_id=operation_id,
                user_id=user_id,
                wallet_type=wallet_type,
                approved_budget_minor_units=reserved_minor_units,
                reserved_minor_units=reserved_minor_units,
                team_id=team_id,
            )
        else:
            estimated_minor_units = int(reservation.estimated_minor_units)
            budget = self._finance.get_operation_budget(operation_id)

        op: dict[str, Any] = {
            "operation_id": operation_id,
            "quote_id": quote_id,
            "user_id": user_id,
            "wallet_type": wallet_type,
            "team_id": team_id,
            "reference_id": reference_id,
            "reserved_minor_units": reserved_minor_units,
            "estimated_minor_units": estimated_minor_units,
            "model": model,
            "rate_version": quote_record.rate_version,
            "state": reservation.state.value,
            "fencing_token": reservation.fencing_token,
            "worker_id": self._worker_id(identity),
            "recovered": recovered,
            "reservation": reservation,
            "budget": budget,
        }
        return op

    # ------------------------------------------------------------------ provider invocation

    async def handle_provider_invocation(
        self,
        op: dict[str, Any],
        request: ChatRequest,
        identity: RequestIdentity,
    ) -> dict[str, Any]:
        operation_id = str(op["operation_id"])
        user_id = str(op["user_id"])
        worker_id = str(op.get("worker_id") or self._worker_id(identity))

        reservation = self._get_reservation(operation_id)
        if reservation is None:
            raise ValueError(f"Reservation {operation_id} not found")
        if reservation.state == ReservationState.SETTLEMENT_PENDING:
            op["state"] = ReservationState.SETTLEMENT_PENDING.value
            return op
        if reservation.state != ReservationState.RESERVED_LEASED:
            raise ValueError(
                f"Reservation {operation_id} is not invocable (state={reservation.state.value})"
            )
        if reservation.provider_invocation_started:
            raise ValueError(f"Provider invocation already started for {operation_id}")

        leased = self._finance.acquire_lease(operation_id, worker_id, _LEASE_TTL_MINUTES)
        marked = self._finance.mark_provider_invocation_started(
            operation_id, worker_id, leased.fencing_token
        )

        contents = [{"role": "user", "parts": [{"text": request.message}]}]
        provider_result = self._gateway.generate(contents=contents)

        usage = self._extract_usage(provider_result)
        generating = self._finance.transition_state(
            operation_id,
            ReservationState.RESERVED_LEASED,
            ReservationState.GENERATING,
            marked.fencing_token,
            worker_id,
        )
        pending = self._finance.transition_state(
            operation_id,
            ReservationState.GENERATING,
            ReservationState.SETTLEMENT_PENDING,
            generating.fencing_token,
            worker_id,
        )

        op.update(
            {
                "provider_result": provider_result,
                "input_tokens": usage["input_tokens"],
                "output_tokens": usage["output_tokens"],
                "thinking_tokens": usage["thinking_tokens"],
                "cached_tokens": usage["cached_tokens"],
                "tool_use_prompt_tokens": usage["tool_use_prompt_tokens"],
                "usage_reported": usage["usage_reported"],
                "state": ReservationState.SETTLEMENT_PENDING.value,
                "fencing_token": pending.fencing_token,
                "worker_id": worker_id,
            }
        )
        return op

    # ------------------------------------------------------------------ settlement

    async def handle_settlement(
        self,
        op: dict[str, Any],
        provider_result: dict[str, Any],
        identity: RequestIdentity,
    ) -> ChatResponse:
        operation_id = str(op["operation_id"])
        user_id = str(op["user_id"])
        reference_id = str(op.get("reference_id", operation_id))
        reserved_minor_units = int(op["reserved_minor_units"])

        reservation = self._get_reservation(operation_id)
        if reservation is None:
            raise ValueError(f"Reservation {operation_id} not found")
        if reservation.state == ReservationState.SETTLED:
            budget = self._finance.get_operation_budget(operation_id)
            settlement = self._finance.get_settlement(
                self._settlement_id(reservation.user_id, reservation.reference_id)
            )
            return self._settlement_chat_response(settlement, reservation, budget, operation_id)
        if reservation.state != ReservationState.SETTLEMENT_PENDING:
            raise ValueError(
                f"Reservation {operation_id} is not in SETTLEMENT_PENDING "
                f"(state={reservation.state.value})"
            )

        budget = self._finance.get_operation_budget(operation_id)
        if budget is None or budget.user_id != user_id:
            raise ValueError(f"Operation budget {operation_id} not found")

        usage = self._extract_usage(provider_result)
        charge = price_usage(
            model=str(op["model"]),
            input_tokens=usage["input_tokens"],
            output_tokens=usage["output_tokens"],
            thinking_tokens=usage["thinking_tokens"],
            cached_tokens=usage["cached_tokens"],
            tool_use_prompt_tokens=usage["tool_use_prompt_tokens"],
            usd_to_inr_rate=settings.ai_usd_to_inr_rate,
            gross_margin_percent=settings.ai_gross_margin_percent,
            gst_rate_percent=settings.gst_rate,
            gst_applicable=settings.gst_applicable,
            pricing_tax_mode=settings.pricing_tax_mode.upper(),
        )

        n_minor_units = int(charge.credits_minor_units)
        c_minor_units = min(n_minor_units, reserved_minor_units)
        if c_minor_units == 0 and not usage["usage_evidence"]:
            c_minor_units = reserved_minor_units

        headroom = budget.approved_budget_minor_units - budget.settled_minor_units
        if c_minor_units > headroom:
            raise InsufficientTokens(
                f"Settlement charge {c_minor_units} exceeds headroom {headroom} "
                f"for operation {operation_id}"
            )

        settlement_id = self._settlement_id(user_id, reference_id)
        existing = self._finance.get_settlement(settlement_id)
        if existing is not None:
            if existing.customer_charge_minor_units != c_minor_units:
                raise TokenOperationConflict(
                    f"Settlement replay parameter mismatch for settlement {settlement_id}"
                )
            return self._settlement_chat_response(existing, reservation, budget, operation_id)

        provider_cost_minor_units = self._minor_units(charge.provider_cost_inr)
        juris_absorbed_minor_units = max(0, provider_cost_minor_units - c_minor_units)

        try:
            result = self._finance.settle_credits(
                user_id=user_id,
                reservation_reference=reference_id,
                final_customer_charge_minor_units=c_minor_units,
                customer_charge_minor_units=c_minor_units,
                juris_absorbed_minor_units=juris_absorbed_minor_units,
                actual_provider_cost_minor_units=provider_cost_minor_units,
                known_provider_cost_minor_units=provider_cost_minor_units,
                unpriced_usage_token_count=int(charge.unpriced_usage_token_count),
                actual_input_tokens=usage["input_tokens"],
                actual_output_tokens=usage["output_tokens"],
                actual_thinking_tokens=usage["thinking_tokens"],
                actual_cached_tokens=usage["cached_tokens"],
                actual_tool_use_prompt_tokens=usage["tool_use_prompt_tokens"],
                provider_cost_inr=float(charge.provider_cost_inr),
                fx_rate=float(charge.fx_rate_usd_to_inr),
                rate_version=charge.rate_version,
                margin_percent=float(charge.margin_percent),
                taxable_value_inr=float(charge.taxable_value_inr),
                gst_rate=float(charge.gst_rate_percent),
                gst_amount_inr=float(charge.gst_amount_inr),
                final_charge_inr=float(charge.final_charge_inr),
                usage_verified=usage["usage_verified"],
                usage_source=usage["usage_source"],
                total_provider_cost_status=charge.total_provider_cost_status,
            )
        except (BudgetExceededError, BudgetInvariantError) as exc:
            raise InsufficientTokens(str(exc)) from exc

        try:
            self._reservation_mgr.transition_state(
                operation_id,
                ReservationState.SETTLEMENT_PENDING,
                ReservationState.SETTLED,
                int(reservation.fencing_token),
            )
        except ReservationError:
            pass

        settlement_record = self._finance.get_settlement(settlement_id)
        if settlement_record is None:
            settlement_record = type(
                "SettlementLike",
                (),
                {
                    "settlement_id": settlement_id,
                    "customer_charge_minor_units": c_minor_units,
                    "juris_absorbed_minor_units": juris_absorbed_minor_units,
                    "actual_provider_cost_minor_units": provider_cost_minor_units,
                    "actual_input_tokens": usage["input_tokens"],
                    "actual_output_tokens": usage["output_tokens"],
                    "actual_thinking_tokens": usage["thinking_tokens"],
                    "actual_cached_tokens": usage["cached_tokens"],
                    "actual_tool_use_prompt_tokens": usage["tool_use_prompt_tokens"],
                    "unpriced_usage_token_count": int(charge.unpriced_usage_token_count),
                    "rate_version": charge.rate_version,
                    "usage_verified": usage["usage_verified"],
                    "usage_source": usage["usage_source"],
                    "total_provider_cost_status": charge.total_provider_cost_status,
                    "created_at": datetime.now(timezone.utc),
                },
            )()

        settlement_result = self._settlement_result(
            settlement_record,
            reservation,
            result.get("budget_after") if isinstance(result, dict) else None,
            operation_id,
            reference_id,
            user_id,
        )
        return ChatResponse(
            reply="",
            status=ResponseStatus.OK,
            http_status=200,
            operation_id=operation_id,
            settlement_result=settlement_result,
        )

    # ------------------------------------------------------------------ recovery

    async def recover_operation(self, operation_id: str) -> ChatResponse:
        reservation = self._get_reservation(operation_id)
        if reservation is None:
            raise ValueError(f"Operation {operation_id} not found")

        budget = self._finance.get_operation_budget(operation_id)
        settlement_id = self._settlement_id(reservation.user_id, reservation.reference_id)
        settlement = self._finance.get_settlement(settlement_id)
        if settlement is not None:
            return self._settlement_chat_response(settlement, reservation, budget, operation_id)

        return ChatResponse(
            reply=f"Operation {operation_id} in state {reservation.state.value}",
            status=ResponseStatus.OK,
            http_status=200,
            operation_id=operation_id,
            debug={
                "state": reservation.state.value,
                "reserved_minor_units": int(reservation.amount_minor_units),
                "settled_minor_units": int(budget.settled_minor_units) if budget else 0,
                "available_minor_units": int(budget.available_minor_units) if budget else 0,
            },
        )

    # ------------------------------------------------------------------ pre-invocation failure

    async def fail_pre_invocation(self, operation_id: str) -> ChatResponse:
        reservation = self._get_reservation(operation_id)
        if reservation is None:
            raise ValueError(f"Operation {operation_id} not found")
        if reservation.state != ReservationState.RESERVED_LEASED:
            raise ValueError(
                f"Reservation {operation_id} is not pre-invocation "
                f"(state={reservation.state.value})"
            )
        if reservation.provider_invocation_started:
            raise ValueError(f"Provider invocation already started for {operation_id}")

        worker_id = str(uuid.uuid4())
        reserved_minor_units = int(reservation.amount_minor_units)

        leased = self._finance.acquire_lease(operation_id, worker_id, _LEASE_TTL_MINUTES)
        self._finance.release_budget(operation_id, reserved_minor_units)
        released = self._finance.transition_state(
            operation_id,
            ReservationState.RESERVED_LEASED,
            ReservationState.FAILED_PRE_INVOCATION,
            leased.fencing_token,
            worker_id,
        )
        self._finance.release_lease(operation_id, worker_id, released.fencing_token)

        return ChatResponse(
            reply=(
                f"Operation {operation_id} failed before provider invocation; "
                "reservation released"
            ),
            status=ResponseStatus.OK,
            http_status=200,
            operation_id=operation_id,
        )


__all__ = ["BillingStateMachine"]




