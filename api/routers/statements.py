"""Statement uploads (see models/statements.py). A file is read into a scratch pad kept on the server; nothing reaches
the transactions until the commit. An encrypted household has none of this (main.py answers 409) and API keys can't reach it."""
import hashlib
import json
import logging
import re
import time
import datetime as dt
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, model_validator
from sqlmodel import Session, select, func

from .. import database
from ..database import get_session
from .accounts import _unique
from ..models.accounts import Account, Transfer, label as account_label, sides_problem
from ..models.details import Reference
from ..models.friends import Friend, Settlement
from ..models.statements import SavedPassword, Statement, StatementFormat, StatementRef, StatementRow
from ..models.transactions import Transaction
from ..services import entries
from ..services import friends as friend_service
from ..services.ledger import clean_tags, people_ids
from ..services.statements import matching, passwords, read_statement, reader, registry
from ..services.statements.contract import CODES, MAX_BYTES, MAX_ROWS, NeedsMapping, ParsedStatement, StatementError
from ..util import from_cents, to_cents, utcnow
from .auth import Actor, check_login, flag
from .transactions import learn_rule, prepare

log = logging.getLogger("wally.statements")
router = APIRouter(tags=["Statements"], dependencies=[Depends(check_login)])

MAX_SAVED_TRIES = 10
TYPES = ("expense", "income", "transfer")
_STATUS = {"password_needed": 422, "password_wrong": 422, "no_text": 422, "unsupported": 422, "too_large": 413, "too_complex": 422}


# ---------- files ----------
def _folder() -> Path:
    return database.DATA_DIR / "statements"


def _path(statement_id: str) -> Path:
    # Only ever built from an id that is 32 hex characters, never from an uploaded name
    if not re.fullmatch(r"[0-9a-f]{32}", statement_id or ""):
        raise HTTPException(status_code=404, detail="This statement does not exist.")
    return _folder() / statement_id


def _drop_file(statement_id: str) -> None:
    _path(statement_id).unlink(missing_ok=True)


def _fail(code: str, message: str, **extra):
    if code in ("password_needed", "password_wrong"):
        extra.setdefault("can_save", passwords.available())   # the "Remember for this source" box is shown only then
    raise HTTPException(status_code=_STATUS.get(code, 422), detail={"code": code if code in CODES else "unsupported", "message": message, **extra})


def _get(db: Session, statement_id: str) -> Statement:
    st = db.get(Statement, statement_id)
    if not st:
        raise HTTPException(status_code=404, detail="This statement does not exist.")
    return st


def _rows(db: Session, st: Statement) -> list[StatementRow]:
    return db.exec(select(StatementRow).where(StatementRow.statement_id == st.id).order_by(StatementRow.position, StatementRow.id)).all()


# ---------- reading the file ----------
def _saved_order(db: Session, account_id: str | None) -> list[SavedPassword]:
    items = db.exec(select(SavedPassword).order_by(SavedPassword.created_at)).all()
    mine = [s for s in items if account_id and s.account_id == account_id]
    return (mine + [s for s in items if s not in mine])[:MAX_SAVED_TRIES]


def _open(db: Session, data: bytes, password: str | None, parser: str | None, account: Account | None, mapping=None, unmarked=None, date_order=None):
    """(result, password that opened it or None, saved password used, protected). Tries the saved passwords for the chosen account
    first, then the others, at most 10 in all, before asking; the user never sees which one worked."""
    kind = account.kind if account else None
    run = lambda pw: read_statement(data, pw, parser, mapping, unmarked, date_order, kind)
    # Whether the file needs a password comes from the file, not from the user having typed one
    needed = reader.is_protected(data)
    if password and not needed:
        password = None
    if password:
        try:
            return run(password), password, None, True
        except StatementError as e:
            _fail(e.code, e.message)
    try:
        return run(None), None, None, False
    except StatementError as e:
        if e.code not in ("password_needed", "password_wrong"):
            _fail(e.code, e.message)
    tried = False
    for saved in _saved_order(db, account.id if account else None):
        pw = passwords.unseal(saved.secret) if passwords.available() else None
        if pw is None:
            continue
        tried = True
        try:
            result = run(pw)
        except StatementError as e:
            if e.code in ("password_needed", "password_wrong"):
                continue
            _fail(e.code, e.message)
        saved.last_used_at = utcnow()
        db.add(saved)
        return result, pw, saved, True
    _fail("password_needed", "This file needs a password.", saved_failed=tried)


def _remember(db: Session, st: Statement, parser_label: str, password: str) -> None:
    """Only after the password has opened the file. One per source (plugin) and account."""
    if not passwords.available():
        return
    account = db.get(Account, st.account_id) if st.account_id else None
    label = f"{parser_label} ••{account.last4}" if account and account.last4 else (f"{parser_label} · {account.name}" if account else parser_label)
    same = db.exec(select(SavedPassword).where(SavedPassword.parser == st.parser, SavedPassword.account_id == st.account_id)).all()
    for old in same:
        db.delete(old)
    db.add(SavedPassword(parser=st.parser, account_id=st.account_id, label=label[:80], secret=passwords.seal(password), last_used_at=utcnow()))


def _remembered_accounts(db: Session, parser: str) -> dict[str, str]:
    prefix = f"account:{parser}:"
    return {f.signature[len(prefix):]: f.account_id or "" for f in db.exec(select(StatementFormat).where(StatementFormat.signature.like(prefix + "%"))).all()}


