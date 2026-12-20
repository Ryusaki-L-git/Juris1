"""Operation budget module for the JURIS billing system.

Tracks per-operation spend authorizations in INR paise (minor units).

Model
-----
    settled + reserved <= approved          (budget invariant)
    available   = approved - settled - reserved
    net_charges = settled - refunded        (gross settled history preserved)

All amounts are integers; no floating point is used for money.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_validator, model_validator


class BudgetOperation(str, Enum):
    """Budget lifecycle operations."""

    RESERVE = "RESERVE"
    SETTLE = "SETTLE"
    RELEASE = "RELEASE"
    REFUND = "REFUND"


class BudgetExceededError(Exception):
    """Raised when an operation would exceed the available budget."""


class BudgetInvariantError(Exception):
    """Raised when the budget invariant settled + reserved <= approved is violated."""


class OperationBudget(BaseModel):
    """Immutable-value record of an operation's budget state."""

    operation_id: str = Field(
        ...,
        description="Stable, deterministic identity derived from the quote",
    )
    user_id: str = Field(..., description="Owner of the budget")
    wallet_type: str = Field(..., description="'personal' or 'team'")
    team_id: Optional[str] = Field(
        default=None,
        description="Team owning the budget when wallet_type is 'team'",
    )
    approved_budget_minor_units: int = Field(
        ...,
        ge=0,
        description="B - maximum customer debit, INR paise",
    )
    settled_minor_units: int = Field(
        ...,
        ge=0,
        description="Cumulative gross settled charges (not reduced by refunds)",
    )
    reserved_minor_units: int = Field(
        ...,
        ge=0,
        description="Currently held reservations",
    )
    refunded_minor_units: int = Field(
        ...,
        ge=0,
        description="Cumulative refunds, tracked separately from settled",
    )
    currency: str = Field(default="INR", description="ISO 4217 currency code")
    created_at: datetime
    updated_at: datetime

    @field_validator("wallet_type")
    @classmethod
    def _validate_wallet_type(cls, value: str) -> str:
        if value not in ("personal", "team"):
            raise ValueError("wallet_type must be 'personal' or 'team'")
        return value

    @model_validator(mode="after")
    def _validate_invariant(self) -> "OperationBudget":
        if self.settled_minor_units + self.reserved_minor_units > self.approved_budget_minor_units:
            raise BudgetInvariantError(
                "budget invariant violated: settled({0}) + reserved({1}) > approved({2}) "
                "for operation {3}".format(
                    self.settled_minor_units,
                    self.reserved_minor_units,
                    self.approved_budget_minor_units,
                    self.operation_id,
                )
            )
        return self

    @property
    def available_minor_units(self) -> int:
        """Uncommitted headroom: approved - settled - reserved."""
        return (
            self.approved_budget_minor_units
            - self.settled_minor_units
            - self.reserved_minor_units
        )

    @property
    def net_charges_minor_units(self) -> int:
        """Net customer charges: settled - refunded (gross history preserved)."""
        return self.settled_minor_units - self.refunded_minor_units


