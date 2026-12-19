"""AI suggestions for entries that already exist (stage 5). Nothing here changes an entry: a person accepts a suggestion in the
app, which then uses the normal endpoints (with Undo). A suggestion whose entry changed since is shown as out of date.
Rows of a missing entry are ignored, so Undo of a delete brings its suggestions back; old ones are removed after 30 days."""
from datetime import datetime as dt
from uuid import uuid4
from sqlalchemy import Column, JSON
from sqlmodel import SQLModel, Field, Index

from ..util import utcnow


class Suggestion(SQLModel, table=True):
    __table_args__ = (Index("ix_suggestion_target", "target_kind", "target_id"),)
    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    target_kind: str                                # transaction or transfer
    target_id: str                                  # 32 hex characters (a transaction) or a transfer id
    # {"fields": {name, category, note}, "base": what those were when it was made, "links": [{"kind", "id"}]}
    changes: dict = Field(default_factory=dict, sa_column=Column(JSON))
    reason: str = Field(default="")
    status: str = Field(default="open")             # open, accepted, dismissed (out of date is worked out when it is read)
    created_date: dt = Field(default_factory=utcnow, index=True)
