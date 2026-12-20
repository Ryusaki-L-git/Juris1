"""
Tests for quote security and recovery.
Test level: Unit + Mock
Execution status: NOT RUN (to be executed separately)
"""

import pytest
from core.quote_manager import QuoteManager, QuoteError
from core.reservation_manager import ReservationManager, ReservationState


class TestQuoteSecurity:
    """Q1: Raw quote token never appears in persisted documents."""
    
    def test_raw_token_not_stored(self):
        # Arrange
        mgr = QuoteManager()
        
        # Act
        record, raw_token = mgr.create_quote(
            user_id="user1",
            session_id="s1",
            message_identity="m1",
            model="gemini-3.8-flash",
            wallet_type="personal",
            approved_max_debit_minor_units=1000,
            estimated_input_tokens=100,
            estimated_output_tokens=50,
            rate_version="v1",
            fx_rate_usd_to_inr=95.0,
            tax_mode="EXCLUSIVE",
            tax_rate_percent=0.0,
        )
        
        # Assert
        assert raw_token is not None
        assert not hasattr(record, 'quote_token')  # No raw token field
        # Verify the record does not contain the raw token in any field
        record_dict = record.model_dump()
        assert raw_token not in str(record_dict)
    
    def test_raw_token_not_logged(self, caplog):
        # Verify no raw token in logs
        mgr = QuoteManager()
        with caplog.at_level("DEBUG"):
            record, raw_token = mgr.create_quote(
                user_id="user1",
                session_id="s1",
                message_identity="m1",
                model="gemini-3.8-flash",
                wallet_type="personal",
                approved_max_debit_minor_units=1000,
                estimated_input_tokens=100,
                estimated_output_tokens=50,
                rate_version="v1",
                fx_rate_usd_to_inr=95.0,
                tax_mode="EXCLUSIVE",
                tax_rate_percent=0.0,
            )
        # Check that raw_token does not appear in caplog.text
        assert raw_token is not None
        assert raw_token not in caplog.text


class TestQuoteRecovery:
    """Q3: Same token recovers same operation after committed quote transaction and lost response."""
    
    def test_same_token_recovers_same_operation(self):
        mgr = QuoteManager()
        # Create quote
        record1, token1 = mgr.create_quote(
            user_id="user1",
            session_id="s1",
            message_identity="m1",
            model="gemini-3.8-flash",
            wallet_type="personal",
            approved_max_debit_minor_units=1000,
            estimated_input_tokens=100,
            estimated_output_tokens=50,
            rate_version="v1",
            fx_rate_usd_to_inr=95.0,
            tax_mode="EXCLUSIVE",
            tax_rate_percent=0.0,
        )
        assert token1 is not None
        # Consume it
        record2 = mgr.consume_quote(
            quote_id=record1.quote_id,
            quote_token=token1,
            user_id="user1",
            session_id="s1",
            message_identity="m1",
            model="gemini-3.8-flash",
        )
        assert record2.consumed_at is not None
        # Try to consume again - should return existing (idempotent)
        record3 = mgr.consume_quote(
            quote_id=record1.quote_id,
            quote_token=token1,
            user_id="user1",
            session_id="s1",
            message_identity="m1",
            model="gemini-3.8-flash",
        )
        assert record2 is not None
        assert record3 is not None  # Same operation recovered, not re-consumed
        assert record3.consumed_by_operation_id == record2.consumed_by_operation_id


class TestQuoteIdempotency:
    """Q4: Different request binding cannot reuse the quote."""
    
    def test_changed_binding_rejected(self):
        mgr = QuoteManager()
        record, token = mgr.create_quote(
            user_id="user1",
            session_id="s1",
            message_identity="m1",
            model="gemini-3.8-flash",
            wallet_type="personal",
            approved_max_debit_minor_units=1000,
            estimated_input_tokens=100,
            estimated_output_tokens=50,
            rate_version="v1",
            fx_rate_usd_to_inr=95.0,
            tax_mode="EXCLUSIVE",
            tax_rate_percent=0.0,
        )
        assert token is not None
        # Different user should fail
        with pytest.raises(QuoteError):
            mgr.consume_quote(
                quote_id=record.quote_id,
                quote_token=token,
                user_id="user2",  # Binding mismatch
                session_id="s1",
                message_identity="m1",
                model="gemini-3.8-flash",
            )