class OperationBudgetManager:
    """Mutates an :class:`OperationBudget` atomically.

    Each method performs a single read-modify-validate-write on the budget and
    re-validates the invariant afterwards. When the budget is persisted (e.g.
    Firestore) these mutations should be wrapped in a single transaction
    (``@firestore.transactional``); the manager itself is store-agnostic.
    """

    def __init__(self, budget: OperationBudget) -> None:
        self.budget = budget

    @classmethod
    def create(
        cls,
        *,
        operation_id: str,
        user_id: str,
        wallet_type: str,
        team_id: Optional[str],
        approved_budget_minor_units: int,
        reserved_minor_units: int,
        currency: str = "INR",
    ) -> "OperationBudgetManager":
        """Create a budget with ``settled=0`` and ``reserved`` initialized to R (not zero)."""
        now = datetime.now(timezone.utc)
        budget = OperationBudget(
            operation_id=operation_id,
            user_id=user_id,
            wallet_type=wallet_type,
            team_id=team_id,
            approved_budget_minor_units=approved_budget_minor_units,
            settled_minor_units=0,
            reserved_minor_units=reserved_minor_units,
            refunded_minor_units=0,
            currency=currency,
            created_at=now,
            updated_at=now,
        )
        return cls(budget)

    @staticmethod
    def _require_int(amount: int, field: str) -> int:
        if isinstance(amount, bool) or not isinstance(amount, int):
            raise TypeError(
                "{0} must be an integer (no floating point for money)".format(field)
            )
        if amount < 0:
            raise ValueError("{0} must be non-negative".format(field))
        return amount

    def _validate(self) -> None:
        if self.budget.reserved_minor_units < 0:
            raise BudgetInvariantError(
                "reserved cannot be negative for operation {0}".format(
                    self.budget.operation_id
                )
            )
        if (
            self.budget.settled_minor_units + self.budget.reserved_minor_units
            > self.budget.approved_budget_minor_units
        ):
            raise BudgetInvariantError(
                "budget invariant violated: settled({0}) + reserved({1}) > approved({2}) "
                "for operation {3}".format(
                    self.budget.settled_minor_units,
                    self.budget.reserved_minor_units,
                    self.budget.approved_budget_minor_units,
                    self.budget.operation_id,
                )
            )

    def reserve(self, amount_minor_units: int) -> OperationBudget:
        """Atomically increase ``reserved_minor_units`` by R if available >= R."""
        amount = self._require_int(amount_minor_units, "amount_minor_units")
        if self.budget.available_minor_units < amount:
            raise BudgetExceededError(
                "reservation would exceed available budget: operation {0} requested "
                "{1} paise, available {2} paise".format(
                    self.budget.operation_id, amount, self.budget.available_minor_units
                )
            )
        self.budget.reserved_minor_units += amount
        self.budget.updated_at = datetime.now(timezone.utc)
        self._validate()
        return self.budget

    def settle(
        self, reserved_minor_units: int, settled_minor_units: int
    ) -> OperationBudget:
        """Atomically decrease reserved by R and increase settled by C (C <= R)."""
        reserved = self._require_int(reserved_minor_units, "reserved_minor_units")
        settled = self._require_int(settled_minor_units, "settled_minor_units")
        if settled > reserved:
            raise ValueError(
                "settled amount cannot exceed reserved amount: settled {0} > reserved {1}".format(
                    settled, reserved
                )
            )
        if self.budget.reserved_minor_units < reserved:
            raise BudgetExceededError(
                "settle would release more than reserved: operation {0} reserved "
                "{1}, releasing {2}".format(
                    self.budget.operation_id,
                    self.budget.reserved_minor_units,
                    reserved,
                )
            )
        self.budget.reserved_minor_units -= reserved
        self.budget.settled_minor_units += settled
        self.budget.updated_at = datetime.now(timezone.utc)
        self._validate()
        return self.budget

    def release(self, amount_minor_units: int) -> OperationBudget:
        """Atomically decrease ``reserved_minor_units`` (settled unchanged)."""
        amount = self._require_int(amount_minor_units, "amount_minor_units")
        if self.budget.reserved_minor_units < amount:
            raise BudgetExceededError(
                "release exceeds held reservations: operation {0} reserved {1}, "
                "releasing {2}".format(
                    self.budget.operation_id,
                    self.budget.reserved_minor_units,
                    amount,
                )
            )
        self.budget.reserved_minor_units -= amount
        self.budget.updated_at = datetime.now(timezone.utc)
        self._validate()
        return self.budget

    def refund(self, amount_minor_units: int) -> OperationBudget:
        """Atomically increase ``refunded_minor_units``; settled (gross history) unchanged."""
        amount = self._require_int(amount_minor_units, "amount_minor_units")
        self.budget.refunded_minor_units += amount
        self.budget.updated_at = datetime.now(timezone.utc)
        self._validate()
        return self.budget


__all__ = [
    "BudgetOperation",
    "BudgetExceededError",
    "BudgetInvariantError",
    "OperationBudget",
    "OperationBudgetManager",
]
