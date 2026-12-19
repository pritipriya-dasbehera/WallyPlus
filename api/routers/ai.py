"""Optional AI help (stage 5). Off unless the server's environment sets it up (services/ai/settings.py): then no endpoint here does
anything, no button is shown and nothing is sent anywhere. Keys and tokens are never saved, logged or answered.

The scratch pad is filled in directly, with marks (`filled` is `ai`); everything else is only a suggestion the person accepts.
An encrypted household has none of this (main.py answers 409)."""
import asyncio
import hashlib
import logging
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel
from sqlmodel import Session, select

from .. import database
from ..database import get_session
from ..models.ai import Suggestion
from ..models.app import AppConfig
from ..models.people import Person
from ..models.statements import Statement
from ..services import entries
from ..services.ai import apply, jobs, tasks
from ..services.ai import settings as ai_settings
from ..services.ai.errors import AIError
from ..services.ai.helper import POLL_WAIT, QUEUE
from ..util import utcnow
from .auth import Actor, check_login, flag, vault_on
from . import statements as sr

log = logging.getLogger("wally.ai")
router = APIRouter(tags=["AI"], dependencies=[Depends(check_login)])
CONSENT_KEY = "AI_CONSENT"


def _fail(status: int, code: str, message: str, **extra):
    raise HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


# ---------- who may use it ----------
def allowed(db: Session, actor: Actor, s: ai_settings.Settings) -> bool:
    if not s.enabled: return False
    if actor.via == "key": return False        # an API key is for the money endpoints; AI help is for a person in the app
    if s.provider != "claude-code": return True
    # It runs on one person's Claude plan: only named people, and only when sign-in makes "who" something that can be trusted
    if not flag(db, "LOGIN_PAGE") or actor.via != "session" or actor.person_id is None: return False
    person = db.get(Person, actor.person_id)
    return bool(person and s.allows(person.name))


def gate(db: Session, actor: Actor, need_on: bool = True) -> ai_settings.Settings:
    """`need_on=False` is for what is already saved (suggestions): it can be listed and dismissed while AI is off, because open ones
    block encrypting the household."""
    s = ai_settings.load()
    if vault_on():
        _fail(409, "off", "Wally is encrypted: AI help is not available.")
    if need_on and not s.enabled:
        _fail(409, "off", "AI help is off.", problems=list(s.problems))
    if actor.via == "key" or (need_on and not allowed(db, actor, s)):
        _fail(403, "not_allowed", "You are not allowed to use AI help here.")
    return s


def destination(s: ai_settings.Settings) -> str:
    """Where the text goes, in words, without any address credentials or path."""
    if s.provider == "claude-code": return "Claude Code on this server, signed in with your own Claude account"
    if s.provider == "anthropic": return "api.anthropic.com (the Claude API)"
    host = urlsplit(s.url).hostname or ""
    return host or "the service set in WALLY_AI_URL"


def consent_value(s: ai_settings.Settings) -> str:
    host = urlsplit(s.url).hostname or "" if s.provider == "openai" else ""
    return hashlib.sha256(f"{s.provider}|{host}|{s.model}".encode()).hexdigest()[:24]


def consented(db: Session, s: ai_settings.Settings) -> bool:
    row = db.get(AppConfig, CONSENT_KEY)
    return bool(row and row.value == consent_value(s))


def _need_consent(db: Session, s: ai_settings.Settings):
    if not consented(db, s):
        _fail(409, "consent", "Look at what will be sent first.")


def _job_out():
    job = jobs.MANAGER.current()
    return job.snapshot() if job else {"state": "none"}


# ---------- status, test, what is sent ----------
@router.get("/ai/status")
def status(db: Annotated[Session, Depends(get_session)], actor: Actor = Depends(check_login)):
    s = ai_settings.load()
    off = vault_on()
    return {**s.public(), "enabled": s.enabled and not off, "allowed": (not off) and allowed(db, actor, s),
            "needs_consent": s.enabled and not consented(db, s), "used_today": jobs.used_today(db),
            "helper_running": QUEUE.running() if s.provider == "claude-code" else None,
            "job": _job_out() if (not off) and allowed(db, actor, s) else {"state": "none"},
            "destination": destination(s) if s.enabled else ""}


