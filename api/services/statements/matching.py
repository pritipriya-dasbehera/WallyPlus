"""What a statement's rows are in Wally: the fingerprint of each row, the account each belongs to, whether it is already
there (skipped, matched, possible) and, for new rows, suggestions that need no AI.

Everything here works on saved rows, never on the file, so it can run again whenever the account or an answer changes.
The user's own edits are kept: a field the user set is marked `user` in `row.filled` and is never overwritten."""
import hashlib
import re
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

from sqlmodel import Session, select

from ...models.accounts import Account, Transfer
from ...models.details import Reference
from ...models.friends import Friend, Settlement
from ...models.money import ImportRule
from ...models.statements import StatementRef, StatementRow
from ...models.transactions import Transaction
from ...util import to_cents
from .. import entries
from ..friends import paid_cents
from . import check
from .contract import ACCOUNT_KINDS, ParsedStatement, Row

WINDOW = 3   # days either side
UNCATEGORISED = "Uncategorised"   # what a blank category becomes when the statement is added

_CASH = re.compile(r"(?i)\b(atm|cash\s*(?:wdl|withdrawal|w/d)|nwd|cwdr?|self\s+withdrawal)\b")
_CARD_PAYMENT = re.compile(r"(?i)\b(credit\s*card|cc\s*payment|card\s*payment|cred\s*club|billdesk\s*cc)\b")
_LITE = re.compile(r"(?i)upi\s*lite")


def _same(a, b) -> bool:
    return (a or "") == (b or "")


# ---------- the fingerprint of a row ----------

def assign_refs(rows: list[StatementRow], force: bool = False) -> None:
    """Worked out from the file's values once the account is known: account, date, direction, amount, the original text and
    the reference or balance. Editing a row never changes it, so overlapping statements are recognised. Identical rows in
    one file (two coffees on a day) stay apart by their number."""
    seen: dict[str, int] = {}
    for r in sorted((x for x in rows if x.from_file), key=lambda x: x.position):
        tail = r.refs[0] if r.refs else (str(r.balance) if r.balance is not None else "")
        base = "|".join([r.account_id or "", (r.file_date or r.date).isoformat(), r.direction, str(r.file_amount if r.file_amount is not None else r.amount), r.raw.strip().lower(), tail])
        n = seen.get(base, 0)
        seen[base] = n + 1
        # Worked out once: editing a row never changes it. Only a new account for the whole statement (force) does.
        if force or not r.import_ref:
            r.import_ref = hashlib.sha256(f"{base}|{n}".encode()).hexdigest()[:32]
    for r in rows:
        if not r.from_file and not r.import_ref:
            r.import_ref = hashlib.sha256(f"manual|{r.id}".encode()).hexdigest()[:32]


# ---------- accounts ----------

def _last4(text: str) -> str:
    digits = re.sub(r"\D", "", text or "")
    return digits[-4:] if len(digits) >= 4 else ""


def account_for_hint(accounts: list[Account], hint: str, kind: str = "") -> str | None:
    """By the last four digits, and the kind when it is known. Never by the exact text."""
    key = _last4(hint)
    if not key:
        return None
    found = [a for a in accounts if a.last4 == key and not a.archived]
    if kind in ACCOUNT_KINDS:
        narrowed = [a for a in found if a.kind == kind]
        found = narrowed or found
    return found[0].id if len(found) == 1 else None


def resolve_accounts(st, rows: list[StatementRow], accounts: list[Account], remembered: dict[str, str]) -> None:
    """Each row's account: the user's choice stays; else what its text in the file was answered to be; else the last four
    digits; else the statement's own account (for rows that name none)."""
    ids = {a.id for a in accounts}
    for r in rows:
        if r.filled.get("account") == "user":
            continue
        if r.account_hint:
            choice = st.account_map.get(r.account_hint)
            if choice is None:
                choice = remembered.get(r.account_hint) or account_for_hint(accounts, r.account_hint) or ""
                st.account_map = {**st.account_map, r.account_hint: choice}
            r.account_id = choice if choice in ids else None
        else:
            r.account_id = st.account_id if st.account_id in ids else None


