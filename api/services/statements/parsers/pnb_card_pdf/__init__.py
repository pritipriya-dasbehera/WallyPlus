"""PNB credit card statement, PDF.

Page 1 has the card number, an Account Summary (Previous Balance, Purchases and other charges, Cash Advances,
Payments and Other Credits, Total Amount Due for Month) and a table: Transaction Date, Post Date, Trnx Details,
Amount in Rs. and a `Dr` or `Cr` mark. `Dr` is a charge (money out of the account), `Cr` a payment or refund. The
table ends with `End of Statement`; the pages after it hold terms and fees. Offers are printed to the right of
the table, so only the words up to the Dr/Cr column count. There is no balance column. The summary gives the
opening and closing amount owed, so the check works only when Wally knows this is a card account
(`account_kind="card"`: the amount owed rises with money out).
"""
import re
from decimal import Decimal

from ...contract import ParsedStatement, Row, Unread
from ... import normalize as nz

ID = "pnb_card_pdf"
LABEL = "PNB credit card (PDF statement)"
VERSION = "1"
KINDS = ("pdf",)

_DATE = re.compile(r"^\d{1,2}-[A-Za-z]{3}-\d{4}$")
_MARK = {"dr", "cr"}
_NUM = re.compile(r"^\d[\d,]*(?:\.\d+)?$")
_CARD = re.compile(r"^\d{16}$")
_END = re.compile(r"(?i)^\*+\s*end of statement\s*\*+")


def _lines(doc):
    for pi, page in enumerate(doc.pages, start=1):
        for line in page:
            yield pi, [w.text for w in line], line


def matches(doc) -> float:
    if doc.kind != "pdf" or not doc.pages:
        return 0.0
    text = " ".join(" ".join(w.text for w in line) for line in doc.pages[0])
    need = ("Account Summary", "Previous Balance", "Trnx Details", "Total Amount Due")
    return 0.95 if all(n in text for n in need) else 0.0


_ANY_DATE = re.compile(r"(?<![\d.])(?:\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}|\d{4}-\d{2}-\d{2}|\d{1,2}[-/. ]?[A-Za-z]{3,9}[-/. ,]{0,2}\d{2,4})(?!\d)")
_CHARGE = re.compile(r"(?i)\d[\d,]*(?:\.\d+)?\s*(?:dr|cr)\b")
_HEADER_LINE = "Transaction Date Post Date Trnx Details"
_PAGE = re.compile(r"(?i)^page\s+\d+\s+of\s+\d+\b")


def _suspicious(text: str) -> bool:
    """A line that could be a charge in any form: it has a date, or an amount followed by Dr or Cr."""
    return bool(_ANY_DATE.search(text) or _CHARGE.search(text))


def _row_cut(words: list[str], line, ref):
    """Index of the Dr/Cr word of a payment line (after two dates, details and an amount), else None.
    When several words fit, the one nearest the column of the marks is the mark (`Reversal 250 Cr Shop ... Dr`)."""
    if len(words) < 5 or not (_DATE.match(words[0]) and _DATE.match(words[1])):
        return None
    fits = [j for j in range(3, len(words)) if words[j].lower() in _MARK and _NUM.match(words[j - 1].replace("Rs.", ""))]
    if not fits:
        return None
    return min(fits, key=lambda j: abs(line[j].x0 - ref)) if ref is not None else fits[-1]


