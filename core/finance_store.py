"""Finance store for the JURIS billing system.

Tracks operation budgets, usage reservations, settlements, and reconciliation
records in Firestore. All monetary amounts are integers (INR minor units /
paise); no floating point is used for money.

Collections
-----------
- _server_ai_operation_budgets/{operation_id}
- _server_ai_usage_reservations/{operation_id}
- _server_ai_usage_settlements/{settlement_hash}
- _server_ai_usage_reconciliation/{reconciliation_hash}
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from firebase_admin import firestore
from pydantic import BaseModel, Field, field_validator

from core.operation_budget import (
    BudgetExceededError,
    BudgetInvariantError,
    OperationBudget,
    OperationBudgetManager,
)
from core.reservation_manager import ReservationRecord, ReservationState
from core.rate_card import AIPriceConfigurationError

logger = logging.getLogger(__name__)

_COL_OPERATION_BUDGETS = "_server_ai_operation_budgets"
_COL_USAGE_RESERVATIONS = "_server_ai_usage_reservations"
_COL_USAGE_SETTLEMENTS = "_server_ai_usage_settlements"
_COL_USAGE_RECONCILIATION = "_server_ai_usage_reconciliation"

_DEFAULT_LEASE_TTL_MINUTES = 10

_USAGE_SOURCE_VALUES = ("provider_reported", "estimated", "unverified")
_TOTAL_PROVIDER_COST_STATUS_VALUES = ("complete", "partial", "unavailable")
_RECONCILIATION_STATE_VALUES = ("AMBIGUOUS_PENDING", "USAGE_UNVERIFIED")
_RECONCILIATION_REASON_VALUES = ("timeout", "missing_usage_metadata", "provider_5xx", "overrun")
_RECONCILIATION_RESOLUTION_VALUES = ("charged_estimate", "refunded", "partial_refund")


class TokenOperationConflict(Exception):
    """Raised when an idempotent settlement replay detects mismatched parameters."""


class FinanceStoreError(Exception):
    """Raised when a finance store operation fails."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class SettlementRecord(BaseModel):
    """Canonical settlement record stored in _server_ai_usage_settlements."""

    settlement_id: str = Field(
        ...,
        description="sha256('{userId}:{reservationReference}:settlement')",
    )
    user_id: str
    reservation_reference: str
    operation_id: str
    customer_charge_minor_units: int = Field(..., ge=0)
    juris_absorbed_minor_units: int = Field(..., ge=0)
    actual_provider_cost_minor_units: Optional[int] = Field(default=None, ge=0)
    known_provider_cost_minor_units: Optional[int] = Field(default=None, ge=0)
    unpriced_usage_token_count: int = Field(default=0, ge=0)
    actual_input_tokens: int = Field(default=0, ge=0)
    actual_output_tokens: int = Field(default=0, ge=0)
    actual_thinking_tokens: int = Field(default=0, ge=0)
    actual_cached_tokens: int = Field(default=0, ge=0)
    actual_tool_use_prompt_tokens: int = Field(default=0, ge=0)
    provider_cost_inr: Optional[float] = None
    fx_rate: Optional[float] = None
    rate_version: str = ""
    margin_percent: float = Field(default=0.0)
    taxable_value_inr: Optional[float] = None
    gst_rate: float = Field(default=0.0)
    gst_amount_inr: Optional[float] = None
    final_charge_inr: Optional[float] = None
    usage_verified: bool = Field(default=False)
    usage_source: str = Field(default="estimated")
    total_provider_cost_status: str = Field(default="unavailable")
    created_at: datetime
    updated_at: datetime

    @field_validator("usage_source")
    @classmethod
    def _validate_usage_source(cls, value: str) -> str:
        if value not in _USAGE_SOURCE_VALUES:
            raise ValueError(
                "usage_source must be one of {0}".format(_USAGE_SOURCE_VALUES)
            )
        return value

    @field_validator("total_provider_cost_status")
    @classmethod
    def _validate_total_provider_cost_status(cls, value: str) -> str:
        if value not in _TOTAL_PROVIDER_COST_STATUS_VALUES:
            raise ValueError(
                "total_provider_cost_status must be one of {0}".format(
                    _TOTAL_PROVIDER_COST_STATUS_VALUES
                )
            )
        return value


