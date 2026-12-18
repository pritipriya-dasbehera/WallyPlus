"""Friends and repayments: what a transaction's friend fields must look like, the limits of settlements, and moving an
entry's details when an income becomes a repayment.

The rule everything rests on: `transaction.amount` is the household's own share. What was paid is
amount + the sum of friend_shares (`paid`). Every total, budget and report reads `amount`; only what an account
holds, and what is said to have been paid, read `paid`."""
import asyncio
import weakref
from uuid import UUID

from fastapi import HTTPException
from sqlmodel import Session, select

from ..models.accounts import Transfer
from ..models.details import Attachment, EntryLink, Reference
from ..models.friends import Friend, Settlement
from ..models.transactions import Transaction
from ..util import to_cents
from . import entries

# Every write that names a friend, and the delete of a friend, run one at a time: a delete can't slip in between a write's
# check that the friend exists and its commit, which would leave a debt to a friend who is gone.
# One server process is assumed (start.sh runs a single uvicorn): the lock lives in that process. It is an asyncio lock taken in
# an async dependency, so a request that waits holds no worker thread: the one holding it can always get a thread to finish.
_locks = weakref.WeakKeyDictionary()   # one per event loop (the server has one; each test client brings its own)

def friend_lock_obj() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    if loop not in _locks:
        _locks[loop] = asyncio.Lock()
    return _locks[loop]

async def friend_lock():
    """A route dependency: held from before the route reads anything until its commit is done"""
    async with friend_lock_obj():
        yield

MAX_PAID_CENTS = 10 ** 10   # amount < 100,000,000, with room for the friends' parts: the column holds 10 digits of money

def paid_cents(tx) -> int:
    """What was paid, in cents: the user's own share plus what friends owe. Works on a row or a dict."""
    get = tx.get if isinstance(tx, dict) else lambda k: getattr(tx, k, None)
    return to_cents(get("amount") or 0) + sum((get("friend_shares") or {}).values())

def clean_fields(db: Session, data: dict) -> dict:
    """The friend fields of a transaction or restore: ids must be known friends, parts whole cents above zero, expenses only.
    amount is the user's share; zero only when friends carry the whole cost."""
    shares, by = data.get("friend_shares") or None, data.get("paid_by_friend") or None
    cents = to_cents(data["amount"])
    if shares:
        if data.get("type", "expense") != "expense":
            raise HTTPException(status_code=400, detail="Only an expense can be shared with friends.")
        if not isinstance(shares, dict):
            raise HTTPException(status_code=400, detail="Friends’ parts are a list of friend and amount.")
        clean = {}
        for key, value in shares.items():
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise HTTPException(status_code=400, detail="Each friend’s part is whole cents, more than zero.")
            if not db.get(Friend, str(key)):
                raise HTTPException(status_code=400, detail="This friend does not exist.")
            clean[str(key)] = value
        shares = clean
        if cents + sum(shares.values()) >= MAX_PAID_CENTS:
            raise HTTPException(status_code=400, detail="That is more than Wally can keep. Use less than 100,000,000.")
    if by:
        if data.get("type", "expense") != "expense":
            raise HTTPException(status_code=400, detail="Only an expense can be paid by a friend.")
        if shares:
            raise HTTPException(status_code=400, detail="A cost a friend paid can’t also be shared with friends.")
        if data.get("account_id"):
            raise HTTPException(status_code=400, detail="A cost a friend paid has no account of yours.")
        if not db.get(Friend, by):
            raise HTTPException(status_code=400, detail="This friend does not exist.")
        if cents <= 0:
            raise HTTPException(status_code=400, detail="Enter your share of the cost.")
    if cents <= 0 and not shares:
        raise HTTPException(status_code=400, detail="Enter an amount.")
    if data.get("group_id") and (shares or by):
        raise HTTPException(status_code=400, detail="A split receipt can’t be shared with friends.")
    data["friend_shares"], data["paid_by_friend"] = shares, by
    return data

# ---------- settlements ----------
CHUNK = 500   # ids per query: stays far below SQLite's variable limit

def _chunks(items):
    items = list(items)
    for i in range(0, len(items), CHUNK):
        yield items[i:i + CHUNK]

def _transfers(db: Session, ids) -> dict[str, Transfer]:
    out = {}
    for part in _chunks(ids):
        out.update({m.id: m for m in db.exec(select(Transfer).where(Transfer.id.in_(part))).all()})
    return out

