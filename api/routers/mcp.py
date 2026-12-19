"""Chat through MCP: Claude Code (or another MCP client) reads unfinished statements and fills in rows, with the same checks as the
button. On only when WALLY_MCP_TOKEN is set. There is no tool to add, delete, approve or change settings.

This is the small part of MCP's streamable HTTP that is needed (JSON-RPC over POST, no streaming, no sessions), written here instead
of using the official SDK: its dependency tree does not install on the slim Alpine image Wally ships on (it needs a Rust build), and
the tools are plain JSON. Everything returned goes through the masking (services/ai/mask.py), with ids that are real but not private."""
import json
import logging
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlmodel import Session, select, func

from ..database import get_session
from ..models.accounts import Account, label
from ..models.categories import Category
from ..models.friends import Friend
from ..models.statements import Statement
from ..models.transactions import Transaction
from ..services import entries
from ..services.ai import apply, jobs, tasks
from ..services.ai import settings as ai_settings
from ..services.ai.mask import Masker
from ..util import from_cents
from .auth import vault_on
from . import statements as sr

log = logging.getLogger("wally.mcp")
router = APIRouter(tags=["MCP"])
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_ROWS, MAX_FILL, MAX_SEARCH, MAX_TEXT = 100, 100, 30, 60_000


def _s(**props):
    return {"type": "object", "properties": props, "additionalProperties": False}


TOOLS = [
    {"name": "list_statements", "description": "The statements waiting in the scratch pad, with how many rows need attention (rows with no category are not counted; get_rows lists them too).",
     "inputSchema": _s()},
    {"name": "get_rows", "description": "Rows of one unfinished statement (text is masked: numbers and ids are hidden). Counts towards the daily limit.",
     "inputSchema": {**_s(statement_id={"type": "string"}, only_attention={"type": "boolean"}, offset={"type": "integer", "minimum": 0},
                          limit={"type": "integer", "minimum": 1, "maximum": MAX_ROWS}), "required": ["statement_id"]}},
    {"name": "search_entries", "description": "Search added transactions by name (masked).",
     "inputSchema": {**_s(query={"type": "string"}, limit={"type": "integer", "minimum": 1, "maximum": MAX_SEARCH}), "required": ["query"]}},
    {"name": "list_open_expenses", "description": "Shared costs a friend still owes for, with what is left open.",
     "inputSchema": _s(friend_id={"type": "string"})},
    {"name": "list_names", "description": "The names of the categories, accounts and friends (with the friends' ids).", "inputSchema": _s()},
    {"name": "fill_rows", "description": "Fill in rows of an unfinished statement. Only empty values are filled and marked as AI's; "
     "what the person typed is never changed, and nothing is added.",
     "inputSchema": {**_s(statement_id={"type": "string"}, rows={"type": "array", "maxItems": MAX_FILL, "items": {"type": "object", "properties": {
         "id": {"type": "string"}, "category": {"type": "string"}, "name": {"type": "string"}, "note": {"type": "string"}, "reason": {"type": "string"},
         "split": {"type": "array", "items": {"type": "object", "properties": {"friend_id": {"type": "string"}, "cents": {"type": "integer"}}}},
         "repays": {"type": "array", "items": {"type": "object", "properties": {"transaction_id": {"type": "string"}, "cents": {"type": "integer"}}}}},
         "required": ["id"]}}), "required": ["statement_id", "rows"]}},
    {"name": "suggest_changes", "description": "Save a suggestion for an existing entry (a category, name or note, or a related entry). The person accepts or dismisses it in Wally.",
     "inputSchema": {**_s(target_kind={"type": "string", "enum": ["transaction", "transfer"]}, target_id={"type": "string"}, category={"type": "string"},
                          name={"type": "string"}, note={"type": "string"}, related_kind={"type": "string", "enum": ["transaction", "transfer"]},
                          related_id={"type": "string"}, reason={"type": "string"}), "required": ["target_kind", "target_id"]}},
]


class ToolError(Exception):
    pass


# ---------- helpers ----------
def _masked_names(db: Session):
    m = Masker()
    cats = {m.mask(c.name, 60): c.name for c in db.exec(select(Category)).all()}
    return m, cats


def _count(db: Session, n: int, settings):
    if jobs.used_today(db) + n > settings.daily_rows:
        raise ToolError(f"The daily limit of {settings.daily_rows} rows for AI was reached. Try again tomorrow.")
    jobs.add_used(db, n)


def _statement(db: Session, statement_id) -> Statement:
    st = db.get(Statement, statement_id) if isinstance(statement_id, str) else None
    if st is None: raise ToolError("This statement does not exist.")
    if st.status != "review": raise ToolError("This statement can't be changed now.")
    return st


def tool_list_statements(db, a, s):
    m = Masker()
    exist, friends = sr._ctx(db)
    out = []
    for st in db.exec(select(Statement).where(Statement.status == "review").order_by(Statement.created_date.desc())).all():
        rows = sr._rows(db, st)
        out.append({"id": st.id, "filename": m.mask(st.filename, 80), "rows": len(rows), "needs_attention": sr._counts(rows, exist, friends)["attention"],
                    "filled_by_ai": len(apply.ai_rows(rows))})
    return out