def _load(db: Session, st: Statement, result: ParsedStatement, actor: Actor) -> list[StatementRow]:
    """Replace the statement's rows with what was read. The user's edits to rows are not kept: this is for a first read, or a
    read with another plugin."""
    for old in _rows(db, st):
        db.delete(old)
    accounts = db.exec(select(Account)).all()
    st.parser, st.parser_version = result.parser, result.parser_version
    st.period_from, st.period_to, st.opening, st.closing = result.period_from, result.period_to, result.opening, result.closing
    st.warnings = list(result.warnings)
    st.unread = [u.as_dict() for u in result.unread]
    st.status = "review"
    st.mapping = st.mapping if st.mapping else None
    st.info = {**st.info, "balance": result.balance.as_dict(), "needs_direction": result.needs_direction,
               "direction_question": result.direction_question, "account_kind": result.account_kind, "date_order": result.date_order,
               "date_order_ambiguous": result.date_order_ambiguous, "source": result.source, "account_hint": result.account_hint}
    if st.account_id is None and result.account_hint:
        st.account_id = matching.account_for_hint(accounts, result.account_hint)
    rows = []
    for i, p in enumerate(result.rows):
        rows.append(StatementRow(statement_id=st.id, position=i, raw=p.raw, raw_name=p.name, direction=p.direction, direction_source=p.direction_source,
                                 sign=p.sign, balance=p.balance, refs=list(p.refs), account_hint=p.account or "", file_date=p.date, file_amount=p.amount,
                                 date=p.date, name=p.name, amount=p.amount, type="income" if p.direction == "in" else "expense", filled={"name": "file"}))
    for r in rows:
        db.add(r)
    st.account_map = {}
    matching.resolve_accounts(st, rows, accounts, _remembered_accounts(db, st.parser))
    return rows


def _refresh(db: Session, st: Statement, rows: list[StatementRow], only: set[str] | None = None, new_refs: bool = False) -> None:
    """Fingerprints, matching and decisions again, after anything that can change them (the account, a direction, an answer).
    `only` limits the matching to the rows that were edited; `new_refs` works every fingerprint out again (a new account for the
    whole statement). Editing a row never changes its fingerprint."""
    accounts = db.exec(select(Account)).all()
    friends = db.exec(select(Friend)).all()
    matching.assign_refs(rows, force=new_refs)
    matching.rematch(db, st, rows, accounts, friends, only)
    matching.decide(rows, bool(accounts), {f.id for f in friends})
    for r in rows:
        db.add(r)
    db.add(st)


def _kind_of(db: Session, st: Statement, rows: list[StatementRow]) -> str | None:
    ids = {r.account_id for r in rows if r.from_file}
    if len(ids) == 1:
        account = db.get(Account, next(iter(ids))) if next(iter(ids)) else None
        return account.kind if account else None
    return None


# ---------- what the app sees ----------
def _row_out(r: StatementRow, accounts_exist: bool, friends: set[str]) -> dict:
    why = matching.attention(r, accounts_exist, friends)
    return {"id": r.id, "position": r.position, "raw": r.raw, "raw_name": r.raw_name, "direction": r.direction, "direction_source": r.direction_source,
            "answered": r.direction_source in ("user", "row"), "balance": None if r.balance is None else str(r.balance), "refs": r.refs, "account_hint": r.account_hint,
            "from_file": r.from_file, "date": r.date.isoformat() if r.date else None, "name": r.name, "amount": str(r.amount), "type": r.type,
            "account_id": r.account_id, "other_account": r.other_account, "other_friend": r.other_friend, "category": r.category, "tags": r.tags or [],
            "person_id": r.person_id, "shared": r.shared, "friend_shares": r.friend_shares, "settles": r.settles, "note": r.note, "status": r.status,
            "action": r.action, "match_kind": r.match_kind, "match_id": r.match_id, "filled": r.filled, "reason": r.reason, "attention": why,
            "result_kind": r.result_kind, "result_id": r.result_id}


def _counts(rows: list[StatementRow], accounts_exist: bool, friends: set[str]) -> dict:
    out = {"rows": len(rows), "attention": 0, "new": 0, "matched": 0, "possible": 0, "skipped": 0, "add": 0, "transfers": 0, "ai": 0}
    for r in rows:
        out[r.status] = out.get(r.status, 0) + 1
        if "ai" in (r.filled or {}).values():
            out["ai"] += 1      # rows AI filled in (stage 5)
        if matching.attention(r, accounts_exist, friends):
            out["attention"] += 1
        if r.action == "add":
            out["transfers" if r.type == "transfer" else "add"] += 1
    return out


def _info(st: Statement, rows: list[StatementRow]) -> dict:
    out = {"id": st.id, "filename": st.filename, "kind": st.kind, "size": st.size, "account_id": st.account_id, "parser": st.parser,
           "parser_version": st.parser_version, "status": st.status, "period_from": st.period_from, "period_to": st.period_to,
           "opening": None if st.opening is None else str(st.opening), "closing": None if st.closing is None else str(st.closing),
           "warnings": st.warnings or [], "unread": st.unread or [], "info": st.info or {}, "answers": st.answers or {}, "account_map": st.account_map or {},
           "created_by": st.created_by, "created_date": st.created_date, "done_date": st.done_date, "has_file": _path(st.id).exists()}
    accounts = {r.account_hint for r in rows if r.account_hint}
    out["accounts_in_file"] = sorted(accounts)
    return out


def _ctx(db: Session):
    return bool(db.exec(select(func.count()).select_from(Account)).one()), {f.id for f in db.exec(select(Friend)).all()}


def _full(db: Session, st: Statement) -> dict:
    rows = _rows(db, st)
    exist, friends = _ctx(db)
    out = {**_info(st, rows), "counts": _counts(rows, exist, friends), "rows_list": [_row_out(r, exist, friends) for r in rows]}
    if st.status == "mapping":
        out["mapping_info"] = {"grid": st.grid or [], "header_row": st.info.get("header_row"), "reason": st.info.get("mapping_reason", ""),
                               "protected": st.info.get("protected", False)}
    return out