@router.post("/ai/test")
def test_connection(db: Annotated[Session, Depends(get_session)], actor: Actor = Depends(check_login)):
    """A fixed tiny request that holds no household data."""
    s = gate(db, actor)
    try:
        jobs.provider_for(s).ping()
    except AIError as e:
        return {"ok": False, "code": e.code, "message": e.message}
    except Exception:
        return {"ok": False, "code": "failed", "message": "The test failed."}
    return {"ok": True}


@router.get("/ai/preview")
def preview(db: Annotated[Session, Depends(get_session)], actor: Actor = Depends(check_login)):
    """An example of exactly what is sent, made from invented rows, and where it goes."""
    s = gate(db, actor)
    return {"destination": destination(s), "provider": s.provider, "model": s.model, "consented": consented(db, s),
            "daily_rows": s.daily_rows, **tasks.example(db)}


@router.post("/ai/consent")
def consent(db: Annotated[Session, Depends(get_session)], actor: Actor = Depends(check_login)):
    s = gate(db, actor)
    row = db.get(AppConfig, CONSENT_KEY) or AppConfig(key=CONSENT_KEY, value="")
    row.value = consent_value(s)
    db.add(row)
    db.commit()
    return {"ok": True}


# ---------- the job ----------
@router.get("/ai/job")
def job_state(db: Annotated[Session, Depends(get_session)], actor: Actor = Depends(check_login)):
    gate(db, actor)
    return _job_out()


@router.post("/ai/job/cancel")
def cancel_job(db: Annotated[Session, Depends(get_session)], actor: Actor = Depends(check_login)):
    gate(db, actor)
    return {"ok": jobs.MANAGER.cancel(), "job": _job_out()}


def _start(job: jobs.Job, target, *args):
    try:
        return jobs.MANAGER.start(job, target, *args).snapshot()
    except jobs.Busy:
        _fail(409, "busy", "AI is working on something else. Wait for it or cancel it.")


class FillBody(BaseModel):
    ids: list[str] | None = None     # rows to work on; without it, the rows that need attention


@router.post("/statements/{statement_id}/ai")
def fill_statement(statement_id: str, body: FillBody, db: Annotated[Session, Depends(get_session)], actor: Actor = Depends(check_login)):
    s = gate(db, actor)
    _need_consent(db, s)
    st = sr._get(db, statement_id)
    if st.status != "review":
        raise HTTPException(status_code=409, detail="This statement can't be changed now.")
    if jobs.used_today(db) >= s.daily_rows:
        _fail(429, "rate_limit", f"The daily limit of {s.daily_rows} rows for AI was reached. Try again tomorrow.")
    rows = sr._rows(db, st)
    ctx = apply.make_ctx(db, rows)
    with_costs = {f for (_, f) in ctx.costs}
    chosen = tasks.select_rows(rows, set(body.ids) if body.ids is not None else None, bool(ctx.friends), lambda fid: fid in with_costs)
    if not chosen:
        return {"state": "none", "total": 0}
    job = jobs.Job("fill", actor.person_id, len(chosen), st.id)
    return _start(job, jobs.run_fill, s, st.id, [r.id for r in chosen])


class IdsBody(BaseModel):
    ids: list[str] | None = None


def _ai_change(statement_id: str, body: IdsBody, db: Session, fn):
    st = sr._get(db, statement_id)
    if st.status != "review":
        raise HTTPException(status_code=409, detail="This statement can't be changed now.")
    rows = sr._rows(db, st)
    mine = [r for r in apply.ai_rows(rows) if body.ids is None or r.id in set(body.ids)]
    done = [r for r in mine if fn(r)]
    for r in done:
        db.add(r)
    sr._refresh(db, st, rows, only={r.id for r in done})
    db.commit()
    return {**sr._full(db, st), "changed": len(done)}


@router.post("/statements/{statement_id}/ai/undo")
def undo_ai(statement_id: str, body: IdsBody, db: Annotated[Session, Depends(get_session)]):
    """Take back what AI filled in: the rows named, or all of them. What the person typed is not touched."""
    return _ai_change(statement_id, body, db, apply.undo_row)


@router.post("/statements/{statement_id}/ai/accept")
def accept_ai(statement_id: str, body: IdsBody, db: Annotated[Session, Depends(get_session)]):
    """Keep what AI filled in: the values become the person's own."""
    return _ai_change(statement_id, body, db, apply.accept_row)


# ---------- suggestions for entries that exist ----------
class SuggestBody(BaseModel):
    what: Literal["details", "related"]
    target_kind: Literal["transaction", "transfer"]
    target_id: str


