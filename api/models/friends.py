"""Friends: people outside the household that costs are shared with, and what repayments were for.

A friend is not a household member and cannot sign in. Each friend has one running balance, worked out by the
browser from the ledger and the transfers (js/friends.js): positive when they owe the user.
    opening + their friend_shares - expenses they paid for the user + transfers to them - transfers from them
A settlement says what a repayment was for (an expense, in full or in part). It never changes a balance."""
from datetime import date as d, datetime as dt
from decimal import Decimal
from uuid import uuid4
from pydantic import model_validator
from sqlalchemy import Column, Numeric
from sqlmodel import SQLModel, Field, Index

from ..util import utcnow, to_cents, from_cents

MAX_OPENING = Decimal("100000000")

def _name(value: str) -> str:
    value = " ".join((value or "").split())
    if not 1 <= len(value) <= 60:
        raise ValueError("name must be 1 to 60 characters")
    return value

def _opening(value) -> Decimal:
    if not value.is_finite() or abs(value) >= MAX_OPENING:
        raise ValueError("opening balance is too large")
    return from_cents(to_cents(value))

def _color(value: int) -> int:
    if not 0 <= value <= 12:
        raise ValueError("color is 0 to 12")
    return value

class Friend(SQLModel, table=True):
    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    name: str
    # The avatar color, 1 to 12 (0: from their place in the list)
    color: int = Field(default=0)
    # Text that identifies them in a statement, such as a UPI ID (used when statements are matched)
    match: str = Field(default="")
    # What they owed the user before Wally started counting: positive when they owe the user
    opening: Decimal = Field(default=Decimal("0"), sa_column=Column(Numeric(12, 2)))
    archived: bool = Field(default=False)
    created_date: dt = Field(default_factory=utcnow)

class FriendCreate(SQLModel):
    name: str
    color: int = 0
    match: str = ""
    opening: Decimal = Decimal("0")

    @model_validator(mode="after")
    def check_model(self):
        self.name, self.color, self.opening = _name(self.name), _color(self.color), _opening(self.opening)
        self.match = self.match.strip()[:120]
        return self

class FriendUpdate(SQLModel):
    name: str | None = None
    color: int | None = None
    match: str | None = None
    opening: Decimal | None = None
    archived: bool | None = None

    @model_validator(mode="after")
    def check_model(self):
        for field in self.model_fields_set:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be empty")
        if self.name is not None:
            self.name = _name(self.name)
        if self.color is not None:
            self.color = _color(self.color)
        if self.match is not None:
            self.match = self.match.strip()[:120]
        if self.opening is not None:
            self.opening = _opening(self.opening)
        return self

class FriendPublic(SQLModel):
    id: str
    name: str
    color: int
    match: str
    opening: Decimal
    archived: bool
    created_date: dt

class Settlement(SQLModel, table=True):
    """A repayment (a transfer) that covers, in full or in part, an expense. Rows whose transfer or expense is
    missing are ignored, work again after Undo, and are removed 30 days after they first lost one."""
    __table_args__ = (Index("ix_settlement_transfer", "transfer_id"), Index("ix_settlement_transaction", "transaction_id"))
    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    transfer_id: str
    transaction_id: str
    friend_id: str
    cents: int
    created_date: dt = Field(default_factory=utcnow)
    orphan_since: d | None = Field(default=None)

class SettlementIn(SQLModel):
    transaction_id: str
    cents: int

class SettlementsPut(SQLModel):
    links: list[SettlementIn]