# ---------- directions ----------

def recompute(st, rows: list[StatementRow], kind: str | None) -> None:
    """Work out directions and the balance check again, for rows that came from the file: when the account (and so its
    kind) changes, or the user answers what unmarked amounts mean. Reads only saved values, never the file. A direction
    the file proved (columns, mark, text) stays; the rest is worked out from the balances again."""
    from .finish import finish
    ordered = sorted((r for r in rows if r.from_file), key=lambda r: r.position)
    proven = ("columns", "mark", "column", "text", "row")   # "row": the person answered for this one row
    prows = []
    for r in ordered:
        keep = r.direction_source in proven
        conflict = r.direction_source == "conflict"   # stays unsettled until the person answers that row
        prows.append(Row(date=r.file_date or r.date, name=r.raw_name, raw=r.raw, amount=r.file_amount if r.file_amount is not None else r.amount,
                         direction=r.direction if keep else "", balance=r.balance, refs=list(r.refs),
                         direction_source=r.direction_source if keep or conflict else "", sign=r.sign, position=r.position, account=r.account_hint))
    ps = ParsedStatement(rows=prows, opening=st.opening, closing=st.closing, unread=[None] * len(st.unread or []))
    ps.warnings = []
    finish(ps, st.answers.get("unmarked"), kind if kind in ACCOUNT_KINDS else None)
    for r, p in zip(ordered, prows):
        r.direction, r.direction_source = p.direction, p.direction_source
    st.info = {**st.info, "balance": ps.balance.as_dict(), "needs_direction": ps.needs_direction, "direction_question": ps.direction_question,
               "account_kind": ps.account_kind}
    st.warnings = [w for w in (st.warnings or []) if not _is_balance_warning(w)] + [w for w in ps.warnings if _is_balance_warning(w)]
    if ps.opening is not None and st.opening is None:
        st.opening = ps.opening
    if ps.closing is not None and st.closing is None:
        st.closing = ps.closing
    for r in ordered:
        if r.type in ("expense", "income") and r.direction in ("in", "out"):
            want = "income" if r.direction == "in" else "expense"
            if r.type != want:   # also a type the user chose: the direction the file proves wins
                chosen = r.filled.get("type") == "user"
                r.type, r.filled = want, {**r.filled, "type": "check" if chosen else "file"}   # a changed choice is shown to confirm
                if chosen and r.filled.get("category") == "user":   # a category picked for the other kind of row may not fit
                    r.category = ""
                    r.filled = {k: v for k, v in r.filled.items() if k != "category"}


_BALANCE_WARNINGS = ("The balances ", "The first balance ", "The last balance ", "The dates are not in order", "The rows belong to different accounts")


def _is_balance_warning(w: str) -> bool:
    return w.startswith(_BALANCE_WARNINGS)


def apply_date_order(st, rows: list[StatementRow], order: str) -> bool:
    """The user's answer about day/month for a file that is ambiguous: every date is swapped (day with month), or nothing is.
    Returns False, changing nothing, when it can't be applied to every date. Only dmy and mdy can be swapped."""
    current = st.info.get("date_order") or "dmy"
    if order == current:
        st.info = {**st.info, "date_order_ambiguous": False}
        return True
    if {order, current} != {"dmy", "mdy"}:
        return False
    swap = lambda d: d.replace(month=d.day, day=d.month)
    file_rows = [r for r in rows if r.from_file and r.file_date is not None]
    try:
        new = {r.id: swap(r.file_date) for r in file_rows}
        period = [None if d is None else swap(d) for d in (st.period_from, st.period_to)]
    except ValueError:
        return False
    for r in file_rows:
        if r.filled.get("date") != "user":
            r.date = new[r.id]
        r.file_date = new[r.id]
    st.period_from, st.period_to = period
    st.info = {**st.info, "date_order": order, "date_order_ambiguous": False}
    return True