# ---------- list, parsers, passwords ----------
@router.get("/statements")
def list_statements(db: Annotated[Session, Depends(get_session)]):
    exist, friends = _ctx(db)
    out = []
    for st in db.exec(select(Statement).order_by(Statement.created_date.desc())).all():
        rows = _rows(db, st)
        out.append({**_info(st, rows), "counts": _counts(rows, exist, friends)})
    return out


@router.get("/statements/parsers")
def list_parsers():
    return registry.list_parsers()


@router.get("/statements/passwords")
def list_passwords(db: Annotated[Session, Depends(get_session)]):
    """Never a password: the source, the account and the last use. `readable` is False when the key is missing or changed."""
    accounts = {a.id: account_label(a) for a in db.exec(select(Account)).all()}
    labels = {p["id"]: p["label"] for p in registry.list_parsers()}
    items = [{"id": s.id, "label": s.label, "parser": s.parser, "parser_label": labels.get(s.parser, s.parser), "account_id": s.account_id,
              "account": accounts.get(s.account_id, ""), "created_at": s.created_at, "last_used_at": s.last_used_at,
              "readable": passwords.available() and passwords.unseal(s.secret) is not None}
             for s in db.exec(select(SavedPassword).order_by(SavedPassword.created_at)).all()]
    return {"available": passwords.available(), "items": items}


@router.delete("/statements/passwords")
def delete_all_passwords(db: Annotated[Session, Depends(get_session)]):
    for s in db.exec(select(SavedPassword)).all():
        db.delete(s)
    db.commit()
    return {"ok": True}


@router.delete("/statements/passwords/{password_id}")
def delete_password(password_id: str, db: Annotated[Session, Depends(get_session)]):
    s = db.get(SavedPassword, password_id)
    if not s:
        raise HTTPException(status_code=404, detail="This saved password does not exist.")
    db.delete(s)
    db.commit()
    return {"ok": True}


# ---------- upload ----------
def _new_mapping(db: Session, st: Statement, result: NeedsMapping, protected: bool) -> None:
    st.status, st.grid = "mapping", result.grid
    st.info = {**st.info, "mapping_reason": result.reason, "header_row": result.header_row, "signature": result.signature, "protected": protected}


@router.post("/statements")
def upload(db: Annotated[Session, Depends(get_session)], file: UploadFile = File(...), password: str | None = Form(None), account_id: str | None = Form(None),
           parser: str | None = Form(None), remember: bool = Form(False), actor: Actor = Depends(check_login)):
    data = file.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        _fail("too_large", "The file is larger than 20 MB.")
    digest = hashlib.sha256(data).hexdigest()
    same = db.exec(select(Statement).where(Statement.sha256 == digest)).first()
    if same:
        raise HTTPException(status_code=409, detail={"message": "This file was uploaded before.", "id": same.id})
    account = db.get(Account, account_id) if account_id else None
    if account_id and not account:
        raise HTTPException(status_code=400, detail="This account does not exist.")
    result, used, _saved, protected = _open(db, data, password or None, parser or None, account)
    st = Statement(filename=entries.clean_filename(file.filename), sha256=digest, size=len(data), account_id=account.id if account else None,
                   created_by=actor.person_id)
    mapped_with = None
    if isinstance(result, NeedsMapping):
        fmt = db.exec(select(StatementFormat).where(StatementFormat.signature == result.signature)).first() if result.signature else None
        if fmt and fmt.mapping:  # the same layout was mapped before
            again, *_ = _open(db, data, used, None, account, mapping=fmt.mapping)
            if not isinstance(again, NeedsMapping):
                result, mapped_with = again, fmt.mapping
    try:
        st.kind = reader.sniff(data)
    except StatementError:
        st.kind = ""
    st.info = {"protected": protected}
    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / f"{st.id}.part"
    part.write_bytes(data)
    try:
        if isinstance(result, NeedsMapping):
            _new_mapping(db, st, result, protected)
            db.add(st)
        else:
            st.mapping = mapped_with
            db.add(st)
            rows = _load(db, st, result, actor)
            _refresh(db, st, rows)
        if used and remember and protected and st.parser:
            label = next((p["label"] for p in registry.list_parsers() if p["id"] == st.parser), st.parser)
            _remember(db, st, label, used)
        db.commit()
        part.replace(_path(st.id))
    except BaseException:
        db.rollback()
        part.unlink(missing_ok=True)
        raise
    db.refresh(st)
    return _full(db, st)


@router.get("/statements/{statement_id}")
def get_statement(statement_id: str, db: Annotated[Session, Depends(get_session)]):
    return _full(db, _get(db, statement_id))


@router.get("/statements/{statement_id}/file")
def get_file(statement_id: str, db: Annotated[Session, Depends(get_session)]):
    st = _get(db, statement_id)
    path = _path(st.id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="The file was deleted when the statement was added.")
    # Always a download, never shown in the page, whatever the file holds
    return FileResponse(path, media_type="application/octet-stream", filename=entries.clean_filename(st.filename), content_disposition_type="attachment")


# ---------- the statement ----------
class StatementEdit(BaseModel):
    account_id: str | None = None
    mapping: dict | None = None
    save_format: bool = False
    unmarked: Literal["in", "out"] | None = None
    date_order: Literal["dmy", "mdy", "ymd"] | None = None
    parser: str | None = None
    password: str | None = None
    remember: bool = False
    account_map: dict[str, str] | None = None
    create_accounts: dict[str, str] | None = None   # file text to a new account's name


