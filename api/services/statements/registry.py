"""Finds the parser plugins in parsers/ and picks one for a document. There is no list to edit: a folder with
the right attributes is a plugin.

A plugin that cannot be imported is logged and skipped. One that fails while reading, or returns something that is
not a sound ParsedStatement, is replaced by the generic reader, with a warning. The log gets the plugin's folder
name and the error's type, never file contents. Every plugin gets the same unchangeable Document.
"""
import importlib
import logging
import math
import pkgutil
import re
from datetime import date
from decimal import Decimal
from types import ModuleType

from . import parsers
from .contract import (BalanceReport, Document, KINDS, NeedsMapping, ParsedStatement, Row, StatementError, Unread)
from .finish import finish

log = logging.getLogger("wally.statements")

GENERIC = "generic"  # reserved: only the folder with this name may use this ID
THRESHOLD = 0.5      # the least confidence at which a specific plugin is chosen over the generic reader
_REQUIRED = ("ID", "LABEL", "VERSION", "KINDS", "matches", "parse")
_ID = re.compile(r"^[a-z0-9_]{1,60}$")
# Ids that plugins used to have: statements, remembered choices and saved passwords may still name them
ALIASES = {"upi_history_pdf": "bhim_pdf"}
_cache: dict[str, ModuleType] | None = None
_load_failures: list[dict] = []  # plugins that could not be loaded: {"id": folder, "error": type name}
# SystemExit is not an Exception, and a plugin must not be able to stop Wally.
_CONTAINED = (Exception, SystemExit)


def _check_module(mod: ModuleType, folder: str, found: dict) -> None:
    missing = [a for a in _REQUIRED if not hasattr(mod, a)]
    if missing:
        raise AttributeError("missing " + ", ".join(missing))
    if not isinstance(mod.ID, str) or not _ID.match(mod.ID) or mod.ID in found:
        raise ValueError("bad or repeated ID")
    if (mod.ID == GENERIC) != (folder == GENERIC):
        raise ValueError("reserved ID")
    if not isinstance(mod.LABEL, str) or not 1 <= len(mod.LABEL) <= 80 or not mod.LABEL.isprintable() \
            or mod.LABEL != mod.LABEL.strip():
        raise ValueError("bad LABEL")
    if not isinstance(mod.VERSION, (str, int)) or isinstance(mod.VERSION, bool) \
            or not re.match(r"^[A-Za-z0-9._-]{1,20}$", str(mod.VERSION)):
        raise ValueError("bad VERSION")
    if not isinstance(mod.KINDS, (tuple, list)) or not mod.KINDS or not set(mod.KINDS) <= set(KINDS):
        raise ValueError("bad KINDS")
    if not callable(mod.matches) or not callable(mod.parse):
        raise ValueError("not callable")


def discover(refresh: bool = False) -> dict[str, ModuleType]:
    """Plugin ID to module, for every folder under parsers/ that loads and has the required attributes."""
    global _cache
    if _cache is not None and not refresh:
        return _cache
    found: dict[str, ModuleType] = {}
    _load_failures.clear()
    for info in pkgutil.iter_modules(parsers.__path__):
        if not info.ispkg:
            continue
        try:
            mod = importlib.import_module(f"{parsers.__name__}.{info.name}")
            _check_module(mod, info.name, found)
        except _CONTAINED as e:
            log.warning("Statement parser %r was skipped: %s", info.name, type(e).__name__)
            _load_failures.append({"id": info.name, "error": type(e).__name__})
            continue
        found[mod.ID] = mod
    _cache = found
    return found


def list_parsers() -> list[dict]:
    return [{"id": m.ID, "label": m.LABEL, "version": str(m.VERSION), "kinds": list(m.KINDS)}
            for m in sorted(discover().values(), key=lambda m: (m.ID != GENERIC, m.LABEL.lower()))]


def _score(mod, doc: Document) -> float:
    try:
        s = float(mod.matches(doc))
    except _CONTAINED as e:
        log.warning("Statement parser %r failed to match: %s", mod.ID, type(e).__name__)
        return 0.0
    return min(1.0, max(0.0, s)) if math.isfinite(s) else 0.0  # NaN and infinity count as no match


