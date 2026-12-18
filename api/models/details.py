"""What can hang off a transaction or a transfer (an "entry"): references, attachments and related links.

Each row points to an entry with target_kind ("transaction" or "transfer") and target_id (the id as 32 hex
characters, see services/entries.py). Deleting an entry deletes none of them: they are ignored while the
entry is missing, work again when Undo brings it back, and a nightly job removes them 30 days after they
first lost it."""
from datetime import date as d, datetime as dt
from typing import Literal
from uuid import uuid4
from sqlmodel import SQLModel, Field, Index

from ..util import utcnow

Kind = Literal["transaction", "transfer"]

class Reference(SQLModel, table=True):
    __table_args__ = (Index("ix_reference_target", "target_kind", "target_id"),)
    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    target_kind: str
    target_id: str
    # As written, and the form searched: upper case, letters and digits only
    value: str
    norm: str = Field(index=True)
    # What kind of reference it is ("UPI", "Cheque"): free text, may be empty
    label: str = Field(default="")
    created_date: dt = Field(default_factory=utcnow)
    # When its entry was first found missing; None while the entry is there
    orphan_since: d | None = Field(default=None)

class Attachment(SQLModel, table=True):
    __table_args__ = (Index("ix_attachment_target", "target_kind", "target_id"),)
    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    target_kind: str
    target_id: str
    # Only shown as text: the file lives at attachments/<id[:2]>/<id>
    filename: str = Field(default="")
    mime: str
    size: int
    width: int | None = Field(default=None)
    height: int | None = Field(default=None)
    created_by: int | None = Field(default=None)
    created_date: dt = Field(default_factory=utcnow)
    # Deleted by hand (Undo can bring it back), or its entry went missing: the day the 30 days began
    orphan_since: d | None = Field(default=None)
    removed: bool = Field(default=False)

class EntryLink(SQLModel, table=True):
    __table_args__ = (Index("ix_entrylink_a", "a_kind", "a_id"), Index("ix_entrylink_b", "b_kind", "b_id"))
    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    a_kind: str
    a_id: str
    b_kind: str
    b_id: str
    note: str = Field(default="")
    created_date: dt = Field(default_factory=utcnow)
    orphan_since: d | None = Field(default=None)

class ReferenceCreate(SQLModel):
    target_kind: Kind
    target_id: str
    value: str
    label: str = ""

class LinkCreate(SQLModel):
    a_kind: Kind
    a_id: str
    b_kind: Kind
    b_id: str
    note: str = ""
