"""Reservation lifecycle manager for the JURIS billing system.

Tracks a token reservation from quote through settlement. Every mutation of a
record is guarded by a monotonic fencing token so a stale worker cannot
overwrite the work of a newer one. Lease expiry is explicitly *not* treated as
proof that the provider stopped processing: only a RESERVED_LEASED reservation
that has not yet started its provider invocation may be reclaimed, and a
GENERATING reservation whose lease expires moves to AMBIGUOUS_PENDING rather
than being reclaimed.

The store is an in-memory dict keyed by operation_id, guarded by a reentrant
lock so that every state transition is atomic. Follows the quote-store pattern
used by core/ai_usage_confirmations.py (deterministic ids, protected
references, monotonic fencing).
"""

from __future__ import annotations

import hashlib
import threading
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field


class ReservationState(str, Enum):
    QUOTED = "QUOTED"
    RESERVED_LEASED = "RESERVED_LEASED"
    GENERATING = "GENERATING"
    USAGE_PERSISTED = "USAGE_PERSISTED"
    USAGE_UNVERIFIED_PENDING = "USAGE_UNVERIFIED_PENDING"
    AMBIGUOUS_PENDING = "AMBIGUOUS_PENDING"
    SETTLEMENT_PENDING = "SETTLEMENT_PENDING"
    SETTLED = "SETTLED"
    FAILED_PRE_INVOCATION = "FAILED_PRE_INVOCATION"


class ReservationError(Exception):
    """Raised when a reservation operation cannot be completed."""


