"""
api/chat.py — JURIS /chat API router.

This is the LED — JURIS HTTP boundary for conversational requests.

Responsibility:
    - Accept and validate the ChatRequest from LED Flutter.
    - Resolve a RequestIdentity for the caller.
    - Drive the billing quote lifecycle (Phase A: issue, Phase B: confirm).
    - Track billing operation states for idempotent client retries.
    - Pass the request to the orchestrator.
    - Return the ChatResponse to LED with distinct HTTP and application status.

This router does NOT:
    - Contain business logic.
    - Access tools, databases, or the model directly.
    - Perform permission checks (that is the orchestrator's job).

Authentication (production auth):
    The get_identity dependency will verify the caller's JWT and return
    a real JurisUser.  For development baseline it returns a placeholder identity so
    the full pipeline runs end-to-end without auth infrastructure.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse

from agent.orchestrator_integration import JurisOrchestrator
from api.deps import get_request_identity
from core.identity import RequestIdentity
from models.chat import (
    BillingQuote,
    ChatRequest,
    ChatResponse,
    ResponseStatus,
)

router = APIRouter(tags=["chat"])

# ── Orchestrator ───────────────────────────────────────────────────────────────
# Shared, stateless — safe for concurrent requests.
_orchestrator = JurisOrchestrator()

# ── Billing operation states ───────────────────────────────────────────────────
STATE_RESERVED_LEASED = "RESERVED_LEASED"
STATE_GENERATING = "GENERATING"
STATE_USAGE_PERSISTED = "USAGE_PERSISTED"
STATE_SETTLEMENT_PENDING = "SETTLEMENT_PENDING"
STATE_SETTLED = "SETTLED"
STATE_USAGE_UNVERIFIED_PENDING = "USAGE_UNVERIFIED_PENDING"
STATE_AMBIGUOUS_PENDING = "AMBIGUOUS_PENDING"
STATE_FAILED_PRE_INVOCATION = "FAILED_PRE_INVOCATION"

# In-memory operation registry for idempotent client retries.
# Keyed by operation_id. Production backs this with Firestore.
_operations: dict[str, dict] = {}
# Index quote_token -> operation_id so Phase B can locate the operation.
_token_to_operation: dict[str, str] = {}


def _binding_key(identity: RequestIdentity, request: ChatRequest) -> str:
    """Stable idempotency key bound to user, session, and exact request content."""
    return (
        f"{identity.user.user_id}:{request.session_id}:{request.message}:\0"
        f"{request.context.model_dump_json()}:\0"
        f"{'\0'.join(sorted(request.confirmed_action_ids))}"
    )


@router.post("/chat", response_model=ChatResponse)
async def chat(
    request: ChatRequest,
    identity: RequestIdentity = Depends(get_request_identity),
) -> ChatResponse | JSONResponse:
    """
    Accept a message from LED Flutter and return JURIS's response.

    The full pipeline runs here:
        LED request → authenticated identity resolution → billing quote lifecycle →
        orchestrator → gateway → response

    HTTP status is distinct from the application `status` field:
      - HTTP 200 for all business outcomes (confirmation required, pending,
        unavailable, settlement pending, etc.)
      - HTTP 401 for authentication failure (raised by the auth dependency)
      - HTTP 403 for authorization failure
    """
    # Ensure session_id from request body is synced into the RequestIdentity
    if not identity.session_id and request.session_id:
        identity = RequestIdentity(
            user=identity.user,
            session_id=request.session_id,
            request_id=identity.request_id,
            source=identity.source,
        )

    # ── Phase B: billing confirmation token provided ───────────────────────
    if request.billing_confirmation_token:
        op_id = _token_to_operation.get(request.billing_confirmation_token)
        if op_id and op_id in _operations:
            op = _operations[op_id]
            state = op["state"]
            if state == STATE_RESERVED_LEASED:
                return _replay_operation(op, status.HTTP_200_OK)
            if state == STATE_GENERATING:
                return ChatResponse(
                    reply=op.get("reply", ""),
                    status=ResponseStatus.OK,
                    http_status=status.HTTP_200_OK,
                    session_id=op.get("session_id", request.session_id),
                    operation_id=op_id,
                    suggested_action={
                        "type": "pending_provider",
                        "state": STATE_GENERATING,
                    },
                )
            if state in (STATE_USAGE_PERSISTED, STATE_SETTLEMENT_PENDING):
                return _replay_operation(op, status.HTTP_200_OK)
            if state == STATE_SETTLED:
                return _replay_operation(op, status.HTTP_200_OK)
            if state in (STATE_USAGE_UNVERIFIED_PENDING, STATE_AMBIGUOUS_PENDING):
                return ChatResponse(
                    reply=op.get("reply", ""),
                    status=ResponseStatus.UNAVAILABLE,
                    http_status=status.HTTP_200_OK,
                    session_id=op.get("session_id", request.session_id),
                    operation_id=op_id,
                    suggested_action={
                        "type": "reconciliation_required",
                        "state": state,
                    },
                )
            if state == STATE_FAILED_PRE_INVOCATION:
                return _replay_operation(op, status.HTTP_200_OK)

    # ── Delegate to the orchestrator (Phase A quote issuance + full pipeline) ──
    response = await _orchestrator.handle(request, identity)

    # Normalize billing_quote into a validated BillingQuote with operation_id.
    if response.billing_quote:
        bq = response.billing_quote
        quote_token = bq.get("quote_token") or (
            response.suggested_action or {}
        ).get("quote_token")
        operation_id = bq.get("operation_id") or str(uuid.uuid4())
        response.billing_quote = BillingQuote(
            quote_token=quote_token or str(uuid.uuid4()),
            estimated_credits=float(bq.get("estimated_credits", 0.0)),
            max_credits=float(bq.get("max_credits", 0.0)),
            expires_in_seconds=int(bq.get("expires_in_seconds", 300)),
            operation_id=operation_id,
        )
        response.operation_id = operation_id
        if quote_token:
            _token_to_operation[quote_token] = operation_id

    # Register operation state for idempotent retries.
    if response.operation_id:
        _operations[response.operation_id] = {
            "operation_id": response.operation_id,
            "state": _derive_state(response),
            "reply": response.reply,
            "status": response.status,
            "session_id": request.session_id,
            "billing_quote": (
                response.billing_quote.model_dump() if response.billing_quote else None
            ),
            "suggested_action": response.suggested_action,
            "debug": response.debug,
            "created_at": datetime.now(timezone.utc),
        }

    # Distinguish HTTP status from application status.
    http_status = _http_status(response.status)
    response.http_status = http_status

    if http_status != status.HTTP_200_OK:
        return JSONResponse(
            status_code=http_status,
            content=response.model_dump(exclude_none=True),
        )

    return response


def _derive_state(response: ChatResponse) -> str:
    """Derive a billing operation state from the application response."""
    if response.status == ResponseStatus.CONFIRMATION_REQUIRED:
        return STATE_RESERVED_LEASED
    if response.status == ResponseStatus.OK:
        return STATE_SETTLED
    if response.status == ResponseStatus.UNAVAILABLE:
        return STATE_FAILED_PRE_INVOCATION
    if response.status == ResponseStatus.CLARIFICATION_NEEDED:
        return STATE_SETTLED
    return STATE_SETTLED


def _http_status(app_status: str) -> int:
    """Map application status to HTTP status code."""
    if app_status == ResponseStatus.PERMISSION_DENIED:
        return status.HTTP_403_FORBIDDEN
    return status.HTTP_200_OK


def _replay_operation(op: dict, http_status: int) -> ChatResponse:
    """Rebuild a ChatResponse from a recorded operation entry (idempotent retry)."""
    return ChatResponse(
        reply=op.get("reply", ""),
        status=op.get("status", ResponseStatus.OK),
        http_status=http_status,
        session_id=op.get("session_id", ""),
        operation_id=op.get("operation_id"),
        billing_quote=(
            BillingQuote(**op["billing_quote"]) if op.get("billing_quote") else None
        ),
        suggested_action=op.get("suggested_action"),
        debug=op.get("debug"),
    )