# ---------- matching ----------

def _cents_set(t) -> set[int]:
    # What was paid: the own share plus what friends owe (the same as the amount when nothing is shared)
    return {paid_cents(t)} if isinstance(t, Transaction) else {to_cents(t.amount)}


def _similar(a: str, b: str) -> bool:
    from ...routers.data import similar
    return similar(a, b)


def _by(items):
    return {i.id: i for i in items}


def rematch(db: Session, st, rows: list[StatementRow], accounts: list[Account], friends: list[Friend], only: set[str] | None = None) -> None:
    """Set status, action and the suggestions of every row the user has not decided. `db` is only read."""
    from ...routers.data import apply_rules, past_choices
    todo = sorted(rows, key=lambda r: (r.position, r.id))
    dated = [r.date for r in todo if r.date]
    if not dated:
        return
    lo, hi = min(dated) - timedelta(days=WINDOW), max(dated) + timedelta(days=WINDOW)
    txs = db.exec(select(Transaction).where(Transaction.date >= lo, Transaction.date <= hi)).all()
    moves = db.exec(select(Transfer).where(Transfer.date >= lo, Transfer.date <= hi)).all()
    refs_all = db.exec(select(StatementRef)).all()
    known = {x.import_ref: x for x in refs_all}
    # What other statements already cover: a transaction by any row, a transfer by side
    covered_tx = {x.target_id for x in refs_all if x.target_kind == "transaction" and x.statement_id != st.id}
    covered_side = {(x.target_id, x.side) for x in refs_all if x.target_kind == "transfer" and x.statement_id != st.id}
    by_ref: dict[str, list] = {}
    for ref in db.exec(select(Reference).where(Reference.orphan_since.is_(None))).all():
        by_ref.setdefault(ref.norm, []).append(ref)
    rules = db.exec(select(ImportRule).order_by(ImportRule.position, ImportRule.id)).all()
    shim = [SimpleNamespace(name=r.name or r.raw_name, type=r.type) for r in todo]
    past = past_choices(db, shim)
    taken_tx: set[str] = set()
    taken_side: set[tuple[str, str]] = set()
    acct = {a.id: a for a in accounts}
    for r in todo:
        # Rows that are not being worked out again keep what they matched, so no entry is matched twice
        if r.filled.get("action") == "user" or (only is not None and r.id not in only):
            if r.match_kind == "transaction":
                taken_tx.add(r.match_id)
            elif r.match_kind == "transfer":
                taken_side.add((r.match_id, "from" if r.direction == "out" else "to"))
    # Two passes: sure matches first, so a "possible" guess never takes an entry a later row matches for certain
    later = []
    for r in todo:
        if r.filled.get("action") == "user" or (only is not None and r.id not in only):
            continue
        r.status, r.action, r.match_kind, r.match_id, r.reason = "new", "", "", "", ""
        _forget_match(r)
        cents = to_cents(r.amount)
        side = "from" if r.direction == "out" else "to"
        # 1: this exact row is in Wally already
        ref = known.get(r.import_ref)
        if ref and ref.statement_id != st.id and entries.exists(db, ref.target_kind, ref.target_id):
            r.status, r.action, r.match_kind, r.match_id = "skipped", "skip", ref.target_kind, ref.target_id
            r.reason = "Already added from another statement."
            continue
        if r.import_ref and db.exec(select(Transaction.id).where(Transaction.import_ref == r.import_ref)).first():
            r.status, r.action, r.reason = "skipped", "skip", "Already added by an earlier import."
            continue
        hit = _find(r, cents, side, r.account_id, txs, moves, by_ref, known, covered_tx, covered_side, taken_tx, taken_side, db)
        if hit and hit[2] == "matched":
            _take(r, hit, side, taken_tx, taken_side)
        else:
            later.append(r)
    for r in later:
        cents, side = to_cents(r.amount), "from" if r.direction == "out" else "to"
        hit = _find(r, cents, side, r.account_id, txs, moves, by_ref, known, covered_tx, covered_side, taken_tx, taken_side, db)
        if hit:
            _take(r, hit, side, taken_tx, taken_side)
            continue
        _fill(r, rules, past, acct, accounts, friends, db)