class ReconciliationRecord(BaseModel):
    """Canonical reconciliation record stored in _server_ai_usage_reconciliation."""

    reconciliation_id: str
    user_id: str
    reservation_reference: str
    operation_id: str
    state: str = Field(
        ..., description="AMBIGUOUS_PENDING | USAGE_UNVERIFIED"
    )
    reason: str = Field(
        ..., description="timeout | missing_usage_metadata | provider_5xx | overrun"
    )
    estimated_minor_units: int = Field(..., ge=0)
    resolved_minor_units: Optional[int] = Field(default=None, ge=0)
    resolution: Optional[str] = Field(
        default=None, description="charged_estimate | refunded | partial_refund"
    )
    resolved_by: Optional[str] = None
    resolved_at: Optional[datetime] = None
    created_at: datetime

    @field_validator("state")
    @classmethod
    def _validate_state(cls, value: str) -> str:
        if value not in _RECONCILIATION_STATE_VALUES:
            raise ValueError(
                "state must be one of {0}".format(_RECONCILIATION_STATE_VALUES)
            )
        return value

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        if value not in _RECONCILIATION_REASON_VALUES:
            raise ValueError(
                "reason must be one of {0}".format(_RECONCILIATION_REASON_VALUES)
            )
        return value

    @field_validator("resolution")
    @classmethod
    def _validate_resolution(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in _RECONCILIATION_RESOLUTION_VALUES:
            raise ValueError(
                "resolution must be one of {0}".format(
                    _RECONCILIATION_RESOLUTION_VALUES
                )
            )
        return value




class FirestoreFinanceRepository:
    """Firestore-backed finance repository for operation budget tracking,

    extended reservation states, lease/fencing, and atomic settlement with
    idempotency.
    """

    def __init__(self, db: Optional[firestore.Client] = None) -> None:
        if db is None:
            import firebase_admin

            if not firebase_admin._apps:
                raise RuntimeError(
                    "Firebase not initialized. Call firebase_admin.initialize_app() first."
                )
            db = firestore.client()
        self.db = db

    # ------------------------------------------------------------------ helpers

    def _budget_ref(self, operation_id: str):
        return self.db.collection(_COL_OPERATION_BUDGETS).document(operation_id)

    def _reservations_collection(self):
        return self.db.collection(_COL_USAGE_RESERVATIONS)

    def _reservation_ref(self, operation_id: str):
        return self._reservations_collection().document(operation_id)

    def _settlement_ref(self, settlement_id: str):
        return self.db.collection(_COL_USAGE_SETTLEMENTS).document(settlement_id)

    def _reconciliation_ref(self, reconciliation_id: str):
        return self.db.collection(_COL_USAGE_RECONCILIATION).document(reconciliation_id)

    @staticmethod
    def _settlement_doc_id(user_id: str, reservation_reference: str) -> str:
        return _sha256("{0}:{1}:settlement".format(user_id, reservation_reference))

    @staticmethod
    def _reconciliation_doc_id(
        user_id: str, reservation_reference: str
    ) -> str:
        return _sha256("{0}:{1}:reconciliation".format(user_id, reservation_reference))

    @staticmethod
    def _require_fencing(record: ReservationRecord, fencing_token: int, worker_id: str) -> None:
        if record.fencing_token != fencing_token:
            raise FinanceStoreError(
                "Stale fencing token: reservation was modified by another worker"
            )
        if record.lease_owner is not None and record.lease_owner != worker_id:
            raise FinanceStoreError("Only the lease owner may mutate the reservation")

    # ------------------------------------------------------------------ operation budget

    def create_operation_budget(
        self,
        *,
        operation_id: str,
        user_id: str,
        wallet_type: str,
        approved_budget_minor_units: int,
        reserved_minor_units: int,
        team_id: Optional[str] = None,
        currency: str = "INR",
    ) -> OperationBudget:
        """Create an operation budget document."""
        budget = OperationBudgetManager.create(
            operation_id=operation_id,
            user_id=user_id,
            wallet_type=wallet_type,
            team_id=team_id,
            approved_budget_minor_units=approved_budget_minor_units,
            reserved_minor_units=reserved_minor_units,
            currency=currency,
        ).budget
        self._budget_ref(operation_id).set(budget.model_dump())
        logger.info(
            "Created operation budget: operation_id={0}, user_id={1}, approved={2}".format(
                operation_id, user_id, approved_budget_minor_units
            )
        )
        return budget

    def get_operation_budget(self, operation_id: str) -> Optional[OperationBudget]:
        """Read an operation budget document."""
        snapshot = self._budget_ref(operation_id).get()
        if not snapshot.exists:
            return None
        return OperationBudget(**snapshot.to_dict())

    def reserve_budget(self, operation_id: str, amount_minor_units: int) -> OperationBudget:
        """Atomically reserve budget headroom inside a Firestore transaction."""

        def _work(transaction):
            snapshot = transaction.get(self._budget_ref(operation_id))
            if not snapshot.exists:
                raise FinanceStoreError(
                    "Operation budget {0} not found".format(operation_id)
                )
            budget = OperationBudget(**snapshot.to_dict())
            manager = OperationBudgetManager(budget)
            budget = manager.reserve(amount_minor_units)
            transaction.set(self._budget_ref(operation_id), budget.model_dump())
            return budget

        return self.db.run_transaction(_work)

    def release_budget(
        self, operation_id: str, amount_minor_units: int
    ) -> OperationBudget:
        """Atomically release reserved budget headroom."""

        def _work(transaction):
            snapshot = transaction.get(self._budget_ref(operation_id))
            if not snapshot.exists:
                raise FinanceStoreError(
                    "Operation budget {0} not found".format(operation_id)
                )
            budget = OperationBudget(**snapshot.to_dict())
            manager = OperationBudgetManager(budget)
            budget = manager.release(amount_minor_units)
            transaction.set(self._budget_ref(operation_id), budget.model_dump())
            return budget

        return self.db.run_transaction(_work)

    # ------------------------------------------------------------------ reservations

    def create_reservation(
        self,
        *,
        quote_id: str,
        user_id: str,
        source: str,
        reference_id: str,
        amount_minor_units: int,
        estimated_minor_units: int,
        rate_version: str,
        model: str,
        team_id: Optional[str] = None,
        settlement_reference: Optional[str] = None,
    ) -> ReservationRecord:
        """Create a reservation document in Firestore."""
        record = ReservationRecord(
            operation_id=_sha256("reservation:{0}".format(quote_id)),
            quote_id=quote_id,
            user_id=user_id,
            team_id=team_id,
            source=source,
            reference_id=reference_id,
            amount_minor_units=amount_minor_units,
            estimated_minor_units=estimated_minor_units,
            rate_version=rate_version,
            model=model,
            state=ReservationState.RESERVED_LEASED,
            settlement_reference=settlement_reference,
            created_at=_now(),
            updated_at=_now(),
        )
        self._reservation_ref(record.operation_id).set(record.model_dump())
        logger.info(
            "Created reservation: operation_id={0}, quote_id={1}, user_id={2}".format(
                record.operation_id, quote_id, user_id
            )
        )
        return record

    def get_reservation(self, operation_id: str) -> Optional[ReservationRecord]:
        """Read a reservation document by operation id."""
        snapshot = self._reservation_ref(operation_id).get()
        if not snapshot.exists:
            return None
        return ReservationRecord(**snapshot.to_dict())

    def find_reservation_by_reference(
        self, user_id: str, reservation_reference: str
    ) -> Optional[ReservationRecord]:
        """Find a reservation by user_id and reference_id."""
        query = (
            self._reservations_collection()
            .where("user_id", "==", user_id)
            .where("reference_id", "==", reservation_reference)
        )
        docs = list(query.get())
        if not docs:
            return None
        if len(docs) > 1:
            raise FinanceStoreError(
                "Multiple reservations found for user {0}, reference {1}".format(
                    user_id, reservation_reference
                )
            )
        return ReservationRecord(**docs[0].to_dict())

    def acquire_lease(
        self,
        operation_id: str,
        worker_id: str,
        ttl_minutes: int = _DEFAULT_LEASE_TTL_MINUTES,
    ) -> ReservationRecord:
        """Acquire (or re-acquire) a lease on a reservation inside a transaction."""

        def _work(transaction):
            snapshot = transaction.get(self._reservation_ref(operation_id))
            if not snapshot.exists:
                raise FinanceStoreError("Reservation {0} not found".format(operation_id))
            record = ReservationRecord(**snapshot.to_dict())
            now = _now()
            if (
                record.lease_owner is not None
                and record.lease_expires_at is not None
                and record.lease_expires_at > now
                and record.lease_owner != worker_id
            ):
                raise FinanceStoreError(
                    "Reservation {0} already leased by {1}".format(
                        operation_id, record.lease_owner
                    )
                )
            record = record.model_copy(
                update={
                    "lease_owner": worker_id,
                    "lease_expires_at": now + timedelta(minutes=ttl_minutes),
                    "heartbeat_at": now,
                    "fencing_token": record.fencing_token + 1,
                    "updated_at": now,
                }
            )
            transaction.set(self._reservation_ref(operation_id), record.model_dump())
            return record

        return self.db.run_transaction(_work)

    def heartbeat(
        self,
        operation_id: str,
        worker_id: str,
        fencing_token: int,
    ) -> ReservationRecord:
        """Refresh the lease heartbeat inside a transaction."""

        def _work(transaction):
            snapshot = transaction.get(self._reservation_ref(operation_id))
            if not snapshot.exists:
                raise FinanceStoreError("Reservation {0} not found".format(operation_id))
            record = ReservationRecord(**snapshot.to_dict())
            self._require_fencing(record, fencing_token, worker_id)
            now = _now()
            record = record.model_copy(
                update={
                    "heartbeat_at": now,
                    "lease_expires_at": now
                    + timedelta(minutes=_DEFAULT_LEASE_TTL_MINUTES),
                    "fencing_token": record.fencing_token + 1,
                    "updated_at": now,
                }
            )
            transaction.set(self._reservation_ref(operation_id), record.model_dump())
            return record

        return self.db.run_transaction(_work)

    def mark_provider_invocation_started(
        self,
        operation_id: str,
        worker_id: str,
        fencing_token: int,
    ) -> ReservationRecord:
        """Mark provider_invocation_started = true inside a transaction."""

        def _work(transaction):
            snapshot = transaction.get(self._reservation_ref(operation_id))
            if not snapshot.exists:
                raise FinanceStoreError("Reservation {0} not found".format(operation_id))
            record = ReservationRecord(**snapshot.to_dict())
            self._require_fencing(record, fencing_token, worker_id)
            record = record.model_copy(
                update={
                    "provider_invocation_started": True,
                    "fencing_token": record.fencing_token + 1,
                    "updated_at": _now(),
                }
            )
            transaction.set(self._reservation_ref(operation_id), record.model_dump())
            return record

        return self.db.run_transaction(_work)

    def transition_state(
        self,
        operation_id: str,
        expected_state: ReservationState,
        new_state: ReservationState,
        expected_fencing_token: int,
        worker_id: Optional[str] = None,
    ) -> ReservationRecord:
        """Atomically transition state when state and fencing token both match."""

        def _work(transaction):
            snapshot = transaction.get(self._reservation_ref(operation_id))
            if not snapshot.exists:
                raise FinanceStoreError("Reservation {0} not found".format(operation_id))
            record = ReservationRecord(**snapshot.to_dict())
            if record.state != expected_state:
                raise FinanceStoreError(
                    "Reservation {0} is in state {1}, expected {2}".format(
                        operation_id, record.state.value, expected_state.value
                    )
                )
            self._require_fencing(record, expected_fencing_token, worker_id or record.lease_owner or "")
            update: dict[str, Any] = {
                "state": new_state,
                "fencing_token": record.fencing_token + 1,
                "updated_at": _now(),
            }
            record = record.model_copy(update=update)
            transaction.set(self._reservation_ref(operation_id), record.model_dump())
            return record

        return self.db.run_transaction(_work)




    # ------------------------------------------------------------------ settlement

    def settle_credits(
        self,
        *,
        user_id: str,
        reservation_reference: str,
        final_customer_charge_minor_units: int,
        customer_charge_minor_units: Optional[int] = None,
        juris_absorbed_minor_units: int = 0,
        actual_provider_cost_minor_units: Optional[int] = None,
        known_provider_cost_minor_units: Optional[int] = None,
        unpriced_usage_token_count: int = 0,
        actual_input_tokens: int = 0,
        actual_output_tokens: int = 0,
        actual_thinking_tokens: int = 0,
        actual_cached_tokens: int = 0,
        actual_tool_use_prompt_tokens: int = 0,
        provider_cost_inr: Optional[float] = None,
        fx_rate: Optional[float] = None,
        rate_version: str = "",
        margin_percent: float = 0.0,
        taxable_value_inr: Optional[float] = None,
        gst_rate: float = 0.0,
        gst_amount_inr: Optional[float] = None,
        final_charge_inr: Optional[float] = None,
        usage_verified: bool = False,
        usage_source: str = "estimated",
        total_provider_cost_status: str = "unavailable",
    ) -> dict:
        """Atomically settle credits for a reservation with idempotency.

        The settlement document id is ``sha256("{userId}:{reservationReference}:settlement")``.
        An identical replay returns the cached result; a mismatched replay raises
        ``TokenOperationConflict``. All reads are performed before any writes inside
        the transaction, so an aborted transaction leaves nothing visible.
        """
        if customer_charge_minor_units is None:
            customer_charge_minor_units = final_customer_charge_minor_units

        settlement_id = self._settlement_doc_id(user_id, reservation_reference)
        settlement_ref = self._settlement_ref(settlement_id)
        now = _now()

        def _work(transaction):
            # ------------------------------------------------------------------ ALL READS FIRST
            settlement_snapshot = transaction.get(settlement_ref)
            if settlement_snapshot.exists:
                existing = SettlementRecord(**settlement_snapshot.to_dict())
                if (
                    existing.user_id == user_id
                    and existing.reservation_reference == reservation_reference
                    and existing.customer_charge_minor_units
                    == customer_charge_minor_units
                ):
                    logger.info(
                        "Idempotent settlement replay: settlement_id={0}".format(
                            settlement_id
                        )
                    )
                    return existing.model_dump()
                raise TokenOperationConflict(
                    "Settlement replay parameter mismatch for settlement {0}".format(
                        settlement_id
                    )
                )

            reservation = self._find_reservation_in_transaction(
                transaction, user_id, reservation_reference
            )
            original_reservation_amount = reservation.amount_minor_units
            operation_id = reservation.operation_id

            budget_snapshot = transaction.get(self._budget_ref(operation_id))
            if not budget_snapshot.exists:
                raise FinanceStoreError(
                    "Operation budget {0} not found".format(operation_id)
                )
            budget = OperationBudget(**budget_snapshot.to_dict())

            # Validate: final_customer_charge <= approved - settled (before mutation)
            headroom = budget.approved_budget_minor_units - budget.settled_minor_units
            if final_customer_charge_minor_units > headroom:
                raise BudgetExceededError(
                    "Settlement charge {0} exceeds available headroom {1} for operation {2}".format(
                        final_customer_charge_minor_units, headroom, operation_id
                    )
                )

            # ------------------------------------------------------------------ ALL WRITES
            # Release the FULL original reservation, then add the settled charge.
            manager = OperationBudgetManager(budget)
            budget = manager.settle(
                reserved_minor_units=original_reservation_amount,
                settled_minor_units=final_customer_charge_minor_units,
            )
            transaction.set(self._budget_ref(operation_id), budget.model_dump())

            # Advance reservation to SETTLED and record the settlement reference.
            reservation = reservation.model_copy(
                update={
                    "state": ReservationState.SETTLED,
                    "settlement_reference": settlement_id,
                    "fencing_token": reservation.fencing_token + 1,
                    "updated_at": now,
                }
            )
            transaction.set(
                self._reservation_ref(operation_id), reservation.model_dump()
            )

            settlement = SettlementRecord(
                settlement_id=settlement_id,
                user_id=user_id,
                reservation_reference=reservation_reference,
                operation_id=operation_id,
                customer_charge_minor_units=customer_charge_minor_units,
                juris_absorbed_minor_units=juris_absorbed_minor_units,
                actual_provider_cost_minor_units=actual_provider_cost_minor_units,
                known_provider_cost_minor_units=known_provider_cost_minor_units,
                unpriced_usage_token_count=unpriced_usage_token_count,
                actual_input_tokens=actual_input_tokens,
                actual_output_tokens=actual_output_tokens,
                actual_thinking_tokens=actual_thinking_tokens,
                actual_cached_tokens=actual_cached_tokens,
                actual_tool_use_prompt_tokens=actual_tool_use_prompt_tokens,
                provider_cost_inr=provider_cost_inr,
                fx_rate=fx_rate,
                rate_version=rate_version,
                margin_percent=margin_percent,
                taxable_value_inr=taxable_value_inr,
                gst_rate=gst_rate,
                gst_amount_inr=gst_amount_inr,
                final_charge_inr=final_charge_inr,
                usage_verified=usage_verified,
                usage_source=usage_source,
                total_provider_cost_status=total_provider_cost_status,
                created_at=now,
                updated_at=now,
            )
            transaction.set(settlement_ref, settlement.model_dump())

            result = settlement.model_dump()
            result["budget_after"] = budget.model_dump()
            result["reservation_after"] = reservation.model_dump()
            return result

        return self.db.run_transaction(_work)

    @staticmethod
    def _find_reservation_in_transaction(
        transaction, user_id: str, reservation_reference: str
    ) -> ReservationRecord:
        query = (
            transaction.collection(_COL_USAGE_RESERVATIONS)
            .where("user_id", "==", user_id)
            .where("reference_id", "==", reservation_reference)
        )
        docs = list(transaction.get(query))
        if not docs:
            raise FinanceStoreError(
                "Reservation not found for user {0}, reference {1}".format(
                    user_id, reservation_reference
                )
            )
        if len(docs) > 1:
            raise FinanceStoreError(
                "Multiple reservations found for user {0}, reference {1}".format(
                    user_id, reservation_reference
                )
            )
        return ReservationRecord(**docs[0].to_dict())

    def get_settlement(self, settlement_id: str) -> Optional[SettlementRecord]:
        """Read a settlement document by id."""
        snapshot = self._settlement_ref(settlement_id).get()
        if not snapshot.exists:
            return None
        return SettlementRecord(**snapshot.to_dict())




    # ------------------------------------------------------------------ reconciliation

    def create_reconciliation_record(
        self,
        *,
        user_id: str,
        reservation_reference: str,
        operation_id: str,
        state: str,
        reason: str,
        estimated_minor_units: int,
    ) -> ReconciliationRecord:
        """Create a reconciliation record."""
        reconciliation_id = self._reconciliation_doc_id(user_id, reservation_reference)
        record = ReconciliationRecord(
            reconciliation_id=reconciliation_id,
            user_id=user_id,
            reservation_reference=reservation_reference,
            operation_id=operation_id,
            state=state,
            reason=reason,
            estimated_minor_units=estimated_minor_units,
            created_at=_now(),
        )
        self._reconciliation_ref(reconciliation_id).set(record.model_dump())
        logger.info(
            "Created reconciliation: reconciliation_id={0}, state={1}, reason={2}".format(
                reconciliation_id, state, reason
            )
        )
        return record

    def get_reconciliation(self, reconciliation_id: str) -> Optional[ReconciliationRecord]:
        """Read a reconciliation document by id."""
        snapshot = self._reconciliation_ref(reconciliation_id).get()
        if not snapshot.exists:
            return None
        return ReconciliationRecord(**snapshot.to_dict())

    def resolve_reconciliation(
        self,
        *,
        reconciliation_id: str,
        resolution: str,
        resolved_minor_units: Optional[int],
        resolved_by: str,
    ) -> ReconciliationRecord:
        """Resolve a reconciliation record."""
        resolved_at = _now()

        def _work(transaction):
            snapshot = transaction.get(self._reconciliation_ref(reconciliation_id))
            if not snapshot.exists:
                raise FinanceStoreError(
                    "Reconciliation {0} not found".format(reconciliation_id)
                )
            record = ReconciliationRecord(**snapshot.to_dict())
            record = record.model_copy(
                update={
                    "resolution": resolution,
                    "resolved_minor_units": resolved_minor_units,
                    "resolved_by": resolved_by,
                    "resolved_at": resolved_at,
                }
            )
            transaction.set(
                self._reconciliation_ref(reconciliation_id), record.model_dump()
            )
            return record

        return self.db.run_transaction(_work)

    # ------------------------------------------------------------------ reclamation

    def reclaim_expired_leases(self) -> list[dict[str, Any]]:
        """Reclaim expired leases across reservations.

        Only RESERVED_LEASED reservations with provider_invocation_started ==
        false and an expired lease are reclaimed (lease cleared, state left at
        RESERVED_LEASED).

        GENERATING reservations are never reclaimed solely on lease expiry: they
        move to AMBIGUOUS_PENDING instead and a reconciliation record is created.

        Each reclamation is performed in its own atomic transaction that checks
        the current state, the absence of a settlement reference, and that the
        provider invocation has not started.

        Returns a list of per-reservation outcome dicts.
        """
        now = _now()
        query = (
            self._reservations_collection()
            .where("lease_expires_at", "<", now)
        )
        docs = list(query.get())
        outcomes: list[dict[str, Any]] = []

        for doc in docs:
            record = ReservationRecord(**doc.to_dict())
            if record.settlement_reference is not None:
                continue
            if record.provider_invocation_started:
                continue

            outcome = self._reclaim_one(record)
            if outcome is not None:
                outcomes.append(outcome)

        return outcomes

    def _reclaim_one(self, record: ReservationRecord) -> Optional[dict[str, Any]]:
        """Reclaim a single expired lease inside an atomic transaction.

        Returns an outcome dict, or None if the reservation is no longer
        reclaimable (e.g. state changed concurrently).
        """
        operation_id = record.operation_id

        def _work(transaction):
            snapshot = transaction.get(self._reservation_ref(operation_id))
            if not snapshot.exists:
                return None
            current = ReservationRecord(**snapshot.to_dict())

            # Re-check preconditions under the transaction.
            if current.settlement_reference is not None:
                return None
            if current.provider_invocation_started:
                return None
            if current.state not in (
                ReservationState.RESERVED_LEASED,
                ReservationState.GENERATING,
            ):
                return None

            now = _now()
            if (
                current.lease_expires_at is None
                or current.lease_expires_at > now
            ):
                return None

            if current.state == ReservationState.RESERVED_LEASED:
                updated = current.model_copy(
                    update={
                        "lease_owner": None,
                        "lease_expires_at": None,
                        "heartbeat_at": None,
                        "fencing_token": current.fencing_token + 1,
                        "updated_at": now,
                    }
                )
                transaction.set(
                    self._reservation_ref(operation_id), updated.model_dump()
                )
                return {
                    "operation_id": operation_id,
                    "action": "released",
                    "state": ReservationState.RESERVED_LEASED.value,
                }

            # GENERATING -> AMBIGUOUS_PENDING (never reclaim outright).
            updated = current.model_copy(
                update={
                    "state": ReservationState.AMBIGUOUS_PENDING,
                    "lease_owner": None,
                    "lease_expires_at": None,
                    "heartbeat_at": None,
                    "fencing_token": current.fencing_token + 1,
                    "updated_at": now,
                }
            )
            transaction.set(
                self._reservation_ref(operation_id), updated.model_dump()
            )

            reconciliation_id = self._reconciliation_doc_id(
                current.user_id, current.reference_id
            )
            reconciliation = ReconciliationRecord(
                reconciliation_id=reconciliation_id,
                user_id=current.user_id,
                reservation_reference=current.reference_id,
                operation_id=operation_id,
                state="AMBIGUOUS_PENDING",
                reason="timeout",
                estimated_minor_units=current.estimated_minor_units,
                created_at=now,
            )
            transaction.set(
                self._reconciliation_ref(reconciliation_id),
                reconciliation.model_dump(),
            )
            return {
                "operation_id": operation_id,
                "action": "moved_to_ambiguous",
                "state": ReservationState.AMBIGUOUS_PENDING.value,
                "reconciliation_id": reconciliation_id,
            }

        return self.db.run_transaction(_work)


__all__ = [
    "TokenOperationConflict",
    "FinanceStoreError",
    "SettlementRecord",
    "ReconciliationRecord",
    "FirestoreFinanceRepository",
]


