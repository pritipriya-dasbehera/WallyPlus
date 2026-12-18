"""Statement uploads: a file read into a scratch pad that is kept on the server, checked and corrected, and only then
added to the transactions and transfers. Nothing here changes a balance, budget or any other figure until the commit.

The original file lives at <data folder>/statements/<id> and is deleted when the statement is added or discarded.
A password is never stored here: only `SavedPassword.secret`, which is AES-GCM encrypted with a key from the environment."""
from datetime import date as d, datetime as dt
from decimal import Decimal
from uuid import uuid4
from sqlalchemy import Column, JSON, Numeric
from sqlmodel import SQLModel, Field, Index

from ..util import utcnow


class Statement(SQLModel, table=True):
    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    # Only shown as text: the file is stored under the id
    filename: str = Field(default="")
    sha256: str = Field(index=True)
    kind: str = Field(default="")                  # pdf, csv, xlsx, xls or html
    size: int = Field(default=0)
    account_id: str | None = Field(default=None, index=True)
    parser: str = Field(default="")
    parser_version: str = Field(default="")
    status: str = Field(default="review", index=True)   # mapping, review or done
    period_from: d | None = Field(default=None)
    period_to: d | None = Field(default=None)
    opening: Decimal | None = Field(default=None, sa_column=Column(Numeric(14, 2)))
    closing: Decimal | None = Field(default=None, sa_column=Column(Numeric(14, 2)))
    mapping: dict | None = Field(default=None, sa_column=Column(JSON))      # the layout of a file that needed one
    grid: list | None = Field(default=None, sa_column=Column(JSON))         # for mapping again without the file
    warnings: list = Field(default_factory=list, sa_column=Column(JSON))
    # Lines that look like transactions but could not be read: the user turns each into a row or dismisses it
    unread: list = Field(default_factory=list, sa_column=Column(JSON))
    # The reader's verdict on the balances, and what it asked: {balance, needs_direction, direction_question, date_order,
    # date_order_ambiguous, account_kind, protected, mapping_reason, header_row, signature}
    info: dict = Field(default_factory=dict, sa_column=Column(JSON))
    # The user's two answers about the whole file: {unmarked, date_order}
    answers: dict = Field(default_factory=dict, sa_column=Column(JSON))
    # What each account text in the file is in Wally: {"8901": "<account id>" or ""}
    account_map: dict = Field(default_factory=dict, sa_column=Column(JSON))
    created_by: int | None = Field(default=None)
    created_date: dt = Field(default_factory=utcnow, index=True)
    done_date: dt | None = Field(default=None)


class StatementRow(SQLModel, table=True):
    __table_args__ = (Index("ix_statementrow_statement", "statement_id", "position"),)
    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    statement_id: str
    position: int = Field(default=0)                # the order of the rows in the file; added rows come last
    # From the file, never edited
    raw: str = Field(default="")
    raw_name: str = Field(default="")
    direction: str = Field(default="")              # in, out, or empty when the file does not prove it
    direction_source: str = Field(default="")       # columns, mark, balance, user (the answer), conflict ...
    sign: str = Field(default="")
    balance: Decimal | None = Field(default=None, sa_column=Column(Numeric(14, 2)))
    refs: list = Field(default_factory=list, sa_column=Column(JSON))
    import_ref: str = Field(default="", index=True)
    account_hint: str = Field(default="")
    file_date: d | None = Field(default=None)
    file_amount: Decimal | None = Field(default=None, sa_column=Column(Numeric(14, 2)))
    from_file: bool = Field(default=True)           # False for a row the user added
    # Editable
    date: d = Field(default_factory=d.today)
    name: str = Field(default="")
    amount: Decimal = Field(default=Decimal("0"), sa_column=Column(Numeric(14, 2)))   # what the account paid or received
    type: str = Field(default="expense")            # expense, income or transfer
    account_id: str | None = Field(default=None)
    other_account: str | None = Field(default=None)
    other_friend: str | None = Field(default=None)
    category: str = Field(default="")
    tags: list = Field(default_factory=list, sa_column=Column(JSON))
    person_id: int | None = Field(default=None)
    shared: bool = Field(default=False)
    friend_shares: dict | None = Field(default=None, sa_column=Column(JSON))        # {friend id: cents}
    settles: list | None = Field(default=None, sa_column=Column(JSON))              # [{transaction_id, cents}]
    note: str = Field(default="")
    # Decision
    status: str = Field(default="new")              # new, matched, possible, skipped
    action: str = Field(default="")                 # add, match, skip, or empty while undecided
    match_kind: str = Field(default="")             # transaction or transfer
    match_id: str = Field(default="")
    # Where each value came from (field to file, rule, past, ai, user, suggest) and a short explanation
    filled: dict = Field(default_factory=dict, sa_column=Column(JSON))
    reason: str = Field(default="")
    # After adding
    result_kind: str = Field(default="")            # transaction, transfer or match
    result_id: str = Field(default="")
    result: dict | None = Field(default=None, sa_column=Column(JSON))               # what Undo needs to take it back


class StatementRef(SQLModel, table=True):
    """One bank row that is already in Wally. A payment can be in a bank statement and in a UPI app statement, and a
    transfer is in both accounts' statements, so `transaction.import_ref` alone is not enough."""
    __table_args__ = (Index("ix_statementref_target", "target_kind", "target_id"),)
    import_ref: str = Field(primary_key=True)
    target_kind: str
    target_id: str
    statement_id: str
    side: str = Field(default="")                   # for a transfer, from or to: the side this row covers


class StatementFormat(SQLModel, table=True):
    """A remembered column mapping (signature of the header), or which account a text in a file means
    (signature `account:<parser>:<text>`)."""
    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    signature: str = Field(index=True)
    label: str = Field(default="")
    mapping: dict | None = Field(default=None, sa_column=Column(JSON))
    account_id: str | None = Field(default=None)


class SavedPassword(SQLModel, table=True):
    """A statement password the user chose to save. `secret` is AES-GCM encrypted with WALLY_FILE_KEY."""
    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    parser: str
    account_id: str | None = Field(default=None, index=True)
    label: str = Field(default="")
    secret: str
    created_at: dt = Field(default_factory=utcnow)
    last_used_at: dt | None = Field(default=None)