def _txs(db: Session, ids) -> dict[str, Transaction]:
    out = {}
    for part in _chunks(ids):
        try:
            keys = [UUID(i) for i in part]
        except ValueError:
            keys = [UUID(i) for i in part if len(i) == 32 and all(c in "0123456789abcdef" for c in i)]
        out.update({t.id.hex: t for t in db.exec(select(Transaction).where(Transaction.id.in_(keys))).all()})
    return out

def _links(db: Session, transfer_ids=(), tx_ids=()) -> list[Settlement]:
    """The links of these repayments and expenses, and nothing else: the rows of the whole ledger are never read"""
    found = {}
    for part in _chunks(transfer_ids):
        for row in db.exec(select(Settlement).where(Settlement.transfer_id.in_(part))).all():
            found[row.id] = row
    for part in _chunks(tx_ids):
        for row in db.exec(select(Settlement).where(Settlement.transaction_id.in_(part))).all():
            found[row.id] = row
    return sorted(found.values(), key=lambda r: (r.created_date, r.id))

def in_force(db: Session, rows: list[Settlement] | None = None) -> list[tuple[Settlement, Transfer, Transaction]]:
    """Settlements whose repayment and expense both exist now. Only the repayments and expenses they name are read."""
    if rows is None:
        rows = db.exec(select(Settlement).order_by(Settlement.created_date, Settlement.id)).all()
    if not rows:
        return []
    transfers = _transfers(db, {s.transfer_id for s in rows})
    txs = _txs(db, {s.transaction_id for s in rows})
    return [(s, transfers[s.transfer_id], txs[s.transaction_id]) for s in rows if s.transfer_id in transfers and s.transaction_id in txs]

def _name(tx) -> str:
    return tx.name or tx.category

def _scope(db: Session, transfer_ids=(), tx_ids=()):
    """The links that touch these ids, widened to everything that shares a repayment or an expense with them: the limits are
    sums over those. Empty when nothing is linked, which is the case for nearly every edit."""
    first = _links(db, transfer_ids, tx_ids)
    if not first:
        return []
    return in_force(db, _links(db, {s.transfer_id for s in first}, {s.transaction_id for s in first}))

def _kind_problem(s, m, x):
    friend = m.from_friend or m.to_friend
    if friend != s.friend_id:
        return "the repayment is not with the same friend"
    if m.from_friend and (x.type != "expense" or s.friend_id not in (x.friend_shares or {})):
        return "money from a friend can only settle what they owe for an expense"
    if m.to_friend and x.paid_by_friend != s.friend_id:
        return "money to a friend can only settle an expense they paid"
    return None

def _limit(m, x, s) -> int:
    return (x.friend_shares or {}).get(s.friend_id, 0) if m.from_friend else to_cents(x.amount)

def problems(db: Session, transfer_ids=(), tx_ids=()) -> list[str]:
    """What is wrong with the settlements in force that touch these repayments or expenses: too much for a repayment or for a
    friend's part, the wrong friend, the wrong direction."""
    live = _scope(db, set(transfer_ids), set(tx_ids))
    out = []
    spent_by_transfer: dict[str, int] = {}
    spent_by_tx: dict[tuple[str, str], int] = {}
    for s, m, x in live:
        spent_by_transfer[m.id] = spent_by_transfer.get(m.id, 0) + s.cents
        spent_by_tx[(x.id.hex, s.friend_id)] = spent_by_tx.get((x.id.hex, s.friend_id), 0) + s.cents
    for s, m, x in live:
        if m.id not in transfer_ids and x.id.hex not in tx_ids:
            continue
        who = f"the repayment of {m.amount} on {m.date} and {_name(x)} on {x.date}"
        wrong = _kind_problem(s, m, x)
        if wrong:
            out.append(f"{who}: {wrong}")
        elif spent_by_transfer[m.id] > to_cents(m.amount):
            out.append(f"{who}: the repayment is linked for more than its amount")
        elif spent_by_tx[(x.id.hex, s.friend_id)] > _limit(m, x, s):
            out.append(f"{who}: the expense is settled for more than the friend’s part")
    return out

def refuse_if_broken(db: Session, transfer_ids=(), tx_ids=(), status: int = 409):
    """After a change was made but not committed: undo it and say which links to change, when it broke any."""
    found = problems(db, set(transfer_ids), set(tx_ids))
    if found:
        db.rollback()
        shown = "; ".join(found[:3]) + (f"; and {len(found) - 3} more" if len(found) > 3 else "")
        raise HTTPException(status_code=status, detail={"message": f"This change doesn’t fit the repayments linked to it ({shown}). Change those links first.", "links": found})

