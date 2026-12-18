"""PNB ONE account statement, spreadsheet export.

The sheet starts with `Account Statement for ... Number <16 digits>`, branch and customer details and a
`Statement Period` line, then a table: Txn No., Txn Date, Description, (an empty column), Branch Name, Cheque No.,
Dr Amount, Cr Amount, Balance. The balance carries `Cr.` or `Dr.` after the number. Debit and credit are separate
columns, which is the proof of direction. The sheet prints no opening or closing balance, so the first row
cannot be checked, but the rest can. Notes and `Generated through PNB ONE` follow the table.
"""
import re

from ...contract import ParsedStatement, Row, Unread
from ... import normalize as nz

ID = "pnb_xlsx"
LABEL = "Punjab National Bank (PNB ONE spreadsheet)"
VERSION = "1"
KINDS = ("xlsx", "xls", "csv")

_WANTED = ("txn no", "txn date", "description", "dr amount", "cr amount", "balance")
_TXN_NO = re.compile(r"^[A-Za-z]\d{5,12}$")
_NOTE = re.compile(r"^(\d{1,2}\.\s|\*{3})")
_NUMBER = re.compile(r"(?i)\bnumber\W{0,3}(\d{6,20})\b")


def _norm(cell) -> str:
    return re.sub(r"[^a-z ]", "", str(cell).lower()).strip()


def _header(grid):
    """`(row index, {name: column})` of the table header, else None."""
    for i, row in enumerate(grid[:60]):
        cols = {}
        for j, cell in enumerate(row):
            n = _norm(cell)
            if n in _WANTED:
                cols.setdefault(n, j)
            elif n in ("cheque no", "branch name"):
                cols.setdefault(n, j)
        if all(w in cols for w in _WANTED):
            return i, cols
    return None


def matches(doc) -> float:
    if doc.kind not in KINDS or not doc.grid:
        return 0.0
    if not _header(doc.grid):
        return 0.0
    first = " ".join(c for row in doc.grid[:3] for c in row)
    return 0.95 if _norm(first).startswith("account statement for") or "PNB ONE" in doc.text else 0.7


def _cell(row, j) -> str:
    return str(row[j]).strip() if j is not None and j < len(row) else ""


def parse(doc) -> ParsedStatement:
    found = _header(doc.grid)
    if found is None:
        raise ValueError("no header")
    head, cols = found
    top = " ".join(c for row in doc.grid[:head] for c in row)
    m = _NUMBER.search(" ".join(doc.grid[0]) if doc.grid else "")
    last4 = m[1][-4:] if m else ""
    account = f"PNB {last4}" if last4 else ""
    period = nz.find_period(top)
    used = set(cols.values())
    entries, unread = [], []
    for i in range(head + 1, len(doc.grid)):
        row = doc.grid[i]
        cells = [str(c).strip() for c in row]
        if not any(cells):
            continue
        if len([c for c in cells if c]) == 1 and _NOTE.match(next(c for c in cells if c)):
            continue
        entries.append((i, cells))
    dates = [_cell(c, cols["txn date"]) for _, c in entries]
    order, ambiguous = nz.detect_date_order(dates, period)
    rows: list[Row] = []
    for i, cells in entries:
        text = " | ".join(c for c in cells if c)
        day = nz.parse_date(_cell(cells, cols["txn date"]), order)
        desc = _cell(cells, cols["description"])
        dr, cr = _cell(cells, cols["dr amount"]), _cell(cells, cols["cr amount"])
        dr = "" if nz.is_placeholder(dr) else dr
        cr = "" if nz.is_placeholder(cr) else cr
        # Text in a column the table does not name (or in the empty column beside the description) cannot be placed.
        extra = [c for j, c in enumerate(cells) if c and j not in used]
        got_dr, got_cr = nz.parse_amount_ex(dr) if dr else None, nz.parse_amount_ex(cr) if cr else None
        amount_cell = got_dr or got_cr
        bal_text = _cell(cells, cols["balance"])
        bal = nz.parse_amount_ex(bal_text) if bal_text else None
        bad = (day is None or not desc or extra or bool(dr) == bool(cr) or amount_cell is None
               or amount_cell[1] or amount_cell[0] <= 0 or (bal_text and (bal is None or bal[1] not in ("cr", "dr"))))
        if bad:
            unread.append(Unread(text=text, position=i, reason="The date, description, amount or balance of this line could not be read."))
            continue
        rows.append(Row(date=day, name=nz.clean_name(desc), raw=text, amount=amount_cell[0], direction="out" if dr else "in",
                        direction_source="columns", balance=bal[0] if bal else None, refs=nz.extract_refs(desc),
                        position=i, account=account))
    warnings = ["The date could be read day first or month first."] if ambiguous else []
    return ParsedStatement(source=LABEL, account_hint=last4, period_from=period[0], period_to=period[1],
                           warnings=warnings, rows=rows, unread=unread, date_order=order, date_order_ambiguous=ambiguous)