def _take(r, hit, side, taken_tx, taken_side) -> None:
    kind, target, status, why = hit
    r.status, r.match_kind, r.match_id, r.reason = status, kind, target.id.hex if kind == "transaction" else target.id, why
    if status != "matched":
        if kind == "transaction" and r.type != "transfer":
            copy_from_entry(r, target)
        return   # a guess reserves nothing
    r.action = "match"
    if kind == "transfer":
        r.type = "transfer"
        r.filled = {**r.filled, "type": "file"}
        taken_side.add((r.match_id, side))
    else:
        taken_tx.add(r.match_id)


def copy_from_entry(r, cand) -> None:
    """Fill what is still blank on the row (category, person, tags) from the entry it may be the same as."""
    f = dict(r.filled)
    if f.get("category") != "user" and not (r.category or "").strip() and cand.category and cand.category != UNCATEGORISED:
        r.category, f["category"] = cand.category, "match"
    if f.get("person") != "user" and r.person_id is None and not r.shared:
        r.person_id, r.shared, f["person"] = cand.person_id, cand.person_id is None, "match"
    if f.get("tags") != "user" and not r.tags and cand.tags:
        r.tags, f["tags"] = list(cand.tags), "match"
    r.filled = f


def _forget_match(r) -> None:
    """Drop what an earlier guess copied onto the row, so a rematch never leaves it behind."""
    f = dict(r.filled)
    if f.get("category") == "match":
        r.category = ""
        f.pop("category")
    if f.get("person") == "match":
        r.person_id, r.shared = None, False
        f.pop("person")
    if f.get("tags") == "match":
        r.tags = []
        f.pop("tags")
    r.filled = f


def _find(r, cents, side, mine, txs, moves, by_ref, known, covered_tx, covered_side, taken_tx, taken_side, db):
    """(kind, entry, status, reason) of the first rule that fits, or None."""
    # 2: the same UPI reference and amount
    for value in r.refs or []:
        for ref in by_ref.get(entries.norm_ref(value), []):
            if ref.target_kind == "transaction":
                t = next((t for t in txs if t.id.hex == ref.target_id), None) or db.get(Transaction, _uuid(ref.target_id))
                if t and t.id.hex not in taken_tx and cents in _cents_set(t) and _fits_account(t, mine):
                    return "transaction", t, "matched", "Same UPI reference and amount."
            else:
                m = next((m for m in moves if m.id == ref.target_id), None) or db.get(Transfer, ref.target_id)
                if m and cents in _cents_set(m) and _side_ok(m, mine, side) and (m.id, side) not in taken_side and (m.id, side) not in covered_side:
                    return "transfer", m, "matched", "Same UPI reference and amount, and this account is on that side."
    # 3: a transfer with this account on the correct side
    for m in moves:
        if cents in _cents_set(m) and _side_ok(m, mine, side) and abs((m.date - r.date).days) <= WINDOW and (m.id, side) not in taken_side and (m.id, side) not in covered_side:
            return "transfer", m, "matched", "A transfer with the same amount, within 3 days."
    if r.type == "transfer" and r.filled.get("type") == "user":
        return None
    kind = "income" if r.direction == "in" else "expense"
    same = [t for t in txs if t.id.hex not in taken_tx and t.type == kind and cents in _cents_set(t) and abs((t.date - r.date).days) <= WINDOW and _fits_account(t, mine)]
    # 4: typed by hand
    hand = [t for t in same if not t.import_ref and t.id.hex not in covered_tx]
    close = next((t for t in hand if _similar(t.name, r.name or r.raw_name)), None)
    if close:
        return "transaction", close, "matched", "Typed by hand: same amount, within 3 days, and a similar name."
    day = next((t for t in hand if t.date == r.date), None)
    if day:
        return "transaction", day, "possible", "Typed by hand: same amount and day, but a different name."
    # Same amount within 3 days but another name and day: the user is asked, never matched by itself
    if hand:
        return "transaction", min(hand, key=lambda t: abs((t.date - r.date).days)), "possible", "Typed by hand: same amount within 3 days."
    # 5: imported from another source
    other = next((t for t in same if (t.import_ref or t.id.hex in covered_tx) and (t.import_ref != r.import_ref)), None)
    if other:
        return "transaction", other, "possible", "Already added from another source: same amount, within 3 days."
    return None


