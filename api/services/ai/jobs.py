"""One AI job at a time, run on a thread of its own so that closing the page does not stop it.

A job is only in memory: its state (progress, the error) is what the page polls. Prompts and answers are never kept or logged.
Rows that were filled in stay filled when a job fails, is cancelled or runs into a limit."""
import logging
import threading
import time
import uuid
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from ... import database
from ...models.app import AppConfig
from ...models.statements import Statement, StatementRow
from ...util import today
from . import apply, tasks
from .errors import AIError
from .settings import build_provider

log = logging.getLogger("wally.ai")
USAGE_KEY = "AI_USAGE"


class Busy(Exception):
    pass


class Job:
    def __init__(self, kind: str, person_id, total: int, statement_id: str = ""):
        self.id = uuid.uuid4().hex
        self.kind, self.person_id, self.statement_id = kind, person_id, statement_id
        self.state, self.total, self.done, self.filled = "running", total, 0, 0
        self.error = None            # {"code", "message"}
        self.suggestions: list = []
        self.cancel = threading.Event()
        self.started = time.time()

    def snapshot(self) -> dict:
        return {"id": self.id, "kind": self.kind, "state": self.state, "statement_id": self.statement_id, "total": self.total, "done": self.done,
                "filled": self.filled, "error": self.error, "suggestions": list(self.suggestions), "person_id": self.person_id}


def provider_for(settings):
    """The provider for the settings (the tests replace this with a fake)."""
    return build_provider(settings)


# ---------- the daily limit ----------
def used_today(db: Session) -> int:
    row = db.get(AppConfig, USAGE_KEY)
    day, _, n = (row.value if row else "").partition(":")
    return int(n) if day == today(db).isoformat() and n.isdigit() else 0


def add_used(db: Session, n: int) -> None:
    value = f"{today(db).isoformat()}:{used_today(db) + n}"
    row = db.get(AppConfig, USAGE_KEY)
    if row: row.value = value
    else: row = AppConfig(key=USAGE_KEY, value=value)
    db.add(row)


class Manager:
    def __init__(self):
        self.lock = threading.Lock()
        self.job: Job | None = None
        self.thread: threading.Thread | None = None

    def current(self) -> Job | None:
        return self.job

    def start(self, job: Job, target, *args) -> Job:
        with self.lock:
            if self.job is not None and self.job.state == "running":
                raise Busy()
            self.job = job
            self.thread = threading.Thread(target=self._run, args=(job, target, args), daemon=True)
            self.thread.start()
        return job

    def _run(self, job: Job, target, args):
        try:
            target(job, *args)
            if job.state == "running":
                job.state = "cancelled" if job.cancel.is_set() else "done"
        except AIError as e:
            if job.cancel.is_set(): job.state = "cancelled"
            else: job.state, job.error = "failed", {"code": e.code, "message": e.message}
        except Exception as e:  # never let a job die silently; and say nothing about its contents
            log.warning("AI job failed: %s", type(e).__name__)
            job.state, job.error = "failed", {"code": "failed", "message": "Something went wrong."}

    def cancel(self) -> bool:
        job = self.job
        if job is None or job.state != "running": return False
        job.cancel.set()
        return True

    def join(self, timeout: float = 20) -> None:
        """For tests: wait for the running job to end."""
        t = self.thread
        if t is not None: t.join(timeout)


MANAGER = Manager()


def _provider(job: Job, settings):
    provider = provider_for(settings)
    if hasattr(provider, "should_stop"): provider.should_stop = job.cancel.is_set
    return provider


def _retry(fn):
    """Two writers at once (the page and this job) can make SQLite say busy: once more is enough."""
    try:
        return fn()
    except OperationalError:
        time.sleep(0.5)
        return fn()


# ---------- fill in a statement ----------
def run_fill(job: Job, settings, statement_id: str, row_ids: list):
    from ...routers import statements as sr
    provider = _provider(job, settings)
    for i in range(0, len(row_ids), tasks.BATCH):
        if job.cancel.is_set(): return
        chunk = set(row_ids[i:i + tasks.BATCH])
        with Session(database.engine) as db:
            st = db.get(Statement, statement_id)
            if st is None or st.status != "review":
                raise AIError("failed", "The statement is not open for changes any more.")
            rows = sr._rows(db, st)
            ctx = apply.make_ctx(db, rows)
            with_costs = {f for (_, f) in ctx.costs}
            chosen = [r for r in rows if r.id in chunk and tasks.wants(r, bool(ctx.friends), lambda fid: fid in with_costs)]
            if not chosen:
                job.done += len(chunk)
                continue
            if used_today(db) + len(chosen) > settings.daily_rows:
                raise AIError("rate_limit", f"The daily limit of {settings.daily_rows} rows for AI was reached. Try again tomorrow.")
            add_used(db, len(chosen))
            db.commit()
            batch = tasks.build_batch(db, chosen, rows)
        answer = provider.complete(batch.prompt, batch.schema, batch.loose)
        if job.cancel.is_set(): return          # what was answered meanwhile is dropped; rows filled before stay

        def save():
            with Session(database.engine) as db2:
                st2 = db2.get(Statement, statement_id)
                if st2 is None or st2.status != "review": return []
                changed, reasons = apply.fill_rows(db2, statement_id, apply.resolve(batch, answer))
                if changed:
                    rows2 = sr._rows(db2, st2)
                    sr._refresh(db2, st2, rows2, only=set(changed))
                    apply.settle_reasons(rows2, reasons)
                    for r in rows2: db2.add(r)
                db2.commit()
                return list(changed)
        changed = _retry(save)
        job.filled += len(changed)
        job.done += len(chunk)


# ---------- suggestions for an existing entry ----------
def run_suggest(job: Job, settings, what: str, kind: str, entry_id: str):
    provider = _provider(job, settings)
    with Session(database.engine) as db:
        entry = apply._entry(db, kind, entry_id)
        if entry is None: raise AIError("failed", "This entry does not exist.")
        batch = tasks.build_details(db, kind, entry) if what == "details" else tasks.build_related(db, kind, entry)
        sent = 1 + (len(batch.costs) if what == "related" else 0)
        if what == "related" and not batch.costs:
            return                                  # nothing to compare with: nothing is sent
        if used_today(db) + sent > settings.daily_rows:
            raise AIError("rate_limit", f"The daily limit of {settings.daily_rows} rows for AI was reached. Try again tomorrow.")
        add_used(db, sent)
        db.commit()
    answer = provider.complete(batch.prompt, batch.schema, batch.loose)
    if job.cancel.is_set(): return
    with Session(database.engine) as db:
        entry = apply._entry(db, kind, entry_id)
        if entry is None: return
        made = []
        if what == "details":
            items = apply.resolve(batch, answer)
            item = items.get(entry_id)
            if item is None and len(items) == 1: item = next(iter(items.values()))
            if item is not None:
                fields = apply.suggest_fields(db, kind, entry, item)
                s = apply.save_field_suggestion(db, kind, entry_id, entry, fields, item.get("reason"))
                if s: made.append(s)
        else:
            rel = answer.get("related") if isinstance(answer, dict) else None
            seen = set()
            for p in (rel if isinstance(rel, list) else [])[:apply.MAX_LINKS]:
                target = batch.costs.get(p.get("id")) if isinstance(p, dict) and isinstance(p.get("id"), str) else None
                if target is None or target in seen or target == (kind, entry_id): continue
                seen.add(target)
                s = apply.save_link_suggestion(db, kind, entry_id, target[0], target[1], p.get("reason"))
                if s: made.append(s)
        db.commit()
        job.suggestions = [s.id for s in made]
        job.filled = len(made)
