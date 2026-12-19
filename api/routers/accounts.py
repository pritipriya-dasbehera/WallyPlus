"""Accounts and transfers (see models/accounts.py). An encrypted household has neither: main.py answers 409."""
import unicodedata
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import update
from sqlmodel import Session, select, func, or_, desc

from ..database import get_session
from ..models.accounts import (
    Account, AccountCreate, AccountUpdate, AccountPublic,
    Transfer, TransferCreate, TransferUpdate, TransferRestore, TransferPublic, sides_problem,
)
from ..models.friends import Friend
from ..models.recurring_transactions import RecurringTransaction
from ..models.transactions import Transaction
from ..services import entries
from ..services import friends as friend_service
from ..util import today as household_today
from .auth import Actor, check_login

router = APIRouter(tags=["Accounts"], dependencies=[Depends(check_login)])

def _get(db: Session, account_id: str) -> Account:
    account = db.get(Account, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="This account does not exist.")
    return account

def _fold(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()

def _unique(db: Session, name: str, last4: str, except_id: str | None = None):
    # Name and last 4 digits together, so two cards of one bank can share a name.
    # Compared here, not in SQL: SQLite folds the case of English letters only
    key = (_fold(name), last4)
    for other in db.exec(select(Account)).all():
        if other.id != except_id and (_fold(other.name), other.last4) == key:
            raise HTTPException(status_code=400, detail="You already have an account with this name and last 4 digits.")

def _usage(db: Session, account_id: str) -> dict:
    count = lambda stmt: db.exec(stmt).one()
    return {
        "transactions": count(select(func.count()).select_from(Transaction).where(Transaction.account_id == account_id)),
        "rules": count(select(func.count()).select_from(RecurringTransaction).where(RecurringTransaction.account_id == account_id)),
        "transfers": count(select(func.count()).select_from(Transfer).where(or_(Transfer.from_account == account_id, Transfer.to_account == account_id))),
    }

# ---------- accounts ----------
@router.get("/accounts", response_model=list[AccountPublic])
def read_accounts(db: Annotated[Session, Depends(get_session)]):
    """By position, archived ones included"""
    return db.exec(select(Account).order_by(Account.position, Account.created_date, Account.id)).all()

@router.post("/accounts", response_model=AccountPublic)
def create_account(body: AccountCreate, db: Annotated[Session, Depends(get_session)]):
    _unique(db, body.name, body.last4)
    position = (db.exec(select(func.max(Account.position))).first() or 0) + 1
    account = Account(**body.model_dump(exclude={"balance_date"}), balance_date=body.balance_date or household_today(db), position=position)
    db.add(account)
    db.commit()
    db.refresh(account)
    return account

# Before /accounts/{id}, or "order" would be taken for an id
@router.put("/accounts/order", response_model=list[AccountPublic])
def reorder_accounts(ids: list[str], db: Annotated[Session, Depends(get_session)]):
    for position, account_id in enumerate(ids):
        account = db.get(Account, account_id)
        if account:
            account.position = position
            db.add(account)
    db.commit()
    return read_accounts(db)

@router.put("/accounts/{account_id}", response_model=AccountPublic)
def update_account(account_id: str, body: AccountUpdate, db: Annotated[Session, Depends(get_session)]):
    account = _get(db, account_id)
    changes = body.model_dump(exclude_unset=True)
    account.sqlmodel_update(changes)
    if account.kind == "cash":
        account.last4 = ""  # cash has no digits, whether it just became cash or was already
    if {"name", "last4", "kind"} & changes.keys():
        _unique(db, account.name, account.last4, account.id)
    db.add(account)
    db.commit()
    db.refresh(account)
    return account

@router.get("/accounts/{account_id}/usage")
def account_usage(account_id: str, db: Annotated[Session, Depends(get_session)]):
    """What an account holds, to say what deleting it would touch"""
    _get(db, account_id)
    return _usage(db, account_id)

@router.delete("/accounts/{account_id}")
def delete_account(account_id: str, db: Annotated[Session, Depends(get_session)], move_to: str | None = None):
    """An unused account is deleted. One in use needs move_to=<account id> to take over its entries, or
    move_to=none to leave them without an account (not possible while it has transfers)."""
    account = _get(db, account_id)
    use = _usage(db, account_id)
    target = None
    if any(use.values()):
        if move_to is None:
            raise HTTPException(status_code=409, detail={"message": "This account is in use. Move its entries to another account first.", "usage": use})
        target = None
        if move_to == "none":
            if use["transfers"]:
                raise HTTPException(status_code=409, detail={"message": "Its transfers need an account to move to.", "usage": use})
        else:
            if move_to == account_id:
                raise HTTPException(status_code=400, detail="Pick another account to move to.")
            target = _get(db, move_to).id
            clash = db.exec(select(func.count()).select_from(Transfer).where(
                or_((Transfer.from_account == account_id) & (Transfer.to_account == target), (Transfer.to_account == account_id) & (Transfer.from_account == target)))).one()
            if clash:
                raise HTTPException(status_code=409, detail={"message": "A transfer between these two accounts would end up from one to itself.", "usage": use})
        db.exec(update(Transaction).where(Transaction.account_id == account_id).values(account_id=target))
        db.exec(update(RecurringTransaction).where(RecurringTransaction.account_id == account_id).values(account_id=target))
        db.exec(update(Transfer).where(Transfer.from_account == account_id).values(from_account=target))
        db.exec(update(Transfer).where(Transfer.to_account == account_id).values(to_account=target))
    # Statements: what was read for this account moves with it (or to none), and its saved passwords go
    from ..models.statements import SavedPassword, Statement, StatementFormat, StatementRow
    db.exec(update(Statement).where(Statement.account_id == account_id).values(account_id=target))
    db.exec(update(StatementRow).where(StatementRow.account_id == account_id).values(account_id=target))
    db.exec(update(StatementRow).where(StatementRow.other_account == account_id).values(other_account=None))
    db.exec(update(StatementFormat).where(StatementFormat.account_id == account_id).values(account_id=target))
    for saved in db.exec(select(SavedPassword).where(SavedPassword.account_id == account_id)).all():
        db.delete(saved)
    db.delete(account)
    db.commit()
    return {"ok": True}

# ---------- transfers ----------
def _sides(db: Session, data: dict):
    problem = sides_problem(data)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    for key in ("from_account", "to_account"):
        if data.get(key) and not db.get(Account, data[key]):
            raise HTTPException(status_code=400, detail="This account does not exist.")
    for key in ("from_friend", "to_friend"):
        if data.get(key) and not db.get(Friend, data[key]):
            raise HTTPException(status_code=400, detail="This friend does not exist.")
    if data.get("from_account") and data["from_account"] == data.get("to_account"):
        raise HTTPException(status_code=400, detail="A transfer goes from one account to another.")
    entries.check_note(data.get("note"))

@router.get("/transfers", response_model=list[TransferPublic])
def read_transfers(db: Annotated[Session, Depends(get_session)]):
    """Newest first"""
    return db.exec(select(Transfer).order_by(desc(Transfer.date), desc(Transfer.created_date), Transfer.id)).all()

@router.post("/transfers", response_model=TransferPublic, dependencies=[Depends(friend_service.friend_lock)])
def create_transfer(body: TransferCreate, db: Annotated[Session, Depends(get_session)], actor: Actor = Depends(check_login)):
    data = body.model_dump()
    _sides(db, data)
    transfer = Transfer(**data, created_by=actor.person_id)
    db.add(transfer)
    db.commit()
    db.refresh(transfer)
    return transfer

@router.post("/transfers/restore", response_model=list[TransferPublic], dependencies=[Depends(friend_service.friend_lock)])
def restore_transfers(transfers: list[TransferRestore], db: Annotated[Session, Depends(get_session)]):
    """Undo a delete: put transfers back exactly as they were, with their ids."""
    rows = []
    for item in transfers:
        nid = entries.norm_id(item.id)
        if not nid:
            raise HTTPException(status_code=422, detail="A transfer id has 32 letters and digits (0 to 9, a to f).")
        if db.get(Transfer, nid):
            continue
        data = item.model_dump()
        data["id"] = nid
        if data.get("created_date") is None:
            data.pop("created_date", None)
        _sides(db, data)
        row = Transfer(**data)
        db.add(row)
        rows.append(row)
    if rows:
        db.flush()
        friend_service.trim_after_restore(db, transfer_ids={r.id for r in rows})
    db.commit()
    for row in rows:
        db.refresh(row)
    return rows

@router.put("/transfers/{transfer_id}", response_model=TransferPublic, dependencies=[Depends(friend_service.friend_lock)])
def update_transfer(transfer_id: str, body: TransferUpdate, db: Annotated[Session, Depends(get_session)]):
    transfer = db.get(Transfer, transfer_id)
    if not transfer:
        raise HTTPException(status_code=404, detail="This transfer does not exist.")
    merged = {k: getattr(transfer, k) for k in ("date", "amount", "from_account", "to_account", "from_friend", "to_friend", "note")}
    merged.update(body.model_dump(exclude_unset=True))
    _sides(db, merged)
    transfer.sqlmodel_update(merged)
    db.add(transfer)
    # A new amount or friend may no longer fit what the repayment was linked to: refused, with the links to change
    db.flush()
    friend_service.refuse_if_broken(db, transfer_ids={transfer.id})
    db.commit()
    db.refresh(transfer)
    return transfer

@router.delete("/transfers/{transfer_id}")
def delete_transfer(transfer_id: str, db: Annotated[Session, Depends(get_session)]):
    transfer = db.get(Transfer, transfer_id)
    if not transfer:
        raise HTTPException(status_code=404, detail="This transfer does not exist.")
    db.delete(transfer)
    db.commit()
    return {"ok": True}