def _reread(db: Session, st: Statement, body: StatementEdit, actor: Actor, mapping=None) -> None:
    path = _path(st.id)
    if not path.exists():
        raise HTTPException(status_code=409, detail="The original file is gone.")
    account = db.get(Account, st.account_id) if st.account_id else None
    result, used, _s, protected = _open(db, path.read_bytes(), body.password, body.parser or st.parser or None, account, mapping=mapping,
                                        unmarked=st.answers.get("unmarked"), date_order=st.answers.get("date_order"))
    if isinstance(result, NeedsMapping):
        if mapping is not None:
            raise HTTPException(status_code=422, detail={"code": "unsupported", "message": "These columns give no transactions. Choose them again."})
        _new_mapping(db, st, result, protected)
        for old in _rows(db, st):
            db.delete(old)
        db.add(st)
        return
    st.info = {**st.info, "protected": protected}
    st.mapping = mapping
    rows = _load(db, st, result, actor)
    _refresh(db, st, rows, new_refs=True)
    if used and body.remember and protected:
        label = next((p["label"] for p in registry.list_parsers() if p["id"] == st.parser), st.parser)
        _remember(db, st, label, used)


@router.put("/statements/{statement_id}")
def edit_statement(statement_id: str, body: StatementEdit, db: Annotated[Session, Depends(get_session)], actor: Actor = Depends(check_login)):
    st = _get(db, statement_id)
    if st.status == "done":
        raise HTTPException(status_code=409, detail="This statement was added. Undo it first to change it.")
    sent = body.model_fields_set
    if "parser" in sent and body.parser:
        body.parser = registry.ALIASES.get(body.parser, body.parser)
        if body.parser not in {p["id"] for p in registry.list_parsers()}:
            raise HTTPException(status_code=400, detail="This parser does not exist.")
        _reread(db, st, body, actor)
    if "mapping" in sent and body.mapping is not None:
        grid_kind = st.kind != "pdf" and st.grid
        if grid_kind:
            from ..services.statements.contract import Document
            try:
                result = registry.parse(Document(kind=st.kind if st.kind != "html" else "csv", grid=st.grid), None, body.mapping, st.answers.get("unmarked"),
                                        st.answers.get("date_order"), None)
            except StatementError as e:
                _fail(e.code, e.message)
            if isinstance(result, NeedsMapping):
                raise HTTPException(status_code=422, detail={"code": "unsupported", "message": "These columns give no transactions. Choose them again."})
            st.mapping = body.mapping
            rows = _load(db, st, result, actor)
            _refresh(db, st, rows, new_refs=True)
        else:
            _reread(db, st, body, actor, mapping=body.mapping)
        if body.save_format and st.info.get("signature"):
            sig = st.info["signature"]
            fmt = db.exec(select(StatementFormat).where(StatementFormat.signature == sig)).first() or StatementFormat(signature=sig)
            fmt.mapping, fmt.label, fmt.account_id = body.mapping, (st.filename or "")[:60], st.account_id
            db.add(fmt)
    rows = _rows(db, st)
    changed = False
    if "account_id" in sent:
        account = db.get(Account, body.account_id) if body.account_id else None
        if body.account_id and not account:
            raise HTTPException(status_code=400, detail="This account does not exist.")
        st.account_id = account.id if account else None
        for r in rows:
            if not r.account_hint and r.filled.get("account") != "user":
                r.account_id = st.account_id
        changed = True
    if body.create_accounts:
        for hint, name in body.create_accounts.items():
            kind = "card" if st.info.get("account_kind") == "card" else "bank"
            last4 = matching._last4(hint)
            # The digits are shown after the name, so they are not kept in it too
            clean = re.sub(r"[\s•·*xX#.\-]*" + re.escape(last4) + r"[\s•·*xX#.\-]*$", "", (name or hint).strip()) if last4 else (name or hint).strip()
            made = Account(name=clean[:60] or "Account", kind=kind, last4=last4, position=99)
            _unique(db, made.name, made.last4)
            db.add(made)
            db.flush()
            body.account_map = {**(body.account_map or {}), hint: made.id}
    if body.account_map is not None:
        valid = {a.id for a in db.exec(select(Account)).all()}
        for hint, acc in body.account_map.items():
            if acc and acc not in valid:
                raise HTTPException(status_code=400, detail="This account does not exist.")
            st.account_map = {**st.account_map, hint: acc}
            fmt = db.exec(select(StatementFormat).where(StatementFormat.signature == f"account:{st.parser}:{hint}")).first() or StatementFormat(signature=f"account:{st.parser}:{hint}")
            fmt.account_id, fmt.label = acc or None, hint[:60]
            db.add(fmt)
            for r in rows:
                if r.account_hint == hint and r.filled.get("account") != "user":
                    r.account_id = acc or None
        changed = True
    if "date_order" in sent and body.date_order:
        st.answers = {**st.answers, "date_order": body.date_order}
        if st.status != "review" or not st.info.get("date_order_ambiguous"):
            raise HTTPException(status_code=409, detail="The dates of this file are not in question.")
        if not matching.apply_date_order(st, rows, body.date_order):
            raise HTTPException(status_code=409, detail="These dates can’t be read that way. Nothing was changed.")
        changed = True
    if "unmarked" in sent and body.unmarked:
        st.answers = {**st.answers, "unmarked": body.unmarked}
        changed = True
    if changed and st.status == "review":
        matching.recompute(st, rows, _kind_of(db, st, rows))
        _refresh(db, st, rows, new_refs=True)
    db.add(st)
    db.commit()
    db.refresh(st)
    return _full(db, st)