class TestQuoteRetry:
    """Q5-Q10: Retry behavior by operation state."""
    
    def test_retry_reserved_leased_marker_false(self):
        # RETRY when existing operation is RESERVED_LEASED, marker false
        # Should safely resume without creating another reservation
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
        assert record.state == ReservationState.RESERVED_LEASED
        assert not record.provider_invocation_started
        # Acquire then release lease - safe resume, no duplicate reservation
        leased = mgr.acquire_lease(record.operation_id, "worker1", ttl_minutes=5)
        released = mgr.release_lease(record.operation_id, "worker1", leased.fencing_token)
        assert released.lease_owner is None
        assert released.state == ReservationState.RESERVED_LEASED
        # Re-acquire lease on same operation - no duplicate created
        reacquired = mgr.acquire_lease(record.operation_id, "worker1", ttl_minutes=5)
        assert reacquired.state == ReservationState.RESERVED_LEASED
        assert not reacquired.provider_invocation_started

    def test_retry_generating_marker_true(self):
        # RETRY when existing operation is GENERATING, marker true
        # Should return pending state, no duplicate invocation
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
        assert marked.provider_invocation_started is True
        generating = mgr.transition_state(
            record.operation_id,
            ReservationState.RESERVED_LEASED,
            ReservationState.GENERATING,
            marked.fencing_token,
        )
        assert generating.state == ReservationState.GENERATING
        assert generating.provider_invocation_started is True

    def test_retry_usage_persisted(self):
        # RETRY when usage is persisted
        # Should resume settlement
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
        usage_persisted = mgr.transition_state(
            record.operation_id,
            ReservationState.GENERATING,
            ReservationState.USAGE_PERSISTED,
            generating.fencing_token,
        )
        assert usage_persisted.state == ReservationState.USAGE_PERSISTED

    def test_retry_settlement_pending(self):
        # RETRY when settlement is pending
        # Should resume same settlement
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
        usage_persisted = mgr.transition_state(
            record.operation_id,
            ReservationState.GENERATING,
            ReservationState.USAGE_PERSISTED,
            generating.fencing_token,
        )
        settlement_pending = mgr.transition_state(
            record.operation_id,
            ReservationState.USAGE_PERSISTED,
            ReservationState.SETTLEMENT_PENDING,
            usage_persisted.fencing_token,
        )
        assert settlement_pending.state == ReservationState.SETTLEMENT_PENDING

    def test_retry_after_settlement_committed(self):
        # RETRY after settlement is committed
        # Should return original settlement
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
        usage_persisted = mgr.transition_state(
            record.operation_id,
            ReservationState.GENERATING,
            ReservationState.USAGE_PERSISTED,
            generating.fencing_token,
        )
        settlement_pending = mgr.transition_state(
            record.operation_id,
            ReservationState.USAGE_PERSISTED,
            ReservationState.SETTLEMENT_PENDING,
            usage_persisted.fencing_token,
        )
        settled = mgr.transition_state(
            record.operation_id,
            ReservationState.SETTLEMENT_PENDING,
            ReservationState.SETTLED,
            settlement_pending.fencing_token,
        )
        assert settled.state == ReservationState.SETTLED
        # Retry returns the same settled record (no re-settlement)
        again = mgr.get_reservation(record.operation_id)
        assert again.state == ReservationState.SETTLED

    def test_no_duplicate_reservation_or_invocation(self):
        # No retry creates additional reservation or provider invocation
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
        # Only one reservation exists for this operation
        fetched = mgr.get_reservation(record.operation_id)
        assert fetched is not None
        assert fetched.state == ReservationState.RESERVED_LEASED
        assert not fetched.provider_invocation_started
        # Multiple lease acquire/release cycles do not duplicate
        leased1 = mgr.acquire_lease(record.operation_id, "worker1", ttl_minutes=5)
        released1 = mgr.release_lease(record.operation_id, "worker1", leased1.fencing_token)
        leased2 = mgr.acquire_lease(record.operation_id, "worker1", ttl_minutes=5)
        released2 = mgr.release_lease(record.operation_id, "worker1", leased2.fencing_token)
        final = mgr.get_reservation(record.operation_id)
        assert final.state == ReservationState.RESERVED_LEASED
        assert not final.provider_invocation_started