class ReservationRecord(BaseModel):
    """Canonical reservation record.

    quote_id is a protected reference, never a raw provider token.
    encing_token is monotonic and incremented on every state change.
    """

    operation_id: str = Field(..., description="Deterministic id derived from quote_id")
    quote_id: Optional[str] = Field(
        None, description="Protected reference to the originating quote (not a raw token)"
    )
    user_id: str
    team_id: Optional[str] = None
    source: Literal["personal", "team"]
    reference_id: str
    amount_minor_units: int = Field(..., description="R, the reserved amount in minor units")
    estimated_minor_units: int = Field(..., description="Per-call estimate in minor units")
    rate_version: str
    model: str
    lease_owner: Optional[str] = Field(None, description="Worker/process id holding the lease")
    lease_expires_at: Optional[datetime] = None
    heartbeat_at: Optional[datetime] = None
    fencing_token: int = Field(0, description="Monotonic fencing token, incremented on each state change")
    provider_invocation_started: bool = Field(
        False, description="Written to true immediately before the provider network call"
    )
    state: ReservationState
    settlement_reference: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class ReservationManager:
    def __init__(self) -> None:
        self._records: dict[str, ReservationRecord] = {}
        self._lease_ttls: dict[str, int] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ helpers

    def _now(self) -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _operation_id(quote_id: str) -> str:
        return hashlib.sha256(f"reservation:{quote_id}".encode("utf-8")).hexdigest()

    def _require(self, condition: bool, message: str) -> None:
        if not condition:
            raise ReservationError(message)

    # ------------------------------------------------------------------ create

    def create_reservation(
        self,
        *,
        quote_id: str,
        user_id: str,
        source: Literal["personal", "team"],
        reference_id: str,
        amount_minor_units: int,
        estimated_minor_units: int,
        rate_version: str,
        model: str,
        team_id: Optional[str] = None,
        settlement_reference: Optional[str] = None,
    ) -> ReservationRecord:
        """Create a reservation with state RESERVED_LEASED and no active lease.

        provider_invocation_started is false. fencing_token starts at 0.
        """
        now = self._now()
        record = ReservationRecord(
            operation_id=self._operation_id(quote_id),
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
            created_at=now,
            updated_at=now,
        )
        with self._lock:
            self._records[record.operation_id] = record
        return record

    def get_reservation(self, operation_id: str) -> Optional[ReservationRecord]:
        with self._lock:
            return self._records.get(operation_id)

    # ------------------------------------------------------------------ leases

    def acquire_lease(
        self,
        operation_id: str,
        worker_id: str,
        ttl_minutes: int,
    ) -> ReservationRecord:
        """Acquire (or re-acquire) a lease on a reservation.

        Fails if another worker holds a non-expired lease. On success the caller
        becomes the lease owner and receives the current fencing token, which
        must be presented on every subsequent mutation.
        """
        if isinstance(ttl_minutes, bool) or not isinstance(ttl_minutes, int) or ttl_minutes <= 0:
            raise ReservationError("ttl_minutes must be a positive integer")
        now = self._now()
        with self._lock:
            record = self._records.get(operation_id)
            self._require(record is not None, f"Reservation {operation_id} not found")
            if record.lease_owner is not None and record.lease_expires_at is not None and record.lease_expires_at > now:
                self._require(
                    record.lease_owner == worker_id and False,
                    f"Reservation {operation_id} already leased by {record.lease_owner}",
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
            self._records[operation_id] = record
            self._lease_ttls[operation_id] = ttl_minutes
        return record

    def release_lease(self, operation_id: str, worker_id: str, fencing_token: int) -> ReservationRecord:
        """Release a held lease. Requires matching worker id and fencing token."""
        with self._lock:
            record = self._records.get(operation_id)
            self._require(record is not None, f"Reservation {operation_id} not found")
            self._require(record.fencing_token == fencing_token, "Stale fencing token: reservation was modified by another worker")
            self._require(record.lease_owner == worker_id, "Only the lease owner may release the lease")
            record = record.model_copy(
                update={
                    "lease_owner": None,
                    "lease_expires_at": None,
                    "heartbeat_at": None,
                    "fencing_token": record.fencing_token + 1,
                    "updated_at": self._now(),
                }
            )
            self._records[operation_id] = record
            self._lease_ttls.pop(operation_id, None)
        return record

    def heartbeat(
        self,
        operation_id: str,
        worker_id: str,
        fencing_token: int,
    ) -> ReservationRecord:
        """Refresh the lease heartbeat. Requires matching worker id and fencing token."""
        now = self._now()
        with self._lock:
            record = self._records.get(operation_id)
            self._require(record is not None, f"Reservation {operation_id} not found")
            self._require(record.fencing_token == fencing_token, "Stale fencing token: reservation was modified by another worker")
            self._require(record.lease_owner == worker_id, "Only the lease owner may heartbeat")
            ttl = self._lease_ttls.get(operation_id)
            self._require(ttl is not None, f"No lease ttl recorded for {operation_id}")
            record = record.model_copy(
                update={
                    "heartbeat_at": now,
                    "lease_expires_at": now + timedelta(minutes=ttl),
                    "fencing_token": record.fencing_token + 1,
                    "updated_at": now,
                }
            )
            self._records[operation_id] = record
        return record

    # ------------------------------------------------------------------ invocation marker

    def mark_provider_invocation_started(
        self,
        operation_id: str,
        worker_id: str,
        fencing_token: int,
    ) -> ReservationRecord:
        """Mark provider_invocation_started = true immediately before the provider network call.

        Fenced like any other state change: a stale worker cannot flip this flag.
        Setting the flag is not, by itself, proof that the provider call
        completed or that Gemini stopped processing.
        """
        with self._lock:
            record = self._records.get(operation_id)
            self._require(record is not None, f"Reservation {operation_id} not found")
            self._require(record.fencing_token == fencing_token, "Stale fencing token: reservation was modified by another worker")
            self._require(
                record.lease_owner is None or record.lease_owner == worker_id,
                "Only the lease holder may mark the provider invocation as started",
            )
            record = record.model_copy(
                update={
                    "provider_invocation_started": True,
                    "fencing_token": record.fencing_token + 1,
                    "updated_at": self._now(),
                }
            )
            self._records[operation_id] = record
        return record

    # ------------------------------------------------------------------ transitions

    def transition_state(
        self,
        operation_id: str,
        expected_state: ReservationState,
        new_state: ReservationState,
        expected_fencing_token: int,
    ) -> ReservationRecord:
        """Atomically transition state when state and fencing token both match.

        A stale worker whose fencing token no longer matches cannot advance the
        state.
        """
        with self._lock:
            record = self._records.get(operation_id)
            self._require(record is not None, f"Reservation {operation_id} not found")
            self._require(record.state == expected_state, f"Reservation {operation_id} is in state {record.state.value}, expected {expected_state.value}")
            self._require(record.fencing_token == expected_fencing_token, "Stale fencing token: reservation was modified by another worker")
            record = record.model_copy(
                update={
                    "state": new_state,
                    "fencing_token": record.fencing_token + 1,
                    "updated_at": self._now(),
                }
            )
            self._records[operation_id] = record
        return record

    # ------------------------------------------------------------------ reclaim

    def reclaim_expired_leases(self) -> list[str]:
        """Reclaim leases that expired without a provider invocation.

        Only RESERVED_LEASED reservations with provider_invocation_started ==
        false and an expired lease are reclaimed (lease cleared, state left at
        RESERVED_LEASED so the reservation can be re-leased).

        GENERATING reservations are never reclaimed solely on lease expiry:
        lease expiry is not proof that Gemini stopped processing, so they move
        to AMBIGUOUS_PENDING instead.

        Returns the operation ids that were reclaimed or moved to ambiguous.
        """
        now = self._now()
        resolved: list[str] = []
        with self._lock:
            for operation_id, record in list(self._records.items()):
                if record.lease_expires_at is None or record.lease_expires_at > now:
                    continue
                if record.state == ReservationState.RESERVED_LEASED and not record.provider_invocation_started:
                    record = record.model_copy(
                        update={
                            "lease_owner": None,
                            "lease_expires_at": None,
                            "heartbeat_at": None,
                            "fencing_token": record.fencing_token + 1,
                            "updated_at": now,
                        }
                    )
                    self._records[operation_id] = record
                    self._lease_ttls.pop(operation_id, None)
                    resolved.append(operation_id)
                elif record.state == ReservationState.GENERATING:
                    record = record.model_copy(
                        update={
                            "state": ReservationState.AMBIGUOUS_PENDING,
                            "lease_owner": None,
                            "lease_expires_at": None,
                            "heartbeat_at": None,
                            "fencing_token": record.fencing_token + 1,
                            "updated_at": now,
                        }
                    )
                    self._records[operation_id] = record
                    self._lease_ttls.pop(operation_id, None)
                    resolved.append(operation_id)
        return resolved
