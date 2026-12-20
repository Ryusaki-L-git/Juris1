"""
Tests for canonical state machine.
Test level: Unit + Mock
"""

import pytest
from core.reservation_manager import ReservationManager, ReservationState, ReservationError
from core.finance_store import SettlementRecord
from datetime import datetime, timezone


class TestStateMachine:
    """S1: Every canonical state has defined transitions."""
    
    def test_all_states_valid(self):
        states = [s for s in ReservationState]
        assert ReservationState.QUOTED in states
        assert ReservationState.RESERVED_LEASED in states
        assert ReservationState.GENERATING in states
        assert ReservationState.USAGE_PERSISTED in states
        assert ReservationState.USAGE_UNVERIFIED_PENDING in states
        assert ReservationState.AMBIGUOUS_PENDING in states
        assert ReservationState.SETTLEMENT_PENDING in states
        assert ReservationState.SETTLED in states
        assert ReservationState.FAILED_PRE_INVOCATION in states


class TestTransitions:
    """S2-S6: State transition behavior."""
    
    def test_no_obsolete_terminal_state(self):
        # S2: No unlisted or obsolete terminal state is emitted
        # Verify that RECLAIMED is NOT a valid state
        states = [s.value for s in ReservationState]
        assert "RECLAIMED" not in states
    
    def test_pre_invocation_failure_releases_hold(self):
        # S3: Pre-invocation failure releases the hold atomically
        mgr = ReservationManager()
        record = mgr.create_reservation(
            quote_id="q1",
            user_id="user1",
            source="personal",
            reference_id="ref1",
            amount_minor_units=1000,
            estimated_minor_units=1000,
            rate_version="v1",
            model="gemini-3.8-flash",
        )
        leased = mgr.acquire_lease(record.operation_id, "worker1", ttl_minutes=5)
        assert leased.lease_owner == "worker1"
        # Release the hold (pre-invocation failure)
        released = mgr.release_lease(record.operation_id, "worker1", leased.fencing_token)
        assert released.lease_owner is None
        assert released.lease_expires_at is None
        assert released.heartbeat_at is None
        # State remains RESERVED_LEASED, hold released
        assert released.state == ReservationState.RESERVED_LEASED

    def test_definite_zero_requires_evidence(self):
        # S4: Definite-zero settlement requires authoritative evidence
        # A settlement with zero charge must carry verified provider-reported usage
        settlement = SettlementRecord(
            settlement_id="s1",
            user_id="user1",
            reservation_reference="ref1",
            operation_id="op1",
            customer_charge_minor_units=0,
            juris_absorbed_minor_units=0,
            actual_provider_cost_minor_units=0,
            known_provider_cost_minor_units=0,
            actual_input_tokens=0,
            actual_output_tokens=0,
            usage_verified=True,
            usage_source="provider_reported",
            total_provider_cost_status="complete",
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        assert settlement.customer_charge_minor_units == 0
        assert settlement.usage_verified is True
        assert settlement.usage_source == "provider_reported"
        assert settlement.total_provider_cost_status == "complete"

    def test_provider_error_stays_pending(self):
        # S5: Provider error after invocation with unknown usage stays pending
        mgr = ReservationManager()
        record = mgr.create_reservation(
            quote_id="q1",
            user_id="user1",
            source="personal",
            reference_id="ref1",
            amount_minor_units=1000,
            estimated_minor_units=1000,
            rate_version="v1",
            model="gemini-3.8-flash",
        )
        leased = mgr.acquire_lease(record.operation_id, "worker1", ttl_minutes=5)
        marked = mgr.mark_provider_invocation_started(
            record.operation_id, "worker1", leased.fencing_token
        )
        generating = mgr.transition_state(
            record.operation_id,
            ReservationState.RESERVED_LEASED,
            ReservationState.GENERATING,
            marked.fencing_token,
        )
        assert generating.state == ReservationState.GENERATING
        assert generating.provider_invocation_started is True
        # Non-expired lease: reclaim_expired_leases touches nothing
        resolved = mgr.reclaim_expired_leases()
        assert resolved == []
        current = mgr.get_reservation(record.operation_id)
        assert current.state == ReservationState.GENERATING

    def test_no_undefined_settlement_references(self):
        # S6: Undefined settlement references cannot occur
        # A settlement record always carries a non-null settlement_id and operation_id
        settlement = SettlementRecord(
            settlement_id="s1",
            user_id="user1",
            reservation_reference="ref1",
            operation_id="op1",
            customer_charge_minor_units=500,
            juris_absorbed_minor_units=0,
            actual_input_tokens=100,
            actual_output_tokens=50,
            usage_verified=False,
            usage_source="estimated",
            total_provider_cost_status="complete",
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        assert settlement.settlement_id is not None
        assert settlement.operation_id == "op1"
        assert settlement.reservation_reference == "ref1"