def tool_get_rows(db, a, s):
    st = _statement(db, a.get("statement_id"))
    limit = min(max(int(a.get("limit") or 50), 1), MAX_ROWS) if isinstance(a.get("limit", 50), int) else 50
    offset = max(int(a.get("offset") or 0), 0) if isinstance(a.get("offset", 0), int) else 0
    exist, friends = sr._ctx(db)
    rows = sr._rows(db, st)
    if a.get("only_attention", True):
        # a row with no category needs no attention any more (it is added as Uncategorised), but is still one AI can fill in
        rows = [r for r in rows if sr.matching.attention(r, exist, friends) or "category" in tasks.wants(r, False, lambda fid: False)]
    page = rows[offset:offset + limit]
    _count(db, len(page), s)
    m = Masker()
    out = [{"id": r.id, "date": r.date.isoformat() if r.date else None, "amount": str(r.amount), "direction": r.direction or "unknown", "type": r.type,
            "text": m.mask(r.name or r.raw_name, 160), "original": m.mask(r.raw, 200), "category": r.category, "note": m.mask(r.note, 200),
            "needs": sr.matching.attention(r, exist, friends), "filled": r.filled} for r in page]
    db.commit()
    return {"total": len(rows), "rows": out}


def tool_search_entries(db, a, s):
    q = a.get("query")
    if not isinstance(q, str) or not q.strip(): raise ToolError("query is needed")
    limit = min(max(int(a.get("limit") or 10), 1), MAX_SEARCH) if isinstance(a.get("limit", 10), int) else 10
    like = "%" + "".join(c for c in q.lower() if c.isalnum() or c == " ").strip() + "%"
    rows = db.exec(select(Transaction).where(func.lower(Transaction.name).like(like)).order_by(Transaction.date.desc()).limit(limit)).all()
    _count(db, len(rows), s)
    db.commit()
    m = Masker()
    return [{"kind": "transaction", "id": t.id.hex, "date": t.date.isoformat(), "amount": str(t.amount), "type": t.type,
             "text": m.mask(t.name, 160), "category": t.category} for t in rows]


def tool_list_open_expenses(db, a, s):
    m = Masker()
    friends = {f.id: m.mask(f.name, 60) for f in db.exec(select(Friend)).all() if not f.archived}
    only = a.get("friend_id")
    out = [{"transaction_id": c["tx"], "friend_id": c["friend"], "friend": friends.get(c["friend"], ""), "date": c["date"].isoformat(),
             "text": m.mask(c["name"], 80), "open_cents": c["left"], "open": str(from_cents(c["left"]))}
            for c in tasks.open_costs(db) if c["friend"] in friends and (not only or c["friend"] == only)]
    _count(db, len(out), s)
    db.commit()
    return out


def tool_list_names(db, a, s):
    m = Masker()
    return {"categories": [m.mask(c.name, 60) for c in db.exec(select(Category)).all()],
            "accounts": [m.mask(label(x), 60) for x in db.exec(select(Account)).all()],
            "friends": [{"id": f.id, "name": m.mask(f.name, 60)} for f in db.exec(select(Friend)).all() if not f.archived]}


def tool_fill_rows(db, a, s):
    st = _statement(db, a.get("statement_id"))
    given = a.get("rows")
    if not isinstance(given, list) or len(given) > MAX_FILL: raise ToolError(f"rows must be a list of up to {MAX_FILL}")
    _, cats = _masked_names(db)
    items = {}
    for g in given:
        if not isinstance(g, dict) or not isinstance(g.get("id"), str) or g["id"] in items: continue
        item = {k: g[k] for k in ("name", "note", "reason") if isinstance(g.get(k), str)}
        c = g.get("category")
        if isinstance(c, str): item["category"] = cats.get(c, c)       # the name as list_names showed it, or the real one
        if isinstance(g.get("split"), list):
            parts = {}
            for p in g["split"]:
                if not isinstance(p, dict) or not isinstance(p.get("friend_id"), str) or p["friend_id"] in parts: parts = None; break
                parts[p["friend_id"]] = p.get("cents")
            if parts: item["split"] = parts
        if isinstance(g.get("repays"), list):
            item["repays"] = [{"transaction_id": p.get("transaction_id"), "cents": p.get("cents")} if isinstance(p, dict) else None for p in g["repays"]]
            if None in item["repays"]: del item["repays"]
        items[g["id"]] = item
    _count(db, len(items), s)
    changed, reasons = apply.fill_rows(db, st.id, items)
    if changed:
        rows = sr._rows(db, st)
        sr._refresh(db, st, rows, only=set(changed))
        apply.settle_reasons(rows, reasons)
        for r in rows: db.add(r)
    db.commit()
    return {"filled": len(changed), "rows": changed, "dropped": len(items) - len(changed)}