@router.delete("/statements/{statement_id}")
def discard(statement_id: str, db: Annotated[Session, Depends(get_session)]):
    st = _get(db, statement_id)
    # An added statement can be removed from the list: its rows of record (StatementRef) stay, so the same bank rows are still
    # recognised in a later statement. Undo is not possible after that. An unfinished one has no such rows to keep.
    for r in _rows(db, st):
        db.delete(r)
    if st.status != "done":
        for ref in db.exec(select(StatementRef).where(StatementRef.statement_id == st.id)).all():
            db.delete(ref)
    db.delete(st)
    db.commit()
    _drop_file(statement_id)
    return {"ok": True}


# ---------- rows ----------
class RowEdit(BaseModel):
    date: dt.date | None = None
    name: str | None = None
    amount: Decimal | None = None
    type: Literal["expense", "income", "transfer"] | None = None
    account_id: str | None = None
    other_account: str | None = None
    other_friend: str | None = None
    category: str | None = None
    tags: list[str] | None = None
    person_id: int | None = None
    shared: bool | None = None
    friend_shares: dict[str, int] | None = None
    settles: list[dict] | None = None
    note: str | None = None
    action: Literal["add", "match", "skip", ""] | None = None
    direction: Literal["in", "out"] | None = None

    @model_validator(mode="after")
    def check(self):
        if self.amount is not None and (not self.amount.is_finite() or self.amount <= 0 or self.amount >= Decimal("100000000")):
            raise ValueError("amount must be positive and under 100,000,000")
        if self.name is not None:
            self.name = self.name.strip()[:200]
        if self.note is not None and len(self.note) > entries.MAX_NOTE:
            raise ValueError("note is too long")
        if self.category is not None:
            self.category = self.category.strip()
            if len(self.category) > 60:
                raise ValueError("category is too long")
        if self.tags is not None and (len(self.tags) > 20 or any(len(x) > 40 for x in self.tags)):
            raise ValueError("too many tags, or a tag is too long")
        return self


class BulkEdit(BaseModel):
    ids: list[str]
    changes: RowEdit


def _apply(db: Session, st: Statement, r: StatementRow, body: RowEdit, sent: set[str]) -> set[str]:
    """Set what the user changed, mark it `user`, and say which kinds of change were made."""
    kinds = set()
    f = dict(r.filled)
    for key in ("date", "name", "amount", "type", "category", "note"):
        if key in sent and getattr(body, key) is not None:
            setattr(r, key, getattr(body, key))
            f[key] = "user"
            kinds.add(key)
    if body.person_id is not None and "person_id" in sent and body.person_id not in people_ids(db):
        raise HTTPException(status_code=400, detail="This person does not exist.")
    if "tags" in sent and body.tags is not None:
        r.tags, f["tags"] = clean_tags(body.tags), "user"
    if "person_id" in sent or "shared" in sent:
        if "shared" in sent:
            r.shared = bool(body.shared)
        if "person_id" in sent:
            r.person_id = body.person_id
            r.shared = False if body.person_id is not None else r.shared
        f["person"] = "user"
    if "account_id" in sent:
        if body.account_id and not db.get(Account, body.account_id):
            raise HTTPException(status_code=400, detail="This account does not exist.")
        r.account_id, f["account"] = body.account_id or None, "user"
        kinds.add("account")
    if "other_account" in sent:
        if body.other_account and not db.get(Account, body.other_account):
            raise HTTPException(status_code=400, detail="This account does not exist.")
        r.other_account, f["other"], f["type"] = body.other_account or None, "user", "user"
        if r.other_account:
            r.other_friend = None
        kinds.add("other")
    if "other_friend" in sent:
        if body.other_friend and not db.get(Friend, body.other_friend):
            raise HTTPException(status_code=400, detail="This friend does not exist.")
        r.other_friend, f["other"], f["type"] = body.other_friend or None, "user", "user"
        if r.other_friend:
            r.other_account = None
        kinds.add("other")
    if "friend_shares" in sent:
        shares = {k: v for k, v in (body.friend_shares or {}).items()}
        for k, v in shares.items():
            if not isinstance(v, int) or isinstance(v, bool) or v <= 0:
                raise HTTPException(status_code=400, detail="Each friend’s part is whole cents, more than zero.")
            if not db.get(Friend, k):
                raise HTTPException(status_code=400, detail="This friend does not exist.")
        r.friend_shares, f["friend_shares"] = shares or None, "user"
    if "settles" in sent:
        r.settles, f["settles"] = body.settles or None, "user"
    if "direction" in sent and body.direction and (not r.from_file or r.direction not in ("in", "out")):
        # a row of the file the file did not settle is the person's own answer for that row ("row"), and recompute keeps it
        r.direction, r.direction_source = body.direction, "row" if r.from_file else "user"
        if "type" not in sent and r.type in ("expense", "income"):
            r.type = "income" if body.direction == "in" else "expense"
        kinds.add("direction")
    if "action" in sent and body.action is not None:
        r.action, f["action"] = body.action, "user"
        if body.action == "":
            f.pop("action", None)
    if body.action == "add" and "action" in sent and r.status == "possible" and r.match_kind == "transaction" and r.type != "transfer":
        # "Not the same": a new entry that starts from the one it was taken for, so the category need not be picked again
        cand = db.get(Transaction, UUID(r.match_id)) if matching._uuid(r.match_id) else None
        if cand:
            r.filled = f
            matching.copy_from_entry(r, cand)
            f = dict(r.filled)
    if r.type != "transfer":
        r.other_account = r.other_friend = None
        r.settles = None
    if r.type == "income" or r.type == "transfer":
        r.friend_shares = None
    r.filled = f
    # An expense is money out and income is money in: a type that contradicts what the file proves is refused
    if r.type in ("expense", "income") and r.direction in ("in", "out") and r.type != ("income" if r.direction == "in" else "expense"):
        raise HTTPException(status_code=400, detail="This row is money " + ("in, so it can’t be an expense." if r.direction == "in" else "out, so it can’t be income."))
    return kinds


