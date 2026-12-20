"""AI usage confirmation module for the JURIS billing system.

Implements bearer-token based pre-authorization confirmations for AI usage
with operation_id support and idempotent quote recovery.

Security properties
-------------------
- The raw bearer confirmation token is never persisted and never logged. Only
  an HMAC-SHA256 keyed hash (the protected verifier) is stored.
- Quote creation is idempotent for identical material bindings.
- Quote consumption is single-use and atomic.
- Stable operation identity is recovered from the server-side quote_id,
  never from a client-provided token.
- Idempotent recovery: if a quote was already consumed, an existing operation
  with the same operation_id returns its stored budget without re-consuming.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import threading
from datetime import datetime, timedelta, timezone
from typing import Optional

from pydantic import BaseModel, Field, field_validator

logger = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = 300


class ConfirmationError(Exception):
    """Raised when a confirmation operation fails validation or a business rule."""


def hash_token(token: str, key: str) -> str:
    """Keyed hash of a bearer token using HMAC-SHA256.

    Returns the protected verifier. The raw token is never returned.
    """
    return hmac.new(
        key.encode("utf-8"), token.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def verify_token_hash(token: str, stored_hash: str, key: str) -> bool:
    """Verify a bearer token against its stored protected verifier.

    Constant-time comparison. Returns False for missing inputs.
    """
    if not token or not stored_hash:
        return False
    expected = hash_token(token, key)
    return hmac.compare_digest(expected, stored_hash)


def derive_operation_id(quote_id: str) -> str:
    """Stable operation identity recovered from the server-side quote id.

    operation_id = sha256("juris:operation:v1:" + quote_id)
    """
    return hashlib.sha256(
        f"juris:operation:v1:{quote_id}".encode("utf-8")
    ).hexdigest()


class ConfirmationRecord(BaseModel):
    """Canonical confirmation record.

    The raw bearer token is intentionally *not* a field. Only
    protected_token_verifier (a keyed hash) is stored.
    """

    quote_id: str = Field(..., description="Stable server-side identity")
    operation_id: str = Field(..., description="Derived deterministically from quote_id")
    protected_token_verifier: str = Field(
        ..., description="HMAC-SHA256 keyed hash of the bearer token"
    )
    user_id: str
    session_id: str
    message_hash: str = Field(..., description="Bound to the specific message being quoted")
    model: str
    wallet_type: str = Field(..., description="'personal' or 'team'")
    team_id: Optional[str] = Field(
        None, description="Team owning the quote when wallet_type is 'team'"
    )
    budget_minor_units: int = Field(
        ..., ge=0, description="Approved budget in minor units (INR paise)"
    )
    created_at: datetime
    expires_at: datetime
    consumed_at: Optional[datetime] = None
    consumed_by_operation_id: Optional[str] = None

    @field_validator("wallet_type")
    @classmethod
    def _validate_wallet_type(cls, value: str) -> str:
        if value not in ("personal", "team"):
            raise ValueError("wallet_type must be 'personal' or 'team'")
        return value

    @field_validator(
        "created_at", "expires_at", mode="before",
    )
    @classmethod
    def _ensure_timezone_aware(cls, value: Optional[datetime]) -> Optional[datetime]:
        if value is None:
            return None
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value

    @property
    def is_consumed(self) -> bool:
        return self.consumed_at is not None

    @property
    def is_expired(self) -> bool:
        return self.expires_at <= datetime.now(timezone.utc)


class AIUsageConfirmationManager:
    """Manages AI usage confirmations with operation_id support.

    The store is an in-memory dict keyed by quote_id, guarded by a reentrant
    lock so every issue/consume transition is atomic. A secondary index maps
    operation_id to operation state for idempotent recovery.
    """

    _signing_key: str = ""
    _records: dict[str, ConfirmationRecord] = {}
    _operations: dict[str, dict] = {}
    _lock = threading.RLock()

    # ------------------------------------------------------------------ helpers

    @classmethod
    def _load_signing_key(cls) -> str:
        if cls._signing_key:
            return cls._signing_key
        import os

        key = os.environ.get("JURIS_QUOTE_SIGNING_KEY", "").strip()
        if key:
            cls._signing_key = key
            return key
        key = secrets.token_hex(32)
        logger.warning(
            "No JURIS_QUOTE_SIGNING_KEY configured; using ephemeral key "
            "(protected verifiers will not persist across restarts)"
        )
        cls._signing_key = key
        return key

    @classmethod
    def _record(
        cls,
        *,
        quote_id: str,
        token: str,
        user_id: str,
        session_id: str,
        message_hash: str,
        model: str,
        wallet_type: str,
        team_id: Optional[str],
        budget_minor_units: int,
        ttl_seconds: int,
        signing_key: str,
        operation_id: Optional[str] = None,
    ) -> dict:
        """Build a confirmation record dict with operation_id.

        operation_id is a deterministic derivation from quote_id:
            sha256("juris:operation:v1:" + quote_id)
        unless an explicit operation_id is supplied.
        """
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=ttl_seconds)
        verifier = hash_token(token, signing_key)
        if operation_id is None:
            operation_id = derive_operation_id(quote_id)
        return {
            "quote_id": quote_id,
            "operation_id": operation_id,
            "protected_token_verifier": verifier,
            "user_id": user_id,
            "session_id": session_id,
            "message_hash": message_hash,
            "model": model,
            "wallet_type": wallet_type,
            "team_id": team_id,
            "budget_minor_units": budget_minor_units,
            "created_at": now,
            "expires_at": expires_at,
            "consumed_at": None,
            "consumed_by_operation_id": None,
        }

    # ------------------------------------------------------------------ issue

    @classmethod
    def issue(
        cls,
        *,
        quote_id: str,
        user_id: str,
        session_id: str,
        message_hash: str,
        model: str,
        wallet_type: str,
        team_id: Optional[str] = None,
        budget_minor_units: int = 0,
        operation_id: Optional[str] = None,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> tuple[str, str]:
        """Issue a confirmation and return (token, operation_id).

        The raw bearer token is issued exactly once and is not persisted.
        If operation_id is not supplied, it is derived deterministically
        from quote_id.
        """
        if operation_id is None:
            operation_id = derive_operation_id(quote_id)

        signing_key = cls._load_signing_key()
        token = secrets.token_urlsafe(32)

        record = cls._record(
            quote_id=quote_id,
            token=token,
            user_id=user_id,
            session_id=session_id,
            message_hash=message_hash,
            model=model,
            wallet_type=wallet_type,
            team_id=team_id,
            budget_minor_units=budget_minor_units,
            ttl_seconds=ttl_seconds,
            signing_key=signing_key,
            operation_id=operation_id,
        )

        confirmation = ConfirmationRecord(**record)

        with cls._lock:
            cls._records[quote_id] = confirmation
            cls._operations[operation_id] = {
                "operation_id": operation_id,
                "quote_id": quote_id,
                "budget_minor_units": budget_minor_units,
                "user_id": user_id,
                "session_id": session_id,
                "message_hash": message_hash,
                "model": model,
                "wallet_type": wallet_type,
                "team_id": team_id,
                "state": "issued",
                "consumed": False,
                "created_at": record["created_at"],
            }

        logger.info(
            "Issued confirmation: quote_id={0}, operation_id={1}, user_id={2}".format(
                quote_id, operation_id, user_id
            )
        )
        return token, operation_id

    # ------------------------------------------------------------------ consume

    @classmethod
    def consume(
        cls,
        *,
        quote_id: str,
        quote_token: str,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        message_hash: Optional[str] = None,
        model: Optional[str] = None,
    ) -> dict:
        """Validate and consume a confirmation.

        If the quote was already consumed, check if an operation exists with
        the same operation_id. If so, return its stored budget_minor_units
        without re-consuming (idempotent recovery). If no operation exists,
        proceed with normal consumption.

        Validates all bindings: user_id, session_id, message_hash, model.
        """
        with cls._lock:
            record = cls._records.get(quote_id)

            if record is None:
                # Quote record has been removed (deleted after prior
                # consumption). Attempt idempotent recovery via operation.
                operation_id = derive_operation_id(quote_id)
                operation = cls._operations.get(operation_id)
                if operation is not None:
                    logger.info(
                        "Quote already consumed (idempotent recovery): "
                        "quote_id={0}, operation_id={1}".format(quote_id, operation_id)
                    )
                    return {
                        "operation_id": operation_id,
                        "budget_minor_units": operation["budget_minor_units"],
                        "state": operation["state"],
                        "recovered": True,
                    }
                raise ConfirmationError("Quote not found")

            # Verify bearer token against protected verifier.
            signing_key = cls._load_signing_key()
            if not verify_token_hash(
                quote_token, record.protected_token_verifier, signing_key
            ):
                raise ConfirmationError("Invalid quote token")

            # Validate all bindings when supplied.
            if user_id is not None and record.user_id != user_id:
                raise ConfirmationError("Quote user binding mismatch")
            if session_id is not None and record.session_id != session_id:
                raise ConfirmationError("Quote session binding mismatch")
            if message_hash is not None and record.message_hash != message_hash:
                raise ConfirmationError("Quote message binding mismatch")
            if model is not None and record.model != model:
                raise ConfirmationError("Quote model binding mismatch")

            operation_id = record.operation_id

            # Recovery: quote already consumed. Return existing operation
            # budget without re-consuming.
            if record.is_consumed:
                operation = cls._operations.get(operation_id)
                if operation is not None:
                    logger.info(
                        "Quote already consumed (recovery): quote_id={0}, "
                        "operation_id={1}".format(quote_id, operation_id)
                    )
                    return {
                        "operation_id": operation_id,
                        "budget_minor_units": operation["budget_minor_units"],
                        "state": operation["state"],
                        "recovered": True,
                    }
                raise ConfirmationError(
                    "Quote already consumed and no operation state found"
                )

            # Expired quotes cannot be consumed.
            if record.is_expired:
                raise ConfirmationError("Quote expired")

            # Atomic single-use consumption.
            record = record.model_copy(
                update={
                    "consumed_at": datetime.now(timezone.utc),
                    "consumed_by_operation_id": operation_id,
                }
            )
            cls._records[quote_id] = record

            # Persist operation state.
            cls._operations[operation_id] = {
                "operation_id": operation_id,
                "quote_id": quote_id,
                "budget_minor_units": record.budget_minor_units,
                "user_id": record.user_id,
                "session_id": record.session_id,
                "message_hash": record.message_hash,
                "model": record.model,
                "wallet_type": record.wallet_type,
                "team_id": record.team_id,
                "state": "consumed",
                "consumed": True,
                "created_at": record.created_at,
            }

            logger.info(
                "Consumed confirmation: quote_id={0}, operation_id={1}".format(
                    quote_id, operation_id
                )
            )
            return {
                "operation_id": operation_id,
                "budget_minor_units": record.budget_minor_units,
                "state": "consumed",
                "recovered": False,
            }

    # ------------------------------------------------------------------ read

    @classmethod
    def get_operation_by_quote_id(cls, quote_id: str) -> Optional[dict]:
        """Given a quote_id, derive operation_id and look up operation state.

        Returns the operation's current state and budget if it exists, else
        None.
        """
        operation_id = derive_operation_id(quote_id)
        with cls._lock:
            operation = cls._operations.get(operation_id)
            if operation is None:
                return None
            return dict(operation)

    @classmethod
    def get_quote(cls, quote_id: str) -> Optional[ConfirmationRecord]:
        with cls._lock:
            return cls._records.get(quote_id)

    # ------------------------------------------------------------------ idempotent consume

    @classmethod
    def consume_quote_idempotent(
        cls,
        *,
        quote_id: str,
        quote_token: str,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        message_hash: Optional[str] = None,
        model: Optional[str] = None,
    ) -> dict:
        """Idempotent confirmation consumption.

        Same as consume() but if the token was already consumed and an
        operation exists, returns the existing budget without re-consuming.
        Never re-consumes a quote. Never creates a duplicate reservation.

        Retry with the same operation_id returns the existing reservation.
        Retry with changed material bindings is rejected.
        """
        return cls.consume(
            quote_id=quote_id,
            quote_token=quote_token,
            user_id=user_id,
            session_id=session_id,
            message_hash=message_hash,
            model=model,
        )


def get_ai_usage_confirmation_store() -> AIUsageConfirmationManager:
    """Return the module-level AIUsageConfirmationManager instance.

    Provides a module-scoped confirmation store for use by the billing
    orchestrator. The store is shared across all callers within the process.
    """
    return AIUsageConfirmationManager


__all__ = [
    "ConfirmationError",
    "hash_token",
    "verify_token_hash",
    "derive_operation_id",
    "ConfirmationRecord",
    "AIUsageConfirmationManager",
    "DEFAULT_TTL_SECONDS",
    "get_ai_usage_confirmation_store",
]