def _uuid(value):
    from uuid import UUID
    try:
        return UUID(value)
    except ValueError:
        return None


def _fits_account(t, mine) -> bool:
    return not t.account_id or not mine or t.account_id == mine


def _side_ok(m, mine, side) -> bool:
    return bool(mine) and (m.from_account if side == "from" else m.to_account) == mine


# ---------- new rows: category, person and suggestions ----------

def _fill(r, rules, past, acct, accounts, friends, db) -> None:
    f = dict(r.filled)
    if r.direction in ("in", "out") and f.get("type") != "user":
        r.type = "income" if r.direction == "in" else "expense"
        f["type"] = "check" if f.get("type") == "check" else "file"   # "check": the person's own type was overruled, till they look
    text = f"{r.raw_name} {r.raw}"
    if f.get("type") != "user" and f.get("other") != "user" and r.direction in ("in", "out"):
        _suggest_transfer(r, f, text, acct, accounts, friends, db)
    r.filled = f
    if r.type == "transfer":
        r.action = ""
        return
    name = (r.name or r.raw_name).strip()
    rule = None
    if f.get("category") != "user" or f.get("person") != "user":
        from ...routers.data import apply_rules
        rule = apply_rules(rules, name) or apply_rules(rules, r.raw_name)
    last = past.get((name.lower(), r.type))
    if f.get("category") != "user":
        if rule and rule.category:
            r.category, f["category"], r.reason = rule.category, "rule", "From an import rule."
        elif last and last.category != UNCATEGORISED:   # "Uncategorised" is no answer: AI may still be asked
            r.category, f["category"], r.reason = last.category, "past", "As the same name was added before."
        elif f.get("category") in ("rule", "past"):
            r.category = ""
            f.pop("category", None)
    if f.get("person") != "user":
        if rule and rule.set_person:
            r.person_id, r.shared, f["person"] = rule.person_id, rule.person_id is None, "rule"
        elif last and not rule:
            r.person_id, r.shared, f["person"] = last.person_id, last.person_id is None, "past"
    if f.get("tags") != "user" and last and last.tags and not r.tags:
        r.tags, f["tags"] = list(last.tags), "past"
    r.filled = f