@router.post("/statements/{statement_id}/rows")
def add_row(statement_id: str, body: RowEdit, db: Annotated[Session, Depends(get_session)], unread: int | None = None):
    """A row the user adds, or turns an unread line into (`?unread=<index>`, which removes that line from the list)."""
    st = _get(db, statement_id)
    if st.status != "review":
        raise HTTPException(status_code=409, detail="This statement can't be changed now.")
    if body.date is None or body.amount is None or body.direction is None:
        raise HTTPException(status_code=400, detail="A row needs a date, an amount and whether it is money in or out.")
    raw = ""
    lines = list(st.unread or [])
    if unread is not None:
        if not 0 <= unread < len(lines):
            raise HTTPException(status_code=404, detail="This line does not exist.")
        raw = lines.pop(unread)["text"]
        st.unread = lines
    position = max([r.position for r in _rows(db, st)] or [-1]) + 1
    r = StatementRow(statement_id=st.id, position=position, from_file=False, raw=raw, raw_name=body.name or "", direction=body.direction, direction_source="user",
                     account_id=st.account_id, type="income" if body.direction == "in" else "expense", date=body.date, amount=body.amount, name=body.name or "")
    db.add(r)
    rows = _rows(db, st) + [r]
    _apply(db, st, r, body, body.model_fields_set - {"direction"})
    r.date, r.amount = body.date, body.amount
    _refresh(db, st, rows, only={r.id})
    db.commit()
    return _full(db, st)


@router.put("/statements/{statement_id}/rows/{row_id}")
def edit_row(statement_id: str, row_id: str, body: RowEdit, db: Annotated[Session, Depends(get_session)]):
    st = _get(db, statement_id)
    r = db.get(StatementRow, row_id)
    if st.status != "review" or not r or r.statement_id != st.id:
        raise HTTPException(status_code=409 if r else 404, detail="This row can't be changed now.")
    kinds = _apply(db, st, r, body, body.model_fields_set)
    rows = _rows(db, st)
    if "direction" in kinds:
        matching.recompute(st, rows, _kind_of(db, st, rows))
    _refresh(db, st, rows, only={r.id})
    db.commit()
    db.refresh(r)
    exist, friends = _ctx(db)
    return {"row": _row_out(r, exist, friends), "counts": _counts(rows, exist, friends)}


@router.post("/statements/{statement_id}/rows/bulk")
def bulk_rows(statement_id: str, body: BulkEdit, db: Annotated[Session, Depends(get_session)]):
    st = _get(db, statement_id)
    if st.status != "review":
        raise HTTPException(status_code=409, detail="This statement can't be changed now.")
    rows = _rows(db, st)
    chosen = [r for r in rows if r.id in set(body.ids)]
    sent = body.changes.model_fields_set
    skipped = 0
    wanted = body.changes.type if "type" in sent else None
    for r in chosen:
        # A type that contradicts what the file proves is skipped for that row, and the rest are changed
        now = body.changes.direction if "direction" in sent and body.changes.direction and (not r.from_file or r.direction not in ("in", "out")) else r.direction
        if wanted in ("expense", "income") and now in ("in", "out") and wanted != ("income" if now == "in" else "expense"):
            skipped += 1
            continue
        _apply(db, st, r, body.changes, sent)
    _refresh(db, st, rows, only={r.id for r in chosen})
    db.commit()
    return {**_full(db, st), "skipped": skipped}


@router.delete("/statements/{statement_id}/rows/{row_id}")
def delete_row(statement_id: str, row_id: str, db: Annotated[Session, Depends(get_session)]):
    st = _get(db, statement_id)
    r = db.get(StatementRow, row_id)
    if st.status != "review" or not r or r.statement_id != st.id:
        raise HTTPException(status_code=409 if r else 404, detail="This row can't be removed now.")
    db.delete(r)
    db.flush()
    rows = [x for x in _rows(db, st) if x.id != r.id]
    _refresh(db, st, rows, only=set())
    db.commit()
    return _full(db, st)


@router.delete("/statements/{statement_id}/unread/{index}")
def dismiss_unread(statement_id: str, index: int, db: Annotated[Session, Depends(get_session)]):
    st = _get(db, statement_id)
    lines = list(st.unread or [])
    if st.status != "review" or not 0 <= index < len(lines):
        raise HTTPException(status_code=404, detail="This line does not exist.")
    lines.pop(index)
    st.unread = lines
    db.add(st)
    db.commit()
    return _full(db, st)


# ---------- commit ----------
def _fingerprint(entry) -> list:
    """What Undo compares to know an entry was changed since. Lists only, so it is the same after being saved as JSON."""
    return json.loads(json.dumps(_fields(entry)))


def _fields(entry) -> list:
    if isinstance(entry, Transaction):
        return [entry.name, entry.category, str(entry.amount), entry.type, entry.date.isoformat(), entry.person_id, sorted(entry.tags or []), entry.account_id,
                sorted((entry.friend_shares or {}).items()), entry.note or "", entry.paid_by_friend]
    return [str(entry.amount), entry.date.isoformat(), entry.from_account, entry.to_account, entry.from_friend, entry.to_friend, entry.note or ""]


def _own_cents(r: StatementRow) -> int:
    return to_cents(r.amount) - sum((r.friend_shares or {}).values())


def _transfer_data(r: StatementRow) -> dict:
    out = r.direction == "out"
    return {"date": r.date, "amount": r.amount, "note": r.note or "",
            "from_account": r.account_id if out else r.other_account, "to_account": r.other_account if out else r.account_id,
            "from_friend": None if out else r.other_friend, "to_friend": r.other_friend if out else None}


