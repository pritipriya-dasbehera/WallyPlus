"""The types shared by the reader, the parser plugins and the checks.

A plugin imports only this module and normalize.py. It never imports another plugin, the database or a router.
"""
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

# Limits from the plan: an unreadable or oversized file gets a plain 4xx message, never a 500.
MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 300
MAX_ROWS = 20_000
MAX_COLS = 100            # a statement table is never wider than this
MAX_CELL = 2_000          # characters in one cell
MAX_SCAN_ROWS = 200_000   # spreadsheet rows looked at, empty ones included (a distant cell must not hang us)
MAX_SHEETS = 50
MAX_CHARS = 3_000_000     # characters on all the pages of a PDF
MAX_WRAPPED = 20          # lines of one wrapped narration
MAX_ANSWER = 40 * 1024 * 1024  # bytes of the child's answer
MAX_PARALLEL = 2          # files read at the same time
PARALLEL_WAIT = 20        # seconds a file waits for its turn
ACCOUNT_KINDS = ("bank", "cash", "card", "wallet")

# Files are read in a child process with these limits, set in this one place.
WORKER_SECONDS = 60
WORKER_MEMORY = 1 << 30   # about 1 GB of address space

KINDS = ("pdf", "csv", "xlsx", "xls", "html")

# Codes the API turns into answers. The message is for people and never holds file contents or a password.
CODES = ("password_needed", "password_wrong", "no_text", "unsupported", "too_large", "too_complex")


class StatementError(Exception):
    """The one error type. `code` is one of CODES."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


@dataclass(frozen=True)
class Word:
    """A word on a PDF page. y grows downward, so `top` is the distance from the page's top edge."""
    x0: float
    x1: float
    top: float
    bottom: float
    text: str


@dataclass(frozen=True)
class Document:
    """What the reader found, and it cannot be changed, so one plugin cannot alter what the next one reads.
    A PDF has `pages` (each a tuple of lines, each a tuple of words, left to right); every other type has
    `grid`, a tuple of rows of cell text. `warnings` are notes from the reader, passed on to the result."""
    kind: str
    pages: tuple = ()
    grid: tuple = ()
    warnings: tuple = ()

    def __post_init__(self):
        # Lists given by a caller become tuples all the way down.
        object.__setattr__(self, "pages", tuple(tuple(tuple(line) for line in page) for page in self.pages))
        object.__setattr__(self, "grid", tuple(tuple(row) for row in self.grid))
        object.__setattr__(self, "warnings", tuple(self.warnings))

    def lines(self) -> list[str]:
        """The text, one string per line (cells joined with two spaces for a grid)."""
        if self.kind == "pdf":
            return [" ".join(w.text for w in line) for page in self.pages for line in page]
        return ["  ".join(c for c in row if c) for row in self.grid]

    @property
    def text(self) -> str:
        return "\n".join(self.lines())


def _d(v):
    return None if v is None else v.isoformat()


def _s(v):
    return None if v is None else str(v)


@dataclass
class Row:
    date: date
    name: str                 # cleaned payee name
    raw: str                  # original text, always kept
    amount: Decimal           # always positive
    direction: str = ""       # "in" or "out" from the account's point of view, or "" when the file does not prove it
    balance: Decimal | None = None
    refs: list[str] = field(default_factory=list)
    direction_source: str = ""  # columns, mark, column, text, balance, user or conflict: why `direction` was set
    sign: str = ""            # "neg" for a minus or brackets, "pos" for a plus: only says "opposite of the unmarked rows"
    position: int = 0         # where it came from: the row of the grid (for a PDF, the line in reading order)
    account: str = ""         # for a file with payments from several accounts: which one (short text, optional)

    def as_dict(self) -> dict:
        return {"date": self.date.isoformat(), "name": self.name, "raw": self.raw, "amount": str(self.amount),
                "direction": self.direction, "balance": _s(self.balance), "refs": list(self.refs),
                "direction_source": self.direction_source, "sign": self.sign, "position": self.position,
                "account": self.account}

    @classmethod
    def from_dict(cls, d: dict) -> "Row":
        return cls(date=date.fromisoformat(d["date"]), name=d["name"], raw=d["raw"], amount=Decimal(d["amount"]),
                   direction=d["direction"], balance=None if d["balance"] is None else Decimal(d["balance"]),
                   refs=list(d["refs"]), direction_source=d["direction_source"], sign=d["sign"], position=d["position"],
                   account=d.get("account", ""))


@dataclass
class Unread:
    """A line that looks like a transaction but could not be read. The app shows these to the user."""
    text: str                 # the original text of the line
    position: int             # the row of the grid it came from
    reason: str               # plain words
    page: int | None = None   # for a PDF, the page (from 1)

    def as_dict(self) -> dict:
        return {"text": self.text, "position": self.position, "reason": self.reason, "page": self.page}