def tool_suggest_changes(db, a, s):
    kind, tid = a.get("target_kind"), a.get("target_id")
    if kind not in ("transaction", "transfer") or not isinstance(tid, str): raise ToolError("target_kind and target_id are needed")
    try:
        nid = entries.require(db, kind, tid)
    except HTTPException:
        raise ToolError("This entry does not exist.")
    entry = apply._entry(db, kind, nid)
    _, cats = _masked_names(db)
    item = {k: a[k] for k in ("name", "note") if isinstance(a.get(k), str)}
    if isinstance(a.get("category"), str): item["category"] = cats.get(a["category"], a["category"])
    made = []
    fields = apply.suggest_fields(db, kind, entry, item)
    first = apply.save_field_suggestion(db, kind, nid, entry, fields, a.get("reason"))
    if first: made.append(first)
    rk, rid = a.get("related_kind"), a.get("related_id")
    if rk in ("transaction", "transfer") and isinstance(rid, str):
        try:
            other = entries.require(db, rk, rid)
        except HTTPException:
            raise ToolError("The related entry does not exist.")
        if (rk, other) != (kind, nid):
            link = apply.save_link_suggestion(db, kind, nid, rk, other, a.get("reason"))
            if link: made.append(link)
    db.commit()
    return {"saved": len(made)}


HANDLERS = {"list_statements": tool_list_statements, "get_rows": tool_get_rows, "search_entries": tool_search_entries,
            "list_open_expenses": tool_list_open_expenses, "list_names": tool_list_names, "fill_rows": tool_fill_rows,
            "suggest_changes": tool_suggest_changes}


# ---------- the protocol ----------
def _error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def _call(db: Session, params, settings) -> dict:
    name, args = (params or {}).get("name"), (params or {}).get("arguments") or {}
    handler = HANDLERS.get(name)
    if handler is None or not isinstance(args, dict):
        raise KeyError(name)
    try:
        if vault_on(): raise ToolError("Wally is encrypted: AI help is not available.")
        text = json.dumps(handler(db, args, settings), ensure_ascii=False, default=str)
        if len(text) > MAX_TEXT: text = text[:MAX_TEXT] + " …(cut: ask for fewer rows)"
        return {"content": [{"type": "text", "text": text}], "isError": False}
    except ToolError as e:
        db.rollback()
        return {"content": [{"type": "text", "text": str(e)}], "isError": True}


def _handle(db: Session, msg, settings):
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid request")
    rid, method, params = msg.get("id"), msg["method"], msg.get("params")
    if "id" in msg and (isinstance(rid, bool) or not (rid is None or isinstance(rid, (str, int, float)))):
        return _error(None, -32600, "Invalid request")      # an id is a string, a number or null
    if "id" not in msg:          # a notification: no answer
        return None
    if method == "initialize":
        asked = (params or {}).get("protocolVersion") if isinstance(params, dict) else None
        return {"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0], "capabilities": {"tools": {}},
                "serverInfo": {"name": "wally", "version": "1"}, "instructions": "Reads unfinished statements and fills in rows. Nothing can be added, deleted or approved here."}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        try:
            return {"jsonrpc": "2.0", "id": rid, "result": _call(db, params if isinstance(params, dict) else {}, settings)}
        except KeyError:
            return _error(rid, -32602, "Unknown tool")
    return _error(rid, -32601, "Method not found")


@router.get("/mcp")
def mcp_get():
    # No server-to-client stream: the spec lets a server say so. While MCP is off the address does not exist at all.
    if not ai_settings.load().mcp_enabled:
        raise HTTPException(status_code=404, detail="Not found.")
    raise HTTPException(status_code=405, detail="Use POST.", headers={"Allow": "POST"})


@router.post("/mcp")
async def mcp_post(request: Request, authorization: Annotated[str | None, Header()] = None):
    s = ai_settings.load()
    if not s.mcp_enabled:
        raise HTTPException(status_code=404, detail="Not found.")
    given = (authorization or "")[7:] if (authorization or "").lower().startswith("bearer ") else ""
    if not ai_settings.tokens_match(given, s.mcp_token):
        raise HTTPException(status_code=401, detail="The token was refused.", headers={"WWW-Authenticate": "Bearer"})
    # A page in a browser must not be able to reach this (DNS rebinding): a request from a page names another origin
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc != request.headers.get("host", ""):
        raise HTTPException(status_code=403, detail="Not allowed from a web page.")
    try:
        body = json.loads(await request.body())
    except ValueError:
        return JSONResponse(_error(None, -32700, "Parse error"), status_code=400)
    from ..database import engine
    def run():
        with Session(engine) as db:
            if isinstance(body, list):
                out = [r for r in (_handle(db, m, s) for m in body[:20]) if r is not None]
                return out or None
            return _handle(db, body, s)
    from starlette.concurrency import run_in_threadpool
    out = await run_in_threadpool(run)
    return Response(status_code=202) if out is None else JSONResponse(out)