def _check(db: Session, st: Statement, rows: list[StatementRow]) -> dict[str, list[str]]:
    """Every row that cannot be added, with why. Empty when the statement can be added."""
    from .accounts import _sides
    exist, friends = _ctx(db)
    bad: dict[str, list[str]] = {}
    seen_target: set[tuple] = set()
    known = {x.import_ref: x for x in db.exec(select(StatementRef)).all()}
    for r in rows:
        why = list(matching.attention(r, exist, friends))
        if r.action == "" and not why:
            why.append("undecided")
        if r.action == "add":
            ref = known.get(r.import_ref)
            if ref and ref.statement_id != st.id:
                why.append("duplicate")
            if r.type == "transfer":
                try:
                    _sides(db, _transfer_data(r))
                except HTTPException:
                    why.append("sides")
                if r.settles:
                    if not r.other_friend or sum(int(s.get("cents", 0)) for s in r.settles) > to_cents(r.amount):
                        why.append("settles")
            else:
                shares = r.friend_shares or {}
                if shares and (r.type != "expense" or _own_cents(r) < 0):
                    why.append("shares")
                if shares and any(not db.get(Friend, k) for k in shares):
                    why.append("shares")
        elif r.action == "match":
            if r.match_kind == "transaction":
                ok = _uuid_exists(db, r.match_id)
            else:
                m = db.get(Transfer, r.match_id) if r.match_id else None
                ok = bool(m)
                side = "from" if r.direction == "out" else "to"
                key = (r.match_kind, r.match_id, side)
                if m and key in seen_target:
                    ok = False
                seen_target.add(key)
                if m:
                    taken = db.exec(select(StatementRef).where(StatementRef.target_kind == "transfer", StatementRef.target_id == m.id, StatementRef.side == side,
                                                               StatementRef.statement_id != st.id)).first()
                    # Another statement covers this side: only the same reference, or the person's own "Link", may join it
                    if taken and r.status != "possible" and not _same_reference(db, m.id, r.refs):
                        ok = False
            if r.match_kind == "transaction":
                key = (r.match_kind, r.match_id, "")
                if key in seen_target:
                    ok = False
                seen_target.add(key)
            if not ok:
                why.append("match_gone")
        if why:
            bad[r.id] = sorted(set(why))
    return bad


def _same_reference(db: Session, transfer_id: str, refs: list[str] | None) -> bool:
    norms = [entries.norm_ref(v) for v in refs or []]
    return db.exec(select(Reference.id).where(Reference.target_kind == "transfer", Reference.target_id == transfer_id,
                                              Reference.orphan_since.is_(None), Reference.norm.in_(norms))).first() is not None


def _uuid_exists(db: Session, value: str) -> bool:
    try:
        return bool(value) and db.get(Transaction, UUID(value)) is not None
    except ValueError:
        return False


def _add_refs(db: Session, kind: str, target: str, refs: list[str]) -> list[str]:
    have = {x.norm for x in db.exec(select(Reference).where(Reference.target_kind == kind, Reference.target_id == target)).all()}
    made = []
    for value in refs[:entries.MAX_REFS]:
        norm = entries.norm_ref(value)
        if not norm or norm in have:
            continue
        have.add(norm)
        ref = Reference(target_kind=kind, target_id=target, value=value[:60], norm=norm, label="UPI" if re.fullmatch(r"\d{12}", value) else "")
        db.add(ref)
        made.append(ref.id)
    return made


def _match_again(db: Session, st: Statement) -> list[str]:
    """Before adding: what arrived since the rows were matched (another statement added, an entry typed or deleted) is looked
    for again. The ids of the undecided rows that are now something else; they are saved as they are now, for the person to
    see. With none, nothing is written and the statement is added as it was shown. Rows the person decided are not touched."""
    state = lambda x: (x["status"], x["action"], x["match_kind"], x["match_id"])
    rows = _rows(db, st)
    before = {r.id: r.model_dump() for r in rows}
    _refresh(db, st, rows)
    changed = [r.id for r in rows if state(r.model_dump()) != state(before[r.id])]
    if not changed:
        db.rollback()
        return []
    for r in rows:
        if r.id not in changed:
            for key, value in before[r.id].items():
                setattr(r, key, value)
    db.commit()
    return changed


