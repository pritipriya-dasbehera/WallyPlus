"""Accounts (a bank, cash, a card, a wallet) and transfers of money between them.

Money moved between the household's own accounts is a transfer: it lives in its own table, so it can
never count as income or spending (everything that adds up spending reads `transaction` only).
The browser works out each balance: the known balance, plus what came in and went out after its date."""
from datetime import date as d, datetime as dt
from decimal import Decimal
from typing import Literal
from uuid import uuid4
from pydantic import model_validator
from sqlalchemy import Column, Numeric
from sqlmodel import SQLModel, Field

from ..util import utcnow, to_cents, from_cents

Kind = Literal["bank", "cash", "card", "wallet"]
MAX_BALANCE_CENTS = 10 ** 12   # Numeric(12,2)

def _balance(value) -> Decimal:
    # Whole cents, and inside what the column holds. Checked before any arithmetic: 1e1000 or NaN would raise inside it.
    if not value.is_finite() or abs(value) >= Decimal(MAX_BALANCE_CENTS) / 100:
        raise ValueError("balance is too large")
    return from_cents(to_cents(value))

def _name(value: str) -> str:
    value = (value or "").strip()
    if not 1 <= len(value) <= 60:
        raise ValueError("name must be 1 to 60 characters")
    return value

def _last4(value: str) -> str:
    value = (value or "").strip()
    if value and not (len(value) == 4 and value.isdigit()):
        raise ValueError("last4 must be four digits, or empty")
    return value

class Account(SQLModel, table=True):
    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    name: str
    kind: str = Field(default="bank")
    # The card's or account's last four digits: how a statement is recognised later
    last4: str = Field(default="")
    # What the account held at the end of balance_date. May be negative (a card).
    balance: Decimal = Field(default=Decimal("0"), sa_column=Column(Numeric(12, 2)))
    balance_date: d = Field(default_factory=d.today)
    archived: bool = Field(default=False)
    position: int = Field(default=0)
    created_date: dt = Field(default_factory=utcnow)

class AccountCreate(SQLModel):
    name: str
    kind: Kind = "bank"
    last4: str = ""
    balance: Decimal = Decimal("0")
    balance_date: d | None = None

    @model_validator(mode="after")
    def check_model(self):
        self.name, self.last4, self.balance = _name(self.name), _last4(self.last4), _balance(self.balance)
        return self

class AccountUpdate(SQLModel):
    name: str | None = None
    kind: Kind | None = None
    last4: str | None = None
    balance: Decimal | None = None
    balance_date: d | None = None
    archived: bool | None = None

    @model_validator(mode="after")
    def check_model(self):
        # A field that is sent is a value: null would be stored and make the list unreadable
        for field in self.model_fields_set:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be empty")
        if self.name is not None:
            self.name = _name(self.name)
        if self.last4 is not None:
            self.last4 = _last4(self.last4)
        if self.balance is not None:
            self.balance = _balance(self.balance)
        return self

class AccountPublic(SQLModel):
    id: str
    name: str
    kind: str
    last4: str
    balance: Decimal
    balance_date: d
    archived: bool
    position: int
    created_date: dt

class Transfer(SQLModel, table=True):
    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    date: d = Field(default_factory=d.today, index=True)
    amount: Decimal = Field(sa_column=Column(Numeric(10, 2)))
    # Each side is one account or one friend. Nullable now: SQLite cannot drop NOT NULL later.
    from_account: str | None = Field(default=None, index=True)
    to_account: str | None = Field(default=None, index=True)
    # Unused until friends arrive (stage 3)
    from_friend: str | None = Field(default=None, index=True)
    to_friend: str | None = Field(default=None, index=True)
    note: str = Field(default="")
    created_by: int | None = Field(default=None)
    created_date: dt = Field(default_factory=utcnow)

def _amount(value) -> Decimal:
    if not value.is_finite() or value <= 0:
        raise ValueError("amount must be positive")
    if value >= Decimal("100000000"):
        raise ValueError("amount is too large")
    return from_cents(to_cents(value))

class TransferCreate(SQLModel):
    date: d
    amount: Decimal
    # This stage takes accounts only; the API will take friends once they exist
    from_account: str
    to_account: str
    note: str = ""

    @model_validator(mode="after")
    def check_model(self):
        self.amount = _amount(self.amount)
        self.note = self.note.strip()
        return self

class TransferUpdate(SQLModel):
    date: d | None = None
    amount: Decimal | None = None
    from_account: str | None = None
    to_account: str | None = None
    note: str | None = None

    @model_validator(mode="after")
    def check_model(self):
        if self.amount is not None:
            self.amount = _amount(self.amount)
        for field in ("date", "amount", "from_account", "to_account", "note"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be empty")
        return self

class TransferRestore(TransferCreate):
    """A deleted transfer put back by Undo, with its original id."""
    id: str
    created_by: int | None = None
    created_date: dt | None = None

class TransferPublic(SQLModel):
    id: str
    date: d
    amount: Decimal
    from_account: str | None
    to_account: str | None
    from_friend: str | None
    to_friend: str | None
    note: str
    created_by: int | None
    created_date: dt
