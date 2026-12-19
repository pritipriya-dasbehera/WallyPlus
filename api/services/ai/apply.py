"""Checks what a model answered and saves what is good. Every answer is untrusted: it is read value by value, a bad value is
dropped and the rest is kept, and nothing here can add, delete or approve anything or change a setting.

A row of the scratch pad is only ever filled where the user has not decided: a value the user typed (`filled` says `user`) is never
overwritten, also when it was typed while the job was running, because every row is read fresh just before it is written. AI never
sets `match`, `skip` or `action` (a possible duplicate stays the user's decision)."""
import re
import unicodedata
from dataclasses import dataclass, field

from sqlmodel import Session, select

from ...models.ai import Suggestion
from ...models.categories import Category
from ...models.friends import Friend
from ...models.statements import StatementRow
from ...util import to_cents, utcnow
from . import tasks
from .mask import normalise

TEXT_MAX = {"name": 80, "note": 200, "reason": 120}
MAX_CENTS = 10_000_000_000       # a sanity bound for one amount
MAX_LINKS = 5
MARK = " \u00b7 AI: "          # separates a reason the matching or a rule gave from AI's own, so Undo can take only AI's away
AI_FIELDS = ("category", "name", "note", "friend_shares", "settles", "reason")


def clean_text(value, limit: int):
    """The text, or None when it is not usable: not text, empty, too long, or holding markup. Never cut, so no half sentence is saved."""
    if not isinstance(value, str): return None
    text = " ".join(normalise(value, None).split())
    if not text or len(text) > limit: return None
    if "<" in text or ">" in text: return None      # tags, and the made-up ids (<num1>) of the masking, are not names
    if all(unicodedata.category(c)[0] in "PSZ" for c in text): return None
    return text