@router.post("/statements/{statement_id}/commit", dependencies=[Depends(friend_service.friend_lock)])
def commit(statement_id: str, db: Annotated[Session, Depends(get_session)], actor: Actor = Depends(check_login)):
    """All or nothing. Everything is checked first; one problem answers 409 with the row ids and adds nothing."""
    st = _get(db, statement_id)
    if st.status == "done":
        raise HTTPException(status_code=409, detail="This statement was already added.")
    if st.status != "review":
        raise HTTPException(status_code=409, detail="Choose the columns of this file first.")
    rows = _rows(db, st)
    if st.unread:
        raise HTTPException(status_code=409, detail={"message": "Some lines could not be read. Turn each into a row or dismiss it first.", "unread": len(st.unread), "rows": []})
    changed = _match_again(db, st)
    if changed:
        raise HTTPException(status_code=409, detail={"message": "Wally has changed since these rows were checked. Look at them again, then add.", "rows": changed})
    rows = _rows(db, st)
    bad = _check(db, st, rows)
    if bad:
        raise HTTPException(status_code=409, detail={"message": "Some rows can't be added yet.", "rows": list(bad), "problems": bad})
    ids = people_ids(db)
    learned = flag(db, "LEARN_RULES")
    made_tx, made_tf = set(), set()
    created = 0
    for r in rows:
        if r.action == "skip":
            continue
        if r.action == "add" and r.type != "transfer":
            data = {"name": r.name or r.raw_name, "category": (r.category or "").strip() or matching.UNCATEGORISED, "tags": clean_tags(r.tags), "amount": from_cents(_own_cents(r)), "type": r.type,
                    "date": r.date, "note": r.note or "", "person_id": None if r.shared else r.person_id, "shares": None, "paid_by": None,
                    "account_id": r.account_id, "friend_shares": r.friend_shares or None, "paid_by_friend": None}
            if data["person_id"] is None and not r.shared and len(ids) >= 2 and actor.person_id in ids:
                data["person_id"] = actor.person_id
            data = prepare(db, data, actor, ids)
            tx = Transaction(**data, import_ref=r.import_ref, source={"name": r.raw_name or r.name, "date": (r.file_date or r.date).isoformat(), "statement": st.id}, created_by=actor.person_id)
            db.add(tx)
            db.flush()
            refs = _add_refs(db, "transaction", tx.id.hex, r.refs or [])
            db.add(StatementRef(import_ref=r.import_ref, target_kind="transaction", target_id=tx.id.hex, statement_id=st.id))
            r.result_kind, r.result_id, r.result = "transaction", tx.id.hex, {"fp": _fingerprint(tx), "refs": refs}
            made_tx.add(tx.id.hex)
            created += 1
            if learned and r.filled.get("category") in ("user", "ai") and tx.category != matching.UNCATEGORISED:   # AI's category counts too, so the same payee needs no AI next time
                learn_rule(db, tx)
        elif r.action == "add":
            data = _transfer_data(r)
            from .accounts import _sides
            _sides(db, data)
            tf = Transfer(**data, created_by=actor.person_id)
            db.add(tf)
            db.flush()
            refs = _add_refs(db, "transfer", tf.id, r.refs or [])
            side = "from" if r.direction == "out" else "to"
            db.add(StatementRef(import_ref=r.import_ref, target_kind="transfer", target_id=tf.id, statement_id=st.id, side=side))
            for link in r.settles or []:
                tid = entries.norm_id(link.get("transaction_id"))
                if not tid or not r.other_friend or int(link.get("cents", 0)) <= 0:
                    raise HTTPException(status_code=409, detail={"message": "A repayment link is not valid.", "rows": [r.id]})
                db.add(Settlement(transfer_id=tf.id, transaction_id=tid, friend_id=r.other_friend, cents=int(link["cents"])))
                made_tx.add(tid)
            r.result_kind, r.result_id, r.result = "transfer", tf.id, {"fp": _fingerprint(tf), "refs": refs}
            made_tf.add(tf.id)
            created += 1
        elif r.action == "match":
            kind, target = r.match_kind, r.match_id
            side = "from" if r.direction == "out" else "to"
            db.add(StatementRef(import_ref=r.import_ref, target_kind=kind, target_id=target, statement_id=st.id, side=side if kind == "transfer" else ""))
            refs = _add_refs(db, kind, target, r.refs or [])
            filled = False
            if kind == "transaction":
                tx = db.get(Transaction, UUID(target))
                if tx and not tx.account_id and r.account_id:
                    tx.account_id, filled = r.account_id, True
                    db.add(tx)
            r.result_kind, r.result_id, r.result = "match", target, {"refs": refs, "filled_account": filled, "kind": kind}
        db.add(r)
    db.flush()
    if made_tf:
        friend_service.refuse_if_broken(db, transfer_ids=made_tf, tx_ids=made_tx)
    st.status, st.done_date, st.grid = "done", utcnow(), None
    db.add(st)
    db.commit()
    _drop_file(st.id)
    return {"ok": True, "created": created, "statement": _full(db, st)}


@router.post("/statements/{statement_id}/undo", dependencies=[Depends(friend_service.friend_lock)])
def undo(statement_id: str, db: Annotated[Session, Depends(get_session)]):
    """Delete what the commit created and unlink what it matched, and return the statement to review. An entry that was
    edited since is not deleted: the answer is 409 and names it."""
    st = _get(db, statement_id)
    if st.status != "done":
        raise HTTPException(status_code=409, detail="This statement has not been added.")
    rows = _rows(db, st)
    edited = []
    for r in rows:
        if r.result_kind in ("transaction", "transfer") and r.result:
            entry = db.get(Transaction, UUID(r.result_id)) if r.result_kind == "transaction" else db.get(Transfer, r.result_id)
            if entry and _fingerprint(entry) != r.result.get("fp"):
                edited.append({"row": r.id, "name": getattr(entry, "name", "") or r.name or r.raw_name, "date": entry.date.isoformat()})
    if edited:
        raise HTTPException(status_code=409, detail={"message": "Some of what was added has been changed since, so it was left as it is.", "edited": edited, "rows": [e["row"] for e in edited]})
    for r in rows:
        res = r.result or {}
        for ref_id in res.get("refs", []):
            ref = db.get(Reference, ref_id)
            if ref:
                db.delete(ref)
        if r.result_kind == "transaction":
            tx = db.get(Transaction, UUID(r.result_id))
            if tx:
                db.delete(tx)
        elif r.result_kind == "transfer":
            for s in db.exec(select(Settlement).where(Settlement.transfer_id == r.result_id)).all():
                db.delete(s)
            tf = db.get(Transfer, r.result_id)
            if tf:
                db.delete(tf)
        elif r.result_kind == "match" and res.get("filled_account") and res.get("kind") == "transaction":
            tx = db.get(Transaction, UUID(r.result_id))
            if tx and tx.account_id == r.account_id:
                tx.account_id = None
                db.add(tx)
        r.result_kind, r.result_id, r.result = "", "", None
        db.add(r)
    for ref in db.exec(select(StatementRef).where(StatementRef.statement_id == st.id)).all():
        db.delete(ref)
    st.status, st.done_date = "review", None
    db.add(st)
    db.flush()
    _refresh(db, st, _rows(db, st))
    db.commit()
    return _full(db, st)