def pick(doc: Document, parser_id: str | None = None) -> ModuleType:
    """The plugin to use: the one asked for, else the most confident above THRESHOLD, else the generic reader."""
    plugins = discover()
    if parser_id:
        mod = plugins.get(ALIASES.get(parser_id, parser_id))
        if mod is None or doc.kind not in mod.KINDS:
            raise StatementError("unsupported", "That parser cannot read this file.")
        return mod
    best, best_score = plugins[GENERIC], THRESHOLD
    for mod in plugins.values():
        if mod.ID == GENERIC or doc.kind not in mod.KINDS:
            continue
        s = _score(mod, doc)
        if s > best_score or (s == best_score and best.ID != GENERIC and str(mod.VERSION) > str(best.VERSION)):
            best, best_score = mod, s
    return best


def _text(v, limit=5000) -> bool:
    return isinstance(v, str) and len(v) <= limit


def _amount(v) -> bool:
    return isinstance(v, Decimal) and v.is_finite()


def validate(ps) -> ParsedStatement:
    """Raise unless a plugin's result is a sound ParsedStatement. Wrong types would fail much later otherwise."""
    if not isinstance(ps, ParsedStatement):
        raise TypeError("not a ParsedStatement")
    if not isinstance(ps.rows, list) or not isinstance(ps.warnings, list) or not isinstance(ps.unread, list):
        raise TypeError("rows, warnings and unread must be lists")
    if not all(_text(w) for w in ps.warnings) or not _text(ps.source, 200) or not _text(ps.account_hint, 20):
        raise TypeError("bad text")
    for v in (ps.opening, ps.closing):
        if v is not None and not _amount(v):
            raise TypeError("bad balance")
    for v in (ps.period_from, ps.period_to):
        if v is not None and not isinstance(v, date):
            raise TypeError("bad period")
    for r in ps.rows:
        if not isinstance(r, Row) or not isinstance(r.date, date) or not _amount(r.amount) or r.amount < 0 \
                or r.direction not in ("in", "out", "") or not (r.balance is None or _amount(r.balance)) \
                or not _text(r.name) or not _text(r.raw) or not isinstance(r.refs, list) \
                or not all(_text(x, 100) for x in r.refs) or not isinstance(r.position, int) \
                or not _text(r.account, 100):
            raise TypeError("bad row")
    for u in ps.unread:
        if not isinstance(u, Unread) or not _text(u.text) or not _text(u.reason):
            raise TypeError("bad unread line")
    ps.balance = BalanceReport()
    ps.needs_direction = False
    return ps


def parse(doc: Document, parser_id: str | None = None, mapping: dict | None = None, unmarked: str | None = None,
          date_order: str | None = None, account_kind: str | None = None):
    """A finished ParsedStatement with `parser` and `parser_version` set, or a NeedsMapping from the generic reader.
    A saved mapping always goes to the generic reader."""
    generic = discover().get(GENERIC)
    if generic is None:
        raise StatementError("unsupported", "The generic reader is not available.")
    mod = generic if mapping is not None else pick(doc, parser_id)
    warning, result = None, None
    failures = list(_load_failures)
    if mod.ID != GENERIC:
        try:
            result = finish(validate(mod.parse(doc)), unmarked, account_kind)
        except _CONTAINED as e:
            log.warning("Statement parser %r failed: %s", mod.ID, type(e).__name__)
            failures.append({"id": mod.ID, "error": type(e).__name__})
            warning = f"The {mod.LABEL} parser failed on this file, so the generic reader was used."
            mod, result = generic, None
    if result is None:
        result = generic.parse(doc, mapping, date_order)
        if isinstance(result, NeedsMapping):
            return result
        result = finish(result, unmarked, account_kind)
    result.plugin_failures = failures
    result.parser, result.parser_version = mod.ID, str(mod.VERSION)
    result.warnings = list(doc.warnings) + result.warnings
    if warning:
        result.warnings.insert(0, warning)
    return result