def _cents(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_CENTS else None


@dataclass
class Ctx:
    """What an answer may refer to, in real terms."""
    categories: set = field(default_factory=set)
    friends: dict = field(default_factory=dict)       # friend id -> name, not archived
    costs: dict = field(default_factory=dict)         # (transaction id, friend id) -> cents still open


def make_ctx(db: Session, rows=()) -> Ctx:
    friends = {f.id: f.name for f in db.exec(select(Friend)).all() if not f.archived}
    costs = {(c["tx"], c["friend"]): c["left"] for c in tasks.open_costs(db, tasks.pending_links(rows))} if friends else {}
    return Ctx({c.name for c in db.exec(select(Category)).all()}, friends, costs)


# ---------- the scratch pad ----------
def fill_row(r: StatementRow, item: dict, ctx: Ctx) -> set:
    """Fill in what `item` (real names and ids) says, where that is allowed. Returns the fields that were filled."""
    if r.status in ("skipped", "matched") or r.action in ("skip", "match"):
        return set()
    f, done = dict(r.filled or {}), set()
    cat = item.get("category")
    if isinstance(cat, str) and r.type != "transfer" and not (r.category or "").strip() and f.get("category") != "user" and cat in ctx.categories:
        r.category, f["category"] = cat, "ai"; done.add("category")
    name = clean_text(item.get("name"), TEXT_MAX["name"])
    if name and f.get("name") in (None, "", "file") and name != r.name:
        r.name, f["name"] = name, "ai"; done.add("name")
    note = clean_text(item.get("note"), TEXT_MAX["note"])
    if note and not (r.note or "").strip() and f.get("note") not in ("user", "ai"):
        r.note, f["note"] = note, "ai"; done.add("note")
    split = item.get("split")
    if isinstance(split, dict) and split and r.type == "expense" and r.direction == "out" and not r.friend_shares and f.get("friend_shares") not in ("user", "ai"):
        good = {k: v for k, v in split.items() if k in ctx.friends and _cents(v)}
        # One bad part drops the whole split: half a split would put the wrong figures against a friend
        if len(good) == len(split) and sum(good.values()) <= to_cents(r.amount):
            r.friend_shares, f["friend_shares"] = dict(good), "ai"; done.add("friend_shares")
    links = item.get("repays")
    if isinstance(links, list) and links and r.type == "transfer" and r.other_friend and r.direction == "in" and not r.settles and f.get("settles") not in ("user", "ai"):
        seen, picked, total = set(), [], 0
        for k in links:
            tx, cents = (k.get("transaction_id"), k.get("cents")) if isinstance(k, dict) else (None, None)
            if not isinstance(tx, str) or tx in seen or not _cents(cents) or cents > ctx.costs.get((tx, r.other_friend), 0): picked = None; break
            seen.add(tx); picked.append({"transaction_id": tx, "cents": cents}); total += cents
        if picked and len(picked) <= MAX_LINKS and total <= to_cents(r.amount):
            for k in picked: ctx.costs[(k["transaction_id"], r.other_friend)] -= k["cents"]
            r.settles, f["settles"] = picked, "ai"; done.add("settles")
    if done:
        r.filled = f
    return done


def reason_of(r: StatementRow, item: dict, done: set) -> str:
    """The short reason to show with what was filled in. A possible duplicate may get a hint too, but only in the reason: the
    decision stays the person's."""
    reason = clean_text(item.get("reason"), TEXT_MAX["reason"])
    return reason if reason and (done or r.status == "possible") else ""


def settle_reasons(rows, reasons: dict) -> None:
    """Write the reasons after the statement was refreshed (matching clears a row's reason when it works the row out again). What a
    rule or the matching said stays, and AI's is added after it."""
    for r in rows:
        text = reasons.get(r.id)
        if not text: continue
        f = dict(r.filled or {})
        base = r.reason.split(MARK)[0] if f.get("reason") == "ai" and MARK in r.reason else ("" if f.get("reason") == "ai" else r.reason)
        r.reason, f["reason"] = (base + MARK + text) if base else text, "ai"
        r.filled = f


def undo_row(r: StatementRow) -> bool:
    """Take back what AI filled in on this row, and only that."""
    f = dict(r.filled or {})
    if "ai" not in f.values(): return False
    if f.get("category") == "ai": r.category = ""
    if f.get("name") == "ai": r.name = r.raw_name; f["name"] = "file"
    if f.get("note") == "ai": r.note = ""
    if f.get("friend_shares") == "ai": r.friend_shares = None
    if f.get("settles") == "ai": r.settles = None
    if f.get("reason") == "ai": r.reason = r.reason.split(MARK)[0] if MARK in r.reason else ""
    r.filled = {k: v for k, v in f.items() if v != "ai"}
    return True


def accept_row(r: StatementRow) -> bool:
    """The user checked it: the values are theirs now (and rule learning treats them like any value they typed)."""
    f = dict(r.filled or {})
    if "ai" not in f.values(): return False
    r.filled = {k: ("user" if v == "ai" else v) for k, v in f.items() if not (k == "reason" and v == "ai")}
    return True


def ai_rows(rows) -> list:
    return [r for r in rows if "ai" in (r.filled or {}).values()]


# ---------- from a model's answer to real values ----------
def resolve(batch: tasks.Batch, answer) -> dict:
    """{statement row id: item with real names and ids}. Rows the model made up, repeated rows and values that were not asked for are dropped."""
    out: dict = {}
    rows = answer.get("rows") if isinstance(answer, dict) else None
    if not isinstance(rows, list): return out
    for it in rows:
        if not isinstance(it, dict): continue
        rid = it.get("id")
        if not isinstance(rid, str) or rid not in batch.rows or batch.rows[rid] in out: continue
        want = batch.wanted.get(rid, set())
        item = {}
        cat = it.get("category")
        if "category" in want and isinstance(cat, str) and cat in batch.categories: item["category"] = batch.categories[cat]
        for k in ("name", "note"):
            if k in want and isinstance(it.get(k), str): item[k] = it[k]
        if isinstance(it.get("reason"), str): item["reason"] = it["reason"]
        split = it.get("split")
        if "split" in want and isinstance(split, list) and split:
            parts = {}
            for p in split:
                fid = batch.friends.get(p.get("friend")) if isinstance(p, dict) and isinstance(p.get("friend"), str) else None
                if fid is None or fid in parts: parts = None; break
                parts[fid] = p.get("cents")
            if parts: item["split"] = parts
        repays = it.get("repays")
        if "repays" in want and isinstance(repays, list) and repays:
            links = []
            for p in repays:
                tx = batch.costs.get(p.get("cost")) if isinstance(p, dict) and isinstance(p.get("cost"), str) else None
                if tx is None: links = None; break
                links.append({"transaction_id": tx[0], "cents": p.get("cents")})
            if links: item["repays"] = links
        out[batch.rows[rid]] = item
    return out


def fill_rows(db: Session, statement_id: str, items: dict) -> tuple[dict, dict]:
    """Fill the rows of one statement from {row id: item with real names and ids}: the one place that writes AI's values, for the
    button and for the chat connection alike. Each row is read fresh here, so what the person changed in the meantime stays.
    Returns ({row id: the fields filled}, {row id: reason}). The caller refreshes the statement, calls settle_reasons and commits."""
    rows = db.exec(select(StatementRow).where(StatementRow.statement_id == statement_id)).all()
    by_id = {r.id: r for r in rows}
    ctx = make_ctx(db, rows)
    changed, reasons = {}, {}
    for rid, item in items.items():
        r = by_id.get(rid)
        if r is None or not isinstance(item, dict) or r.status in ("skipped", "matched") or r.action in ("skip", "match"):
            continue
        done = fill_row(r, item, ctx)
        reason = reason_of(r, item, done)
        if done or reason:
            db.add(r)
            changed[rid] = sorted(done)
            if reason: reasons[rid] = reason
    return changed, reasons


# ---------- suggestions for entries that already exist ----------
def current_fields(kind: str, entry) -> dict:
    return {"name": entry.name, "category": entry.category, "note": entry.note or ""} if kind == "transaction" else {"note": entry.note or ""}


def suggest_fields(db: Session, kind: str, entry, item: dict) -> dict:
    """The fields of a suggestion that are valid and different from what the entry has now."""
    have, out = current_fields(kind, entry), {}
    cats = {c.name for c in db.exec(select(Category)).all()}
    cat = item.get("category")
    if kind == "transaction" and isinstance(cat, str) and cat in cats and cat != have["category"]: out["category"] = cat
    name = clean_text(item.get("name"), TEXT_MAX["name"])
    if kind == "transaction" and name and name != have["name"]: out["name"] = name
    note = clean_text(item.get("note"), TEXT_MAX["note"])
    if note and note != have["note"]: out["note"] = note
    return out


def save_field_suggestion(db: Session, kind: str, entry_id: str, entry, fields: dict, reason) -> Suggestion | None:
    if not fields: return None
    for old in db.exec(select(Suggestion).where(Suggestion.target_kind == kind, Suggestion.target_id == entry_id, Suggestion.status == "open")).all():
        if "fields" in old.changes: db.delete(old)       # a newer suggestion for the same entry replaces the old one
    have = current_fields(kind, entry)
    s = Suggestion(target_kind=kind, target_id=entry_id, changes={"fields": fields, "base": {k: have[k] for k in fields}},
                   reason=clean_text(reason, TEXT_MAX["reason"]) or "")
    db.add(s)
    return s


def save_link_suggestion(db: Session, kind: str, entry_id: str, other_kind: str, other_id: str, reason) -> Suggestion | None:
    for old in db.exec(select(Suggestion).where(Suggestion.target_kind == kind, Suggestion.target_id == entry_id)).all():
        if old.status == "open" and old.changes.get("link") == {"kind": other_kind, "id": other_id}: return None
    s = Suggestion(target_kind=kind, target_id=entry_id, changes={"link": {"kind": other_kind, "id": other_id}},
                   reason=clean_text(reason, TEXT_MAX["reason"]) or "")
    db.add(s)
    return s


def state_of(db: Session, s: Suggestion, live: dict) -> str:
    """open, accepted, dismissed, stale (the entry or the other side changed since) or missing (the entry was deleted: ignored)."""
    if s.target_id not in live.get(s.target_kind, ()): return "missing"
    if s.status != "open": return s.status
    link = s.changes.get("link")
    if link:
        if link.get("id") not in live.get(link.get("kind"), ()): return "stale"
        from ...models.details import EntryLink
        a, b = (s.target_kind, s.target_id), (link["kind"], link["id"])
        for k in db.exec(select(EntryLink)).all():
            if {(k.a_kind, k.a_id), (k.b_kind, k.b_id)} == {a, b}: return "stale"
        return "open"
    entry = _entry(db, s.target_kind, s.target_id)
    have = current_fields(s.target_kind, entry) if entry is not None else {}
    return "open" if all(have.get(k) == v for k, v in (s.changes.get("base") or {}).items()) else "stale"


def _entry(db: Session, kind: str, entry_id: str):
    from uuid import UUID
    from ...models.accounts import Transfer
    from ...models.transactions import Transaction
    try:
        return db.get(Transaction, UUID(entry_id)) if kind == "transaction" else db.get(Transfer, entry_id)
    except ValueError:
        return None