def parse(doc) -> ParsedStatement:
    rows: list[Row] = []
    unread: list[Unread] = []
    warnings: list[str] = []
    opening = closing = None
    summary: list[Decimal] = []
    period = (None, None)
    last4 = ""
    mark_x = None       # where the Dr/Cr column is, learned from the table header and then from the rows
    table_seen = False
    state = "top"       # top, table, after
    pos = 0
    pending_summary = False
    collected = []
    for pi, words, line in _lines(doc):
        pos += 1
        text = " ".join(words)
        if not words:
            continue
        if state != "after" and _END.match(text):
            state = "after"
            continue
        cut = _row_cut(words, line, mark_x)
        if state == "after":
            # Terms and fees follow. Only a line that looks like a payment is reported.
            if cut is not None or _suspicious(text):
                unread.append(Unread(text=text, position=pos, page=pi, reason="This line comes after the end of the statement."))
            continue
        if state == "top":
            if not last4:
                for j, w in enumerate(words):
                    if _CARD.match(w) and j >= 1 and words[j - 1] == ":" and any(x.lower() == "card" for x in words[:j]):
                        last4 = w[-4:]
            if "Previous Balance" in text and "Total Amount Due for Month" in text:
                pending_summary = True
                continue
            if pending_summary:
                pending_summary = False
                nums = [w for w in words if _NUM.match(w)]
                if len(nums) == 5 and len(words) == 5:
                    summary = [nz.parse_amount(w) for w in nums]
                continue
            if text.startswith(_HEADER_LINE):
                table_seen = True
                rs = [w.x0 for w in line if w.text == "Rs."]
                mark_x = rs[0] if rs else None
                # A day can be printed in two pieces (`1 0-DEC-2025`), so a space between digits is closed up.
                head = re.sub(r"(?<=\d) (?=\d)", "", " ".join(words[:words.index("Amount")]) if "Amount" in words else text)
                period = nz.find_period(head)
                state = "table"
            continue
        # inside the table
        if text.startswith(_HEADER_LINE) or _PAGE.match(text):
            continue  # the header repeated on a later page, and the page number
        if cut is None:
            # Offers sit to the right of the table, beyond the Dr/Cr column. Anything to the left is reported, and
            # so is anything on the right that has a date or an amount followed by Dr or Cr.
            limit = (mark_x - 5) if mark_x is not None else 400
            left = [w.text for w in line if w.x0 < limit]
            right = [w.text for w in line if w.x0 >= limit]
            if left:
                unread.append(Unread(text=" ".join(left), position=pos, page=pi, reason="This line could not be read as a payment."))
            if _suspicious(" ".join(right)):
                unread.append(Unread(text=" ".join(right), position=pos, page=pi, reason="This line may be a charge but could not be read."))
            continue
        if _suspicious(" ".join(words[cut + 1:])):
            unread.append(Unread(text=" ".join(words[cut + 1:]), position=pos, page=pi, reason="This text beside a payment may be a charge but could not be read."))
        mark_x = line[cut].x0 if mark_x is None else min(mark_x, line[cut].x0)
        day = nz.parse_date(words[0])
        got = nz.parse_amount_ex(words[cut - 1])
        details = " ".join(words[2:cut - 1])
        if day is None or not details or got is None or got[1] or got[0] <= 0:
            unread.append(Unread(text=" ".join(words[:cut + 1]), position=pos, page=pi, reason="The date, details or amount could not be read."))
            continue
        raw = " ".join(words[:cut + 1])
        collected.append(Row(date=day, name=nz.clean_name(details), raw=raw, amount=got[0],
                             direction=nz.direction_of(words[cut]) or "", direction_source="mark",
                             refs=nz.extract_refs(details), position=pos,
                             account=f"PNB Credit Card {last4}" if last4 else ""))
    if not table_seen:
        raise ValueError("table header not found")  # a changed layout: not mine, so the generic reader can try
    rows = collected
    if len(summary) == 5 and all(v is not None for v in summary):
        prev, purchases, cash, payments, total = summary
        outs = sum((r.amount for r in rows if r.direction == "out"), Decimal(0))
        ins = sum((r.amount for r in rows if r.direction == "in"), Decimal(0))
        opening, closing = prev, total
        if outs != purchases + cash or ins != payments or prev + purchases + cash - payments != total:
            warnings.append("The totals printed in the file do not match the lines read.")
    else:
        warnings.append("The account summary could not be read, so the totals were not compared.")
    return ParsedStatement(source=LABEL, account_hint=last4, period_from=period[0], period_to=period[1],
                           opening=opening, closing=closing, account_kind="card", warnings=warnings, rows=rows,
                           unread=unread, date_order="dmy", date_order_ambiguous=False)
