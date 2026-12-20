"""Quote manager module for the JURIS billing system.

Implements bearer-token based pre-authorization quotes for token debits.

Security properties
-------------------
- The raw bearer quote token is never persisted and never logged. Only an
  HMAC-SHA256 keyed hash (the protected verifier) is stored.
- Quote creation is idempotent for identical material requests: no duplicates.
- Quote consumption is single-use and atomic: a quote may be consumed once.
- Stable operation identity is recovered from the server-side quote identity,
  never from a client-provided token.
- Expired quotes cannot be consumed; a fresh quote receives a new quote_id and
  a new operation_id.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import threading
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional, Tuple

from pydantic import BaseModel, Field, field_validator

logger = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = 300


class QuoteError(Exception):
    """Raised when a quote operation fails validation or a business rule."""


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


class QuoteRecord(BaseModel):
    """Canonical quote record.

    The raw bearer quote_token is intentionally *not* a field. Only
    protected_token_verifier (a keyed hash) is stored.
    """

    quote_id: str = Field(..., description="Stable server-side identity")
    protected_token_verifier: str = Field(
        ..., description="HMAC-SHA256 keyed hash of the bearer token"
    )
    user_id: str
    session_id: str
    message_identity: str = Field(
        ..., description="Bound to the specific message being quoted"
    )
    model: str
    wallet_type: str = Field(..., description="'personal' or 'team'")
    team_id: Optional[str] = Field(
        None, description="Team owning the quote when wallet_type is 'team'"
    )
    approved_max_debit_minor_units: int = Field(
        ..., description="B - maximum customer debit in minor units"
    )
    estimated_input_tokens: int
    estimated_output_tokens: int
    rate_version: str
    fx_rate_usd_to_inr: float
    fx_snapshot_timestamp: datetime
    tax_mode: str = Field(..., description="'INCLUSIVE', 'EXCLUSIVE' or 'NONE'")
    tax_rate_percent: float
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

    @field_validator("tax_mode")
    @classmethod
    def _validate_tax_mode(cls, value: str) -> str:
        if value not in ("INCLUSIVE", "EXCLUSIVE", "NONE"):
            raise ValueError("tax_mode must be 'INCLUSIVE', 'EXCLUSIVE' or 'NONE'")
        return value

    @field_validator(
        "created_at", "expires_at", "fx_snapshot_timestamp", "consumed_at",
        mode="before",
    )
    @classmethod
    def _ensure_timezone_aware(cls, value: Optional[datetime]) -> Optional[datetime]:
        if value is None:
            return None
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value

    @staticmethod
    def compute_binding_key(
        user_id: str,
        session_id: str,
        message_identity: str,
        model: str,
        wallet_type: str,
        team_id: Optional[str],
        rate_version: str,
        fx_rate_usd_to_inr: float,
        tax_mode: str,
        tax_rate_percent: float,
        approved_max_debit_minor_units: int,
        estimated_input_tokens: int,
        estimated_output_tokens: int,
    ) -> str:
        """Deterministic key over all material request bindings."""
        parts = [
            user_id,
            session_id,
            message_identity,
            model,
            wallet_type,
            team_id or "",
            rate_version,
            repr(fx_rate_usd_to_inr),
            tax_mode,
            repr(tax_rate_percent),
            str(approved_max_debit_minor_units),
            str(estimated_input_tokens),
            str(estimated_output_tokens),
        ]
        return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()

    @property
    def binding_key(self) -> str:
        return self.compute_binding_key(
            user_id=self.user_id,
            session_id=self.session_id,
            message_identity=self.message_identity,
            model=self.model,
            wallet_type=self.wallet_type,
            team_id=self.team_id,
            rate_version=self.rate_version,
            fx_rate_usd_to_inr=self.fx_rate_usd_to_inr,
            tax_mode=self.tax_mode,
            tax_rate_percent=self.tax_rate_percent,
            approved_max_debit_minor_units=self.approved_max_debit_minor_units,
            estimated_input_tokens=self.estimated_input_tokens,
            estimated_output_tokens=self.estimated_output_tokens,
        )

    def is_consumed(self) -> bool:
        return self.consumed_at is not None

    def is_expired(self, now: Optional[datetime] = None) -> bool:
        now = now or datetime.now(timezone.utc)
        return self.expires_at <= now

    def is_consumable(self, now: Optional[datetime] = None) -> bool:
        return not self.is_consumed() and not self.is_expired(now)


class QuoteManager:
    """Creates, validates, and consumes quotes for the JURIS billing system.

    The store is an in-memory dict keyed by quote_id, guarded by a reentrant
    lock so every create/consume transition is atomic. A secondary index maps
    binding keys to quote ids for idempotent lookup.
    """

    def __init__(
        self,
        *,
        signing_key: Optional[str] = None,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> None:
        self._ttl_seconds = int(ttl_seconds)
        self._signing_key = signing_key or self._load_signing_key()
        self._records: dict[str, QuoteRecord] = {}
        self._by_binding: dict[str, list[str]] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _load_signing_key() -> str:
        import os

        key = os.environ.get("JURIS_QUOTE_SIGNING_KEY", "").strip()
        if key:
            return key
        key = secrets.token_hex(32)
        logger.warning(
            "No JURIS_QUOTE_SIGNING_KEY configured; using ephemeral key "
            "(protected verifiers will not persist across restarts)"
        )
        return key

    @staticmethod
    def derive_quote_id(binding_key: str, generation: int = 1) -> str:
        material = "{0}:{1}".format(binding_key, generation)
        return "qt_" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]

    @staticmethod
    def derive_operation_id(quote_id: str) -> str:
        """Stable operation identity recovered from the server-side quote id."""
        return hashlib.sha256(
            f"quote-operation:{quote_id}".encode("utf-8")
        ).hexdigest()

    def _require(self, condition: bool, message: str) -> None:
        if not condition:
            raise QuoteError(message)

    # ------------------------------------------------------------------ create

    def create_quote(
        self,
        *,
        user_id: str,
        session_id: str,
        message_identity: str,
        model: str,
        wallet_type: Literal["personal", "team"],
        team_id: Optional[str] = None,
        approved_max_debit_minor_units: int = 0,
        estimated_input_tokens: int = 0,
        estimated_output_tokens: int = 0,
        rate_version: str = "1",
        fx_rate_usd_to_inr: float = 1.0,
        fx_snapshot_timestamp: Optional[datetime] = None,
        tax_mode: Literal["INCLUSIVE", "EXCLUSIVE", "NONE"] = "NONE",
        tax_rate_percent: float = 0.0,
        ttl_seconds: Optional[int] = None,
    ) -> Tuple[QuoteRecord, Optional[str]]:
        """Create (or idempotently return) a quote.

        Returns ``(quote_record, raw_bearer_token)``. The raw bearer token is
        issued exactly once (on first creation) and is *not* persisted. On an
        idempotent hit the existing record is returned and the token is ``None``
        because it cannot be reproduced and was already issued to the caller.
        """
        now = self._now()
        if fx_snapshot_timestamp is None:
            fx_snapshot_timestamp = now
        ttl = self._ttl_seconds if ttl_seconds is None else int(ttl_seconds)
        expires_at = now + timedelta(seconds=ttl)

        binding_key = QuoteRecord.compute_binding_key(
            user_id=user_id,
            session_id=session_id,
            message_identity=message_identity,
            model=model,
            wallet_type=wallet_type,
            team_id=team_id,
            rate_version=rate_version,
            fx_rate_usd_to_inr=fx_rate_usd_to_inr,
            tax_mode=tax_mode,
            tax_rate_percent=tax_rate_percent,
            approved_max_debit_minor_units=approved_max_debit_minor_units,
            estimated_input_tokens=estimated_input_tokens,
            estimated_output_tokens=estimated_output_tokens,
        )

        token = secrets.token_urlsafe(32)
        verifier = hash_token(token, self._signing_key)

        with self._lock:
            candidate_ids = self._by_binding.get(binding_key, [])
            candidates = [
                self._records[qid]
                for qid in candidate_ids
                if qid in self._records
            ]
            candidates.sort(key=lambda record: record.created_at, reverse=True)
            for record in candidates:
                if record.is_consumable(now):
                    logger.info(
                        "Idempotent quote reuse: quote_id={0}".format(
                            record.quote_id
                        )
                    )
                    return record, None

            generation = len(candidates) + 1
            quote_id = self.derive_quote_id(binding_key, generation=generation)
            record = QuoteRecord(
                quote_id=quote_id,
                protected_token_verifier=verifier,
                user_id=user_id,
                session_id=session_id,
                message_identity=message_identity,
                model=model,
                wallet_type=wallet_type,
                team_id=team_id,
                approved_max_debit_minor_units=approved_max_debit_minor_units,
                estimated_input_tokens=estimated_input_tokens,
                estimated_output_tokens=estimated_output_tokens,
                rate_version=rate_version,
                fx_rate_usd_to_inr=fx_rate_usd_to_inr,
                fx_snapshot_timestamp=fx_snapshot_timestamp,
                tax_mode=tax_mode,
                tax_rate_percent=tax_rate_percent,
                created_at=now,
                expires_at=expires_at,
            )
            self._records[quote_id] = record
            self._by_binding.setdefault(binding_key, []).append(quote_id)
            logger.info(
                "Created quote: quote_id={0}, user_id={1}, wallet_type={2}".format(
                    quote_id, user_id, wallet_type
                )
            )
            return record, token

    # ------------------------------------------------------------------ consume

    def consume_quote(
        self,
        *,
        quote_id: str,
        quote_token: str,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        message_identity: Optional[str] = None,
        model: Optional[str] = None,
        wallet_type: Optional[Literal["personal", "team"]] = None,
        team_id: Optional[str] = None,
    ) -> QuoteRecord:
        """Validate and consume a quote.

        Checks (in order): quote exists, bearer token matches the stored
        protected verifier, material bindings match (when supplied), quote is
        not already consumed (recovery path returns the existing record), quote
        is not expired. On success the quote is marked consumed atomically and
        ``consumed_by_operation_id`` is set to the operation id derived from
        ``quote_id``.
        """
        with self._lock:
            record = self._records.get(quote_id)
            self._require(record is not None, "Quote not found")

            self._require(
                verify_token_hash(
                    quote_token, record.protected_token_verifier, self._signing_key
                ),
                "Invalid quote token",
            )

            if user_id is not None:
                self._require(record.user_id == user_id, "Quote user binding mismatch")
            if session_id is not None:
                self._require(
                    record.session_id == session_id,
                    "Quote session binding mismatch",
                )
            if message_identity is not None:
                self._require(
                    record.message_identity == message_identity,
                    "Quote message binding mismatch",
                )
            if model is not None:
                self._require(record.model == model, "Quote model binding mismatch")
            if wallet_type is not None:
                self._require(
                    record.wallet_type == wallet_type,
                    "Quote wallet binding mismatch",
                )
            if team_id is not None:
                self._require(
                    record.team_id == team_id,
                    "Quote team binding mismatch",
                )

            now = self._now()

            # Recovery: quote already consumed. Return the existing record
            # without re-consuming and without creating a duplicate reservation.
            if record.is_consumed():
                logger.info(
                    "Quote already consumed (recovery): quote_id={0}, "
                    "operation_id={1}".format(
                        quote_id, record.consumed_by_operation_id
                    )
                )
                return record

            # Expired quotes cannot be consumed.
            self._require(not record.is_expired(now), "Quote expired")

            # Atomic single-use consumption.
            record = record.model_copy(
                update={
                    "consumed_at": now,
                    "consumed_by_operation_id": self.derive_operation_id(quote_id),
                }
            )
            self._records[quote_id] = record
            logger.info(
                "Consumed quote: quote_id={0}, operation_id={1}".format(
                    quote_id, record.consumed_by_operation_id
                )
            )
            return record

    # ------------------------------------------------------------------ read

    def get_quote(self, quote_id: str) -> Optional[QuoteRecord]:
        with self._lock:
            return self._records.get(quote_id)


def get_quote_manager() -> QuoteManager:
    """Return a module-level QuoteManager instance.

    Provides a shared quote manager for use by the billing orchestrator.
    """
    return QuoteManager()


__all__ = [
    "QuoteError",
    "hash_token",
    "verify_token_hash",
    "QuoteRecord",
    "QuoteManager",
    "DEFAULT_TTL_SECONDS",
    "get_quote_manager",
]
