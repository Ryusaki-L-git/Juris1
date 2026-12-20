from __future__ import annotations
from datetime import datetime, timezone
from decimal import Decimal
import logging

from agent.billing_state_machine import BillingStateMachine
from agent.billing_settlement import BillingSettlement
from core.ai_pricing import AIPriceConfigurationError
from core.ai_usage_confirmations import get_ai_usage_confirmation_store
from core.config import settings
from core.errors import InsufficientTokens, TokenOperationConflict
from core.finance_store import FirestoreFinanceRepository
from core.gateway_factory import get_gateway
from core.identity import RequestIdentity
from core.operation_budget import OperationBudgetManager
from core.quote_manager import get_quote_manager
from core.reservation_manager import ReservationManager
from core.rate_card import RateCardStore
from gateway.gemini_gateway import GeminiGateway
from models.chat import ChatRequest, ChatResponse, ResponseStatus


class JurisOrchestrator:
    """Main orchestrator tying billing state machine, settlement, and tool execution."""

    def __init__(self):
        self._finance = FirestoreFinanceRepository()
        self._quote_store = get_quote_manager()
        self._reservation_mgr = ReservationManager()
        self._budget_mgr = OperationBudgetManager()
        self._rate_card = RateCardStore()
        self._gateway = GeminiGateway()
        self._billing_sm = BillingStateMachine(
            self._reservation_mgr, self._budget_mgr, self._finance, self._quote_store
        )
        self._settlement = BillingSettlement(
            self._finance, self._budget_mgr, self._reservation_mgr, self._rate_card
        )

    async def handle(self, request: ChatRequest, identity: RequestIdentity) -> ChatResponse:
        """
        Main entry point for JURIS chat billing flow.

        Phase A: No billing_confirmation_token -> issue quote, return CONFIRMATION_REQUIRED
        Phase B: Confirmation token -> consume quote, reserve, invoke provider, settle

        All financial mutations are atomic. Retries return existing operation state.
        No duplicate provider invocations or reservations on retry.
        """
        try:
            if not request.billing_confirmation_token:
                return await self._billing_sm.handle_quote_phase(request, identity)

            # Phase B: confirmation provided
            op = await self._billing_sm.handle_confirmation_phase(request, identity)
            provider_result = await self._billing_sm.handle_provider_invocation(op, request, identity)
            return await self._billing_sm.handle_settlement(op, provider_result, identity)

        except InsufficientTokens as e:
            return ChatResponse(
                status=ResponseStatus.UNAVAILABLE,
                reply=f"Insufficient JURIS Credits: required {e.required}, available {e.available}",
                http_status=200,
            )
        except TokenOperationConflict:
            return ChatResponse(
                status=ResponseStatus.UNAVAILABLE,
                reply="Operation already processed. Please retry with the same confirmation.",
                http_status=200,
            )
        except AIPriceConfigurationError as e:
            return ChatResponse(
                status=ResponseStatus.UNAVAILABLE,
                reply="Billing configuration unavailable. Please contact support.",
                http_status=200,
            )
        except Exception as e:
            logging.exception("JURIS orchestrator error")
            return ChatResponse(
                status=ResponseStatus.UNAVAILABLE,
                reply="An unexpected error occurred during billing.",
                http_status=200,
            )