@router.post("/ai/suggest")
def suggest(body: SuggestBody, db: Annotated[Session, Depends(get_session)], actor: Actor = Depends(check_login)):
    s = gate(db, actor)
    _need_consent(db, s)
    nid = entries.require(db, body.target_kind, body.target_id)
    if jobs.used_today(db) >= s.daily_rows:
        _fail(429, "rate_limit", f"The daily limit of {s.daily_rows} rows for AI was reached. Try again tomorrow.")
    job = jobs.Job("suggest", actor.person_id, 1)
    return _start(job, jobs.run_suggest, s, body.what, body.target_kind, nid)


KEEP_DAYS = 30


def _out(db: Session, s: Suggestion, state: str) -> dict:
    return {"id": s.id, "target_kind": s.target_kind, "target_id": s.target_id, "changes": s.changes, "reason": s.reason, "status": state,
            "created_date": s.created_date}


@router.get("/ai/suggestions")
def list_suggestions(db: Annotated[Session, Depends(get_session)], target_kind: str | None = None, target_id: str | None = None, actor: Actor = Depends(check_login)):
    gate(db, actor, need_on=False)
    live = entries.live_targets(db)
    out, now = [], utcnow()
    for s in db.exec(select(Suggestion).order_by(Suggestion.created_date.desc())).all():
        state = apply.state_of(db, s, live)
        aware = s.created_date if s.created_date.tzinfo else s.created_date.replace(tzinfo=now.tzinfo)
        # Answered ones and ones of a deleted entry are removed after 30 days (a deleted entry's come back with Undo until then)
        if (now - aware).days > KEEP_DAYS and state in ("missing", "accepted", "dismissed", "stale"):
            db.delete(s)
            continue
        if state == "missing": continue
        if target_kind and (s.target_kind != target_kind or s.target_id != entries.norm_id(target_id or "")): continue
        out.append(_out(db, s, state))
    db.commit()
    return out


class SuggestionStatus(BaseModel):
    status: Literal["open", "accepted", "dismissed"]


@router.put("/ai/suggestions/{suggestion_id}")
def set_suggestion(suggestion_id: str, body: SuggestionStatus, db: Annotated[Session, Depends(get_session)], actor: Actor = Depends(check_login)):
    gate(db, actor, need_on=False)
    s = db.get(Suggestion, suggestion_id)
    if not s:
        raise HTTPException(status_code=404, detail="This suggestion does not exist.")
    s.status = body.status
    db.add(s)
    db.commit()
    return _out(db, s, apply.state_of(db, s, entries.live_targets(db)))


# ---------- the helper (Claude Code on the server) ----------
helper = APIRouter(tags=["AI"])      # no sign-in: the helper proves itself with the shared token


def _helper_auth(authorization: str | None):
    s = ai_settings.load()
    if not (s.enabled and s.provider == "claude-code"):
        raise HTTPException(status_code=404, detail="Not found.")
    given = (authorization or "")[7:] if (authorization or "").lower().startswith("bearer ") else ""
    if not ai_settings.tokens_match(given, s.helper_token):
        raise HTTPException(status_code=401, detail="The helper token was refused.")


@helper.get("/ai/helper/next")
async def helper_next(authorization: Annotated[str | None, Header()] = None):
    """The next job, waiting up to 25 seconds for one (204: none). The helper asks, so nothing has to connect to it."""
    _helper_auth(authorization)
    loop = asyncio.get_running_loop()
    end = loop.time() + POLL_WAIT
    while True:
        job = QUEUE.take()
        if job is not None:
            return {"id": job.id, "prompt": job.prompt, "schema": job.schema, "timeout": job.timeout}
        if loop.time() >= end:
            return Response(status_code=204)
        await asyncio.sleep(0.3)


@helper.get("/ai/helper/{job_id}")
def helper_job(job_id: str, authorization: Annotated[str | None, Header()] = None):
    _helper_auth(authorization)
    job = QUEUE.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown job.")
    return {"cancelled": job.cancelled}


class HelperResult(BaseModel):
    ok: bool
    output: dict | None = None
    error: str | None = None


@helper.post("/ai/helper/{job_id}/result")
def helper_result(job_id: str, body: HelperResult, authorization: Annotated[str | None, Header()] = None):
    _helper_auth(authorization)
    stored = QUEUE.finish(job_id, body.ok, body.output, body.error)
    if stored is None:
        raise HTTPException(status_code=404, detail="Unknown job.")
    return {"ok": True}      # a repeated delivery is answered the same way and stored once
