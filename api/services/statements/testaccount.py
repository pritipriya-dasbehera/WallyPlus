"""Test helper: is every line of the grid accounted for, line by line?

The generic reader marks every line of the grid it used (a row, part of a row, an opening or closing line, a total, a
zero row, a heading, text above the table). A line nobody used that holds a digit must be in `unread` (by position) or
in the count of the warning "N lines with figures but no date, amount or description were not used". `verify` checks exactly that and
that each mark is true: a row mark has a row, a part mark has its text in a row's `raw`, a total or zero mark is in the
counted warning. `SEEN` collects every (data, result) pair that the layout tests read, so one test can check them all.
"""
import re

from . import reader
from .contract import ParsedStatement
from .parsers import generic

SEEN: list[tuple[bytes, object]] = []


def record(data, result):
    if isinstance(data, (bytes, bytearray)) and isinstance(result, ParsedStatement):
        SEEN.append((bytes(data), result))
    return result


def _counted(ps, text):
    for w in ps.warnings:
        m = re.match(r"(\d+) " + text, w)
        if m:
            return int(m.group(1))
    return 0


def _table_at(tables, i):
    """The columns of the table that line i belongs to (the last header at or before it), or {}."""
    found = {}
    for h, m in tables:
        if h <= i:
            found = m
    return found


def verify(grid, marks, ps, tables=None) -> list[str]:
    """What is wrong with the accounting of this result: one text per line that is not properly accounted for."""
    from . import normalize as nz
    if tables is None:
        tables = generic._tables(grid, None)[0]
    bad = []
    unread_at = {u.position for u in ps.unread}
    positions = {r.position for r in ps.rows}
    pool = " ".join([r.raw for r in ps.rows] + [x for r in ps.rows for x in r.refs])
    counted = 0
    for i, (row, mark) in enumerate(zip(grid, marks)):
        text = " | ".join(c for c in row if c)
        digit = any(ch.isdigit() for ch in text)
        if mark is None:
            if not digit:
                continue  # text with no digit holds no amount
            if i in unread_at:
                continue
            counted += 1  # must be in the counted warning
        elif mark == generic.ROW:
            if i not in positions:
                bad.append(f"line {i} is marked as a row but no row has it: {text}")
        elif mark == generic.PART:
            if not all(c in pool for c in row if c):
                bad.append(f"line {i} is marked as part of a row but its text is in no row: {text}")
        elif mark in (generic.BALANCE, generic.TOTAL, generic.ZERO, generic.HEADING, generic.ABOVE, generic.FAILED):
            rest = generic._lead_date_rest(row)
            if mark in (generic.HEADING, generic.ABOVE) and rest is not None and re.search(r"\d", rest):
                bad.append(f"line {i} is marked {mark} but starts with a date and has a number after it: {text}")
            if mark == generic.HEADING and any(nz.has_amount_text(c) for c in row):
                bad.append(f"line {i} is marked heading but holds an amount: {text}")
            if mark == generic.ABOVE and any(nz.has_amount_text(c) for c in row) and not any(
                    any(ch.isalpha() for ch in c) for c in row):
                bad.append(f"line {i} is marked above but holds an amount with no label: {text}")
            if mark == generic.ZERO:
                m = _table_at(tables, i)
                skip = {m.get("date"), m.get("balance"), m.get("status"), m.get("currency")}
                for j, c in enumerate(row):
                    if j not in skip and c.strip() and (nz.has_amount_text(c) or j in (m.get(k) for k in ("debit", "credit", "amount"))):
                        v = nz.parse_amount(c)
                        if v is not None and v != 0:
                            bad.append(f"line {i} is marked zero but holds another amount ({c}): {text}")
        else:
            bad.append(f"line {i} has an unknown mark {mark!r}")
        if mark is not None and i in unread_at:
            bad.append(f"line {i} is marked {mark} and also unread")
    if counted != _counted(ps, r"lines with figures but no date, amount or description were not used"):
        bad.append(f"{counted} lines with figures but no description, the warning says "
                   f"{_counted(ps, r"lines with figures but no date, amount or description were not used")}")
    if marks.count(generic.TOTAL) != _counted(ps, r"total lines were skipped"):
        bad.append("the total lines are not counted in a warning")
    if marks.count(generic.ZERO) != _counted(ps, r"rows with no amount \(zero\) were skipped"):
        bad.append("the zero rows are not counted in a warning")
    if marks.count(generic.FAILED) != _counted(ps, r"rows marked failed or declined were left out"):
        bad.append("the failed rows are not counted in a warning")
    return bad


def check(data: bytes, **kw) -> list[str]:
    """Read the file with the generic reader and verify its marks."""
    doc = reader.read(data)
    result, grid, marks = generic.read_marked(doc, **kw)
    if marks is None:
        return []  # a NeedsMapping: no rows were read, nothing is accounted for yet
    return verify(grid, marks, result)
