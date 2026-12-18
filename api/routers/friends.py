"""Friends, and what repayments were for (see models/friends.py). An encrypted household has none: main.py answers 409.
API keys can't reach any of it."""
import unicodedata
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import String, cast
from sqlmodel import Session, select, func, or_

from ..database import get_session
from ..models.accounts import Account, Transfer, TransferPublic
from ..models.friends import Friend, FriendCreate, FriendUpdate, FriendPublic, Settlement, SettlementsPut
from ..models.transactions import Transaction, TransactionPublic, TransactionRestore
from ..services import entries
from ..services import friends as service
from .auth import Actor, check_login
from .transactions import restore_rows

router = APIRouter(tags=["Friends"], dependencies=[Depends(check_login)])

def _get(db: Session, friend_id: str) -> Friend:
    friend = db.get(Friend, friend_id)
    if not friend:
        raise HTTPException(status_code=404, detail="This friend does not exist.")
    return friend

def _fold(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()

def _unique(db: Session, name: str, except_id: str | None = None):
    key = _fold(name)
    for other in db.exec(select(Friend)).all():
        if other.id != except_id and _fold(other.name) == key:
            raise HTTPException(status_code=400, detail="There is already a friend with this name.")

def _usage(db: Session, friend_id: str) -> dict:
    count = lambda stmt: db.exec(stmt).one()
    return {
        "transactions": count(select(func.count()).select_from(Transaction).where(or_(Transaction.paid_by_friend == friend_id, cast(Transaction.friend_shares, String).like(f'%"{friend_id}"%')))),
        "transfers": count(select(func.count()).select_from(Transfer).where(or_(Transfer.from_friend == friend_id, Transfer.to_friend == friend_id))),
        "links": count(select(func.count()).select_from(Settlement).where(Settlement.friend_id == friend_id)),
    }

# ---------- friends ----------
@router.get("/friends", response_model=list[FriendPublic])
def read_friends(db: Annotated[Session, Depends(get_session)]):
    """Archived ones included, oldest first"""
    return db.exec(select(Friend).order_by(Friend.created_date, Friend.id)).all()

@router.post("/friends", response_model=FriendPublic)
def create_friend(body: FriendCreate, db: Annotated[Session, Depends(get_session)]):
    _unique(db, body.name)
    friend = Friend(**body.model_dump())
    db.add(friend)
    db.commit()
    db.refresh(friend)
    return friend

@router.put("/friends/{friend_id}", response_model=FriendPublic)
def update_friend(friend_id: str, body: FriendUpdate, db: Annotated[Session, Depends(get_session)]):
    friend = _get(db, friend_id)
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes:
        _unique(db, changes["name"], friend.id)
    friend.sqlmodel_update(changes)
    db.add(friend)
    db.commit()
    db.refresh(friend)
    return friend

@router.delete("/friends/{friend_id}", dependencies=[Depends(service.friend_lock)])
def delete_friend(friend_id: str, db: Annotated[Session, Depends(get_session)]):
    """Only a friend nothing refers to. One in use is archived instead: nothing they owe or are owed is lost."""
    friend = _get(db, friend_id)
    use = _usage(db, friend_id)
    if any(use.values()) or friend.opening != 0:
        raise HTTPException(status_code=409, detail={"message": "This friend is in use: their costs and repayments would lose their friend. Archive them instead.", "usage": use})
    db.delete(friend)
    db.commit()
    return {"ok": True}

# ---------- what repayments were for ----------
def _public(s: Settlement) -> dict:
    return {"id": s.id, "transfer_id": s.transfer_id, "transaction_id": s.transaction_id, "friend_id": s.friend_id, "cents": s.cents}

@router.get("/settlements")
def read_settlements(db: Annotated[Session, Depends(get_session)]):
    """Every link in force: those whose repayment and expense both exist"""
    return [_public(s) for s, _, _ in service.in_force(db)]

@router.put("/transfers/{transfer_id}/settlements", dependencies=[Depends(service.friend_lock)])
def put_settlements(transfer_id: str, body: SettlementsPut, db: Annotated[Session, Depends(get_session)]):
    """Replace the links of one repayment, all or nothing. Money from a friend settles what they owe for an expense; money
    to a friend settles an expense they paid. The rest of the repayment stays unlinked and still changes the balance."""
    nid = entries.norm_id(transfer_id)
    m = db.get(Transfer, nid) if nid else None
    if not m:
        raise HTTPException(status_code=404, detail="This transfer does not exist.")
    friend = m.from_friend or m.to_friend
    if not friend:
        raise HTTPException(status_code=400, detail="Only a repayment or a loan, with a friend, can be linked to expenses.")
    seen = set()
    rows = []
    for link in body.links:
        tid = entries.norm_id(link.transaction_id)
        if not tid or not db.get(Transaction, UUID(tid)):
            raise HTTPException(status_code=404, detail="This expense does not exist.")
        if tid in seen:
            raise HTTPException(status_code=400, detail="An expense can be linked once to a repayment.")
        if not isinstance(link.cents, int) or link.cents <= 0:
            raise HTTPException(status_code=400, detail="A link is for more than zero.")
        seen.add(tid)
        rows.append(Settlement(transfer_id=m.id, transaction_id=tid, friend_id=friend, cents=link.cents))
    # Links to an expense that is deleted (and may come back with Undo) are not part of what is replaced
    olds = db.exec(select(Settlement).where(Settlement.transfer_id == m.id)).all()
    alive = set(service._txs(db, {o.transaction_id for o in olds})) if olds else set()
    for old in olds:
        if old.transaction_id in alive:
            db.delete(old)
    for row in rows:
        db.add(row)
    db.flush()
    service.refuse_if_broken(db, {m.id}, seen, status=400)
    db.commit()
    return [_public(s) for s, _, _ in service.in_force(db, service._links(db, {m.id}))]

# ---------- an income that was really a repayment ----------
class ToRepayment(BaseModel):
    friend_id: str
    # The account the money came into; the income's own when not given ("" for none)
    account_id: str | None = None

@router.post("/transactions/{transaction_id}/repayment", dependencies=[Depends(service.friend_lock)])
def income_to_repayment(transaction_id: UUID, body: ToRepayment, db: Annotated[Session, Depends(get_session)], actor: Actor = Depends(check_login)):
    """One commit: the income is deleted and a repayment from the friend is made in its place, with its date, amount, account and
    note, and its references, files and links move to it. The answer has what Undo needs (`/transfers/{id}/to-income`)."""
    tx = db.get(Transaction, transaction_id)
    if not tx:
        raise HTTPException(status_code=404, detail="This transaction does not exist")
    if tx.type != "income":
        raise HTTPException(status_code=400, detail="Only income can be a repayment.")
    _get(db, body.friend_id)
    account = tx.account_id if body.account_id is None else (body.account_id or None)
    if account and not db.get(Account, account):
        raise HTTPException(status_code=400, detail="This account does not exist.")
    note = " · ".join(x for x in ((tx.name or "").strip(), (tx.note or "").strip()) if x)[:5000]
    made = Transfer(date=tx.date, amount=tx.amount, from_friend=body.friend_id, to_account=account, note=note, created_by=actor.person_id or tx.created_by, created_date=tx.created_date)
    db.add(made)
    db.flush()
    moved = service.move_entry(db, ("transaction", tx.id.hex), ("transfer", made.id))
    gone = TransactionPublic.model_validate(tx).model_dump(mode="json")
    db.delete(tx)
    db.commit()
    db.refresh(made)
    return {"transfer": TransferPublic.model_validate(made).model_dump(mode="json"), "moved": moved, "transaction": gone}

class ToIncome(BaseModel):
    transaction: TransactionRestore
    moved: dict | None = None

@router.post("/transfers/{transfer_id}/to-income", response_model=list[TransactionPublic], dependencies=[Depends(service.friend_lock)])
def repayment_to_income(transfer_id: str, body: ToIncome, db: Annotated[Session, Depends(get_session)], actor: Actor = Depends(check_login)):
    """Undo of the above, in one commit: the income comes back with its own id, and the repayment and its links go."""
    nid = entries.norm_id(transfer_id)
    m = db.get(Transfer, nid) if nid else None
    if not m:
        raise HTTPException(status_code=404, detail="This transfer does not exist.")
    if db.get(Transaction, body.transaction.id):
        raise HTTPException(status_code=409, detail="This income already exists.")
    rows = restore_rows(db, [body.transaction], actor)
    for s in db.exec(select(Settlement).where(Settlement.transfer_id == m.id)).all():
        db.delete(s)
    service.move_entry(db, ("transfer", m.id), ("transaction", body.transaction.id.hex), body.moved)
    db.delete(m)
    db.commit()
    for row in rows:
        db.refresh(row)
    return rows