@dataclass
class BalanceReport:
    """Result of check.check_balances. `breaks` are indexes into the rows, in file order.
    `ok` needs every row verified and nothing unread; `not_checked` is never a pass."""
    status: str = "not_checked"   # "ok", "broken" or "not_checked"
    order: str = "unknown"        # "oldest_first", "newest_first" or "unknown"
    verified: int = 0             # rows whose amount and direction the balances confirm
    total: int = 0
    breaks: list[int] = field(default_factory=list)
    opening_ok: bool | None = None
    closing_ok: bool | None = None
    rest_ok: bool = False         # no opening balance is printed, but everything after the first row adds up
    card_fit: bool = False        # without the account kind: the balances fit only if this is a card (not a pass)
    convention: str = ""          # "bank" (balance rises with money in) or "card" (it rises with money out), or ""

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def as_dict(self) -> dict:
        return {"status": self.status, "order": self.order, "verified": self.verified, "total": self.total,
                "breaks": list(self.breaks), "opening_ok": self.opening_ok, "closing_ok": self.closing_ok,
                "rest_ok": self.rest_ok, "convention": self.convention, "card_fit": self.card_fit}


@dataclass
class ParsedStatement:
    source: str = ""
    account_hint: str = ""        # last 4 digits, or empty
    period_from: date | None = None
    period_to: date | None = None
    opening: Decimal | None = None
    closing: Decimal | None = None
    warnings: list[str] = field(default_factory=list)
    rows: list[Row] = field(default_factory=list)
    unread: list[Unread] = field(default_factory=list)
    needs_direction: bool = False  # some rows have no direction: ask once
    direction_question: str = ""   # "unmarked": what do amounts without a minus mean? "minus": what does a minus mean?
    account_kind: str = ""         # bank, cash, card or wallet, if it was given or the file settled it
    plugin_failures: list = field(default_factory=list)  # [{"id", "error"}]: plugins that failed, for the log
    date_order: str = ""           # how all-numeric dates were read: dmy, mdy or ymd ("" if it did not matter)
    date_order_ambiguous: bool = False  # nothing in the file decided it, so the app should ask
    parser: str = ""              # ID of the plugin that read it, filled in by the registry
    parser_version: str = ""
    balance: BalanceReport = field(default_factory=BalanceReport)

    def as_dict(self) -> dict:
        return {"source": self.source, "account_hint": self.account_hint, "period_from": _d(self.period_from),
                "period_to": _d(self.period_to), "opening": _s(self.opening), "closing": _s(self.closing),
                "warnings": list(self.warnings), "rows": [r.as_dict() for r in self.rows],
                "unread": [u.as_dict() for u in self.unread], "needs_direction": self.needs_direction,
                "direction_question": self.direction_question, "account_kind": self.account_kind,
                "plugin_failures": list(self.plugin_failures),
                "date_order": self.date_order, "date_order_ambiguous": self.date_order_ambiguous,
                "parser": self.parser, "parser_version": self.parser_version, "balance": self.balance.as_dict()}

    @classmethod
    def from_dict(cls, d: dict) -> "ParsedStatement":
        dec = lambda v: None if v is None else Decimal(v)
        day = lambda v: None if v is None else date.fromisoformat(v)
        return cls(source=d["source"], account_hint=d["account_hint"], period_from=day(d["period_from"]),
                   period_to=day(d["period_to"]), opening=dec(d["opening"]), closing=dec(d["closing"]),
                   warnings=list(d["warnings"]), rows=[Row.from_dict(r) for r in d["rows"]],
                   unread=[Unread(**u) for u in d["unread"]], needs_direction=d["needs_direction"],
                   direction_question=d["direction_question"], account_kind=d["account_kind"],
                   plugin_failures=list(d["plugin_failures"]),
                   date_order=d["date_order"], date_order_ambiguous=d["date_order_ambiguous"],
                   parser=d["parser"], parser_version=d["parser_version"], balance=BalanceReport(**d["balance"]))


@dataclass
class NeedsMapping:
    """The generic reader could not find the date, description and amount columns, or found two that fit.
    The user maps them by hand. `header_row` is a guess (or None), `signature` identifies the layout for a
    remembered mapping and `reason` says in plain words why."""
    grid: list[list[str]]
    header_row: int | None = None
    signature: str = ""
    reason: str = ""

    def as_dict(self) -> dict:
        return {"grid": [list(r) for r in self.grid], "header_row": self.header_row, "signature": self.signature,
                "reason": self.reason}

    @classmethod
    def from_dict(cls, d: dict) -> "NeedsMapping":
        return cls(grid=[list(r) for r in d["grid"]], header_row=d["header_row"], signature=d["signature"],
                   reason=d["reason"])
