"""State Bank of India online statement, spreadsheet export.

Details sit above the table as `Label : value` cells (`Account Number : ...`, `Statement From : d-m-y to d-m-y`).
The table has Date, Details, Ref No/Cheque No, Debit, Credit and Balance. After it comes `Statement Summary` with
Brought Forward, Dr Count, Cr Count, Total Debits, Total Credits and Closing Balance, where the two balances end in
CR or DR. The summary gives an opening and closing balance, a count of debits and credits and two totals, so the
whole statement can be checked. The columns are found by their headings, not by their positions.
The layout is recognised by its headings only: the sheet does not print the name of the bank.
"""
import re
from decimal import Decimal

from ...contract import ParsedStatement, Row, Unread
from ... import normalize as nz

ID = "sbi_xlsx"
LABEL = "State Bank of India (spreadsheet statement)"
VERSION = "1"
KINDS = ("xlsx", "xls", "csv")

_COLS = {"date": "date", "details": "details", "refnochequeno": "ref", "debit": "debit", "credit": "credit",
         "balance": "balance"}
_SUMMARY = {"broughtforward": "opening", "drcount": "dr_count", "crcount": "cr_count", "totaldebits": "debits",
            "totalcredits": "credits", "closingbalance": "closing"}
_ACCOUNT = re.compile(r"(?i)^\s*account\s*number\s*:\s*(\d{6,20})\s*$")


def _key(cell) -> str:
    return re.sub(r"[^a-z]", "", str(cell).lower().replace("(₹)", ""))


def _find(grid, names: dict):
    """`(row index, {role: column})` of the first row that holds every heading in `names`."""
    for i, row in enumerate(grid[:400]):
        cols = {}
        for j, c in enumerate(row):
            k = _key(c)
            if k in names:
                cols.setdefault(names[k], j)
        if len(cols) == len(names):
            return i, cols
    return None


def matches(doc) -> float:
    if doc.kind not in KINDS or not doc.grid:
        return 0.0
    if _find(doc.grid, _COLS) is None or _find(doc.grid, _SUMMARY) is None:
        return 0.0
    return 0.9 if any(re.match(r"(?i)^\s*statement\s+summary\b", c) for r in doc.grid for c in r[:1]) else 0.6


def _cell(row, j) -> str:
    return str(row[j]).strip() if j is not None and j < len(row) else ""


def _signed(text):
    """A balance with CR/DR after the number: positive for CR, negative for DR. None if the suffix is missing."""
    got = nz.parse_amount_ex(text)
    return got[0] if got and got[1] in ("cr", "dr") else None


def parse(doc) -> ParsedStatement:
    grid = doc.grid
    found = _find(grid, _COLS)
    if found is None:
        raise ValueError("no table")
    head, cols = found
    summary = _find(grid, _SUMMARY)
    top = " ".join(c for row in grid[:head] for c in row)
    period = nz.find_period(top)
    last4 = ""
    for row in grid[:head]:
        for c in row:
            if m := _ACCOUNT.match(c):
                last4 = m[1][-4:]
    account = f"SBI {last4}" if last4 else ""
    end = len(grid)
    for i in range(head + 1, len(grid)):
        if re.match(r"(?i)^\s*statement\s+summary\b", " ".join(grid[i][:1])):
            end = i
            break
    body = [(i, [str(c).strip() for c in grid[i]]) for i in range(head + 1, end) if any(str(c).strip() for c in grid[i])]
    order, ambiguous = nz.detect_date_order([_cell(c, cols["date"]) for _, c in body], period)
    rows: list[Row] = []
    unread: list[Unread] = []
    warnings: list[str] = []
    for i, cells in body:
        text = " | ".join(c for c in cells if c)
        day = nz.parse_date(_cell(cells, cols["date"]), order)
        details = _cell(cells, cols["details"])
        dr, cr = _cell(cells, cols["debit"]), _cell(cells, cols["credit"])
        dr, cr = ("" if nz.is_placeholder(dr) else dr), ("" if nz.is_placeholder(cr) else cr)
        got = nz.parse_amount_ex(dr or cr) if bool(dr) != bool(cr) else None
        bal_text = _cell(cells, cols["balance"])
        bal = nz.parse_amount_ex(bal_text) if bal_text else None
        used = set(cols.values())
        if (day is None or not details or got is None or got[1] or got[0] <= 0 or (bal_text and bal is None)
                or any(c for j, c in enumerate(cells) if c and j not in used)):
            unread.append(Unread(text=text, position=i, reason="The date, details, amount or balance of this line could not be read."))
            continue
        rows.append(Row(date=day, name=nz.clean_name(details), raw=text, amount=got[0], direction="out" if dr else "in",
                        direction_source="columns", balance=bal[0] if bal else None, position=i, account=account,
                        refs=nz.extract_refs(details, _cell(cells, cols["ref"]))))
    # Nothing after the summary values may be a payment: a dated or amount line there (another sheet, a second
    # table) is reported, never dropped, and the balance check cannot pass over it.
    tail = (summary[0] + 2) if summary else (end + 1)
    for i in range(min(tail, len(grid)), len(grid)):
        cells = [str(c).strip() for c in grid[i]]
        if any(re.search(r"\d", c) or nz.parse_date(c) for c in cells if c):
            unread.append(Unread(text=" | ".join(c for c in cells if c), position=i,
                                 reason="This line comes after the summary and was not read as a payment."))
    opening = closing = None
    if summary and summary[0] + 1 < len(grid):
        s_row, s_cols = summary
        vals = [str(c).strip() for c in grid[s_row + 1]]
        opening, closing = _signed(_cell(vals, s_cols["opening"])), _signed(_cell(vals, s_cols["closing"]))
        counts = [nz.parse_amount(_cell(vals, s_cols[k])) for k in ("dr_count", "cr_count")]
        totals = [nz.parse_amount(_cell(vals, s_cols[k])) for k in ("debits", "credits")]
        if opening is None or closing is None or None in counts or None in totals:
            warnings.append("The summary at the end of the sheet could not be read, so the totals were not compared.")
        else:
            outs, ins = [r for r in rows if r.direction == "out"], [r for r in rows if r.direction == "in"]
            if (Decimal(len(outs)), Decimal(len(ins))) != (counts[0], counts[1]) or \
                    (sum((r.amount for r in outs), Decimal(0)), sum((r.amount for r in ins), Decimal(0))) != (totals[0], totals[1]):
                warnings.append("The counts or totals printed in the file do not match the lines read.")
    if ambiguous:
        warnings.append("The dates could be read day first or month first.")
    return ParsedStatement(source=LABEL, account_hint=last4, period_from=period[0], period_to=period[1],
                           opening=opening, closing=closing, warnings=warnings, rows=rows, unread=unread,
                           date_order=order, date_order_ambiguous=ambiguous)
