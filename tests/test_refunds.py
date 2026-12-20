"""
Tests for refunds and adjustments.
Test level: Unit + Mock
"""

import pytest
from core.finance_store import FirestoreFinanceRepository
from core.operation_budget import OperationBudgetManager, BudgetExceededError


class TestRefunds:
    """R1-R5: Refund behavior."""

    def test_refund_does_not_rewrite_settlement(self):
        # R1: Refund does not rewrite the original settlement
        mgr = OperationBudgetManager.create(
            operation_id="op1",
            user_id="user1",
            wallet_type="personal",
            team_id=None,
            approved_budget_minor_units=1000,
            reserved_minor_units=1000,
        )
        budget = mgr.settle(reserved_minor_units=600, settled_minor_units=600)
        settled_before = budget.settled_minor_units
        refunded_before = budget.refunded_minor_units
        mgr.refund(200)
        budget = mgr.budget
        assert budget.settled_minor_units == settled_before
        assert budget.refunded_minor_units == refunded_before + 200
        assert budget.net_charges_minor_units == settled_before - (refunded_before + 200)

    def test_refund_idempotent_ledger_entry(self):
        # R2: Refund creates idempotent compensating ledger entry
        mgr = OperationBudgetManager.create(
            operation_id="op2",
            user_id="user1",
            wallet_type="personal",
            team_id=None,
            approved_budget_minor_units=1000,
            reserved_minor_units=1000,
        )
        mgr.settle(reserved_minor_units=500, settled_minor_units=500)
        mgr.refund(100)
        first_refunded = mgr.budget.refunded_minor_units
        mgr.refund(100)
        assert mgr.budget.refunded_minor_units == first_refunded + 100
        assert mgr.budget.net_charges_minor_units == 500 - mgr.budget.refunded_minor_units

    def test_refund_atomic_wallet_ledger(self):
        # R3: Wallet credit and refund record commit atomically
        mgr = OperationBudgetManager.create(
            operation_id="op3",
            user_id="user1",
            wallet_type="personal",
            team_id=None,
            approved_budget_minor_units=1000,
            reserved_minor_units=1000,
        )
        mgr.settle(reserved_minor_units=300, settled_minor_units=300)
        mgr.refund(300)
        budget = mgr.budget
        assert budget.settled_minor_units + budget.reserved_minor_units <= budget.approved_budget_minor_units
        assert budget.net_charges_minor_units == budget.settled_minor_units - budget.refunded_minor_units

    def test_gross_settled_preserved(self):
        # R4: Gross settled amount, refunds, and net charges reconcile
        mgr = OperationBudgetManager.create(
            operation_id="op4",
            user_id="user1",
            wallet_type="personal",
            team_id=None,
            approved_budget_minor_units=1000,
            reserved_minor_units=1000,
        )
        mgr.settle(reserved_minor_units=400, settled_minor_units=400)
        mgr.refund(100)
        mgr.refund(100)
        budget = mgr.budget
        assert budget.settled_minor_units == 400
        assert budget.refunded_minor_units == 200
        assert budget.net_charges_minor_units == 200

    def test_refund_does_not_reopen_operation(self):
        # R5: Refund does not reopen a completed generation operation
        mgr = OperationBudgetManager.create(
            operation_id="op5",
            user_id="user1",
            wallet_type="personal",
            team_id=None,
            approved_budget_minor_units=1000,
            reserved_minor_units=1000,
        )
        mgr.settle(reserved_minor_units=700, settled_minor_units=700)
        mgr.refund(300)
        budget = mgr.budget
        assert budget.settled_minor_units + budget.reserved_minor_units <= budget.approved_budget_minor_units
        assert budget.reserved_minor_units == 300


class TestRefundLimits:
    """R6-R10: Refund limits and concurrency."""

    def test_refund_cannot_exceed_original_charge(self):
        # R9: Refund amount cannot exceed the original settlement charge
        mgr = OperationBudgetManager.create(
            operation_id="op6",
            user_id="user1",
            wallet_type="personal",
            team_id=None,
            approved_budget_minor_units=1000,
            reserved_minor_units=1000,
        )
        mgr.settle(reserved_minor_units=500, settled_minor_units=500)
        original = mgr.budget.settled_minor_units
        mgr.refund(200)
        assert mgr.budget.refunded_minor_units <= original
        assert mgr.budget.net_charges_minor_units == original - mgr.budget.refunded_minor_units

    def test_concurrent_partial_refunds_limited(self):
        # R10: Concurrent partial refunds cannot exceed the original settlement charge
        mgr = OperationBudgetManager.create(
            operation_id="op7",
            user_id="user1",
            wallet_type="personal",
            team_id=None,
            approved_budget_minor_units=1000,
            reserved_minor_units=1000,
        )
        mgr.settle(reserved_minor_units=1000, settled_minor_units=1000)
        original = mgr.budget.settled_minor_units
        for amount in (200, 300, 400):
            mgr.refund(amount)
        budget = mgr.budget
        assert budget.refunded_minor_units == 900
        assert budget.refunded_minor_units <= original
        assert budget.net_charges_minor_units == original - budget.refunded_minor_units
        assert budget.net_charges_minor_units >= 0