def _suggest_transfer(r, f, text, acct, accounts, friends, db) -> None:
    """Cash withdrawals, card payments, rows naming another account's last four digits, UPI Lite top-ups and friends. The
    user must confirm the type of these rows: it is marked `suggest` until they touch it."""
    mine = r.account_id
    others = [a for a in accounts if a.id != mine and not a.archived]
    pick = None
    if _LITE.search(text):
        w = [a for a in others if a.kind == "wallet"]
        pick = (w[0].id, "A UPI Lite top-up moves money to a wallet.") if len(w) == 1 else None
        r.name = r.name if f.get("name") == "user" else "UPI Lite"
    elif _CASH.search(text) and r.direction == "out":
        c = [a for a in others if a.kind == "cash"]
        pick = (c[0].id, "A cash withdrawal moves money to the cash account.") if len(c) == 1 else None
    elif _CARD_PAYMENT.search(text) and r.direction == "out":
        c = [a for a in others if a.kind == "card"]
        pick = (c[0].id, "This looks like a card payment.") if len(c) == 1 else None
    if not pick:
        for a in others:
            if a.last4 and re.search(rf"(?<!\d){a.last4}(?!\d)", text):
                pick = (a.id, f"The text names the account ending {a.last4}.")
                break
    friend = next((x for x in friends if x.match and not x.archived and x.match.lower() in text.lower()), None)
    if pick and not friend:
        r.type, r.other_account, r.other_friend = "transfer", pick[0], None
        f["type"], f["other"], r.reason = "suggest", "suggest", pick[1]
    elif friend:
        r.type, r.other_account, r.other_friend = "transfer", None, friend.id
        f["type"], f["other"], r.reason = "suggest", "suggest", f"The text names {friend.name}."
        if r.direction == "in" and not r.settles:
            r.settles = open_expenses_for(db, friend.id, to_cents(r.amount))
            if r.settles:
                f["settles"] = "suggest"


def open_expenses_for(db: Session, friend_id: str, cents: int) -> list | None:
    """Expenses this friend still owes for that add up to the amount: one, or a few of the oldest that fit exactly."""
    settled: dict[str, int] = {}
    for s in db.exec(select(Settlement).where(Settlement.friend_id == friend_id)).all():
        settled[s.transaction_id] = settled.get(s.transaction_id, 0) + s.cents
    opens = []
    for t in db.exec(select(Transaction).where(Transaction.friend_shares.is_not(None)).order_by(Transaction.date, Transaction.created_date)).all():
        left = (t.friend_shares or {}).get(friend_id, 0) - settled.get(t.id.hex, 0)
        if left > 0:
            opens.append((t.id.hex, left))
    opens = opens[:40]
    for size in (1, 2, 3):
        found = _subset(opens, cents, size)
        if found:
            return [{"transaction_id": k, "cents": c} for k, c in found]
    return None


def _subset(items, target, size, start=0, chosen=()):
    if size == 0:
        return list(chosen) if target == 0 else None
    for i in range(start, len(items)):
        if items[i][1] <= target:
            hit = _subset(items, target - items[i][1], size - 1, i + 1, chosen + (items[i],))
            if hit:
                return hit
    return None


# ---------- what needs attention ----------

def decide(rows: list[StatementRow], accounts_exist: bool, friends: set[str]) -> None:
    """A row nothing needs attention for is added; the rest wait for the user. What the user decided stays."""
    for r in rows:
        if r.filled.get("action") == "user":
            continue
        if r.status == "new":
            r.action = "" if attention(r, accounts_exist, friends) else "add"
        elif r.status == "possible":
            r.action = ""


def attention(r: StatementRow, accounts_exist: bool, friends: set[str]) -> list[str]:
    """Why a row cannot be added yet, in short codes the web app turns into words."""
    out = []
    if r.status == "skipped" or r.action == "skip":
        return out
    if r.direction not in ("in", "out"):
        out.append("direction")
    if accounts_exist and not r.account_id:
        out.append("account")
    if r.status == "possible" and r.filled.get("action") != "user":
        out.append("possible")
    if r.status == "matched" or r.action == "match":
        return out
    if r.type in ("expense", "income") and r.direction in ("in", "out") and r.type != ("income" if r.direction == "in" else "expense"):
        out.append("confirm")   # the type contradicts the direction: shown as "Check the type"
    if r.filled.get("type") in ("suggest", "check") and "confirm" not in out:
        out.append("confirm")
    if r.type == "transfer":
        if not (r.other_account or r.other_friend):
            out.append("other")
    # A blank category is not a problem: it is added as UNCATEGORISED
    if r.date is None or not r.amount or r.amount <= 0:
        out.append("amount")
    return out