def trim_after_restore(db: Session, transfer_ids=(), tx_ids=()) -> int:
    """Undo brought entries back: a link that no longer fits (the other side was edited meanwhile) is removed, and only that
    one. Of links that together are too much, the oldest are kept. Links change no balance. Returns how many were removed."""
    transfer_ids, tx_ids = set(transfer_ids), set(tx_ids)
    live = _scope(db, transfer_ids, tx_ids)
    kept_t: dict[str, int] = {}
    kept_x: dict[tuple[str, str], int] = {}
    touched = lambda m, x: m.id in transfer_ids or x.id.hex in tx_ids
    # What was not brought back is what it was: counted first, and kept
    for s, m, x in live:
        if not touched(m, x):
            kept_t[m.id] = kept_t.get(m.id, 0) + s.cents
            kept_x[(x.id.hex, s.friend_id)] = kept_x.get((x.id.hex, s.friend_id), 0) + s.cents
    dropped = 0
    for s, m, x in live:
        if not touched(m, x):
            continue
        key = (x.id.hex, s.friend_id)
        if _kind_problem(s, m, x) is None and kept_t.get(m.id, 0) + s.cents <= to_cents(m.amount) and kept_x.get(key, 0) + s.cents <= _limit(m, x, s):
            kept_t[m.id] = kept_t.get(m.id, 0) + s.cents
            kept_x[key] = kept_x.get(key, 0) + s.cents
        else:
            db.delete(s)
            dropped += 1
    if dropped:
        db.flush()
    return dropped

# ---------- an income that becomes a repayment ----------
def move_entry(db: Session, old: tuple[str, str], new: tuple[str, str], only: dict | None = None) -> dict:
    """Point the references, files and links of one entry at another entry (of the same or the other kind): an income
    becoming a repayment, and back. `only` is what an earlier call returned as `moved`, so Undo brings back exactly those."""
    old = (old[0], entries.norm_id(old[1]))
    new = (new[0], entries.norm_id(new[1]))
    moved = {"references": [], "attachments": [], "links": []}
    if not old[1] or not new[1] or old == new:
        return moved
    want = lambda name, row_id: only is None or row_id in (only.get(name) or ())
    have = {r.norm for r in db.exec(select(Reference).where(Reference.target_kind == new[0], Reference.target_id == new[1])).all()}
    for row in db.exec(select(Reference).where(Reference.target_kind == old[0], Reference.target_id == old[1]).order_by(Reference.created_date, Reference.id)).all():
        if not want("references", row.id) or row.norm in have:
            continue
        have.add(row.norm)
        row.target_kind, row.target_id, row.orphan_since = new[0], new[1], None
        db.add(row)
        moved["references"].append(row.id)
    for row in db.exec(select(Attachment).where(Attachment.target_kind == old[0], Attachment.target_id == old[1])).all():
        if not want("attachments", row.id):
            continue
        row.target_kind, row.target_id, row.orphan_since = new[0], new[1], None
        db.add(row)
        moved["attachments"].append(row.id)
    links = db.exec(select(EntryLink)).all()
    pairs = {frozenset(((k.a_kind, k.a_id), (k.b_kind, k.b_id))) for k in links}
    for row in links:
        a, b = (row.a_kind, row.a_id), (row.b_kind, row.b_id)
        if old not in (a, b) or not want("links", row.id):
            continue
        a2, b2 = new if a == old else a, new if b == old else b
        pair = frozenset((a2, b2))
        if a2 == b2 or pair in pairs:
            continue
        pairs.discard(frozenset((a, b))); pairs.add(pair)
        row.a_kind, row.a_id = a2
        row.b_kind, row.b_id = b2
        row.orphan_since = None
        db.add(row)
        moved["links"].append(row.id)
    return moved

# ---------- the nightly clean-up ----------
def sweep_settlements(db: Session, today, limit, live: dict) -> int:
    """Links whose repayment or expense is missing are marked the day they were first found so, forgotten when both are
    back, and removed 30 days later (the same rule as for references and links). Returns how many were removed."""
    gone = 0
    for row in db.exec(select(Settlement)).all():
        here = row.transfer_id in live["transfer"] and row.transaction_id in live["transaction"]
        if here and row.orphan_since:
            row.orphan_since = None
            db.add(row)
        elif not here and not row.orphan_since:
            row.orphan_since = today
            db.add(row)
        elif not here and row.orphan_since <= limit:
            db.delete(row)
            gone += 1
    return gone
