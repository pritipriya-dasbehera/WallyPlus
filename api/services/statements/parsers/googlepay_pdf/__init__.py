"""Google Pay (India), the "Transaction statement" PDF.

Each payment is three lines: the date with `Paid to` / `Received from` / `Top-up to`, the name and the amount; the
time with the UPI transaction ID; and `Paid by <bank> <last 4>` (or `Paid to <bank> <last 4>` for money received).
There is no balance column, so the balance check will say "not checked".
"""
import re
from decimal import Decimal

from ...contract import ParsedStatement, Row, Unread
from ... import normalize as nz

ID = "googlepay_pdf"
LABEL = "Google Pay (PDF statement)"
VERSION = "1"
KINDS = ("pdf",)

_KINDS = {("paid", "to"): "out", ("received", "from"): "in", ("top-up", "to"): ""}
_DAY = re.compile(r"^\d{1,2}$")
_MONTH = re.compile(r"^[A-Za-z]{3,9},?$")
_YEAR = re.compile(r"^\d{4}$")
_TIME = re.compile(r"^\d{1,2}:\d{2}$")
_CODE = re.compile(r"^\d{12}$")
_LAST4 = re.compile(r"^\d{4}$")


def matches(doc) -> float:
    if doc.kind != "pdf":
        return 0.0
    head = " ".join(w.text for page in doc.pages[:1] for line in page[:12] for w in line)
    text = doc.text
    if "Transaction statement" not in head or "UPI Transaction ID:" not in text or "Date & time" not in text:
        return 0.0
    return 0.95 if "Google Pay" in text else 0.85


def _texts(line) -> list[str]:
    return [w.text for w in line]


def _row_start(words: list[str]):
    """`(date, direction, name words, amount word, is a top-up)` for the first line of a payment, else None."""
    if len(words) < 6 or not (_DAY.match(words[0]) and _MONTH.match(words[1]) and _YEAR.match(words[2])):
        return None
    key = (words[3].lower(), words[4].lower())
    if key not in _KINDS or nz.parse_amount(words[-1]) is None or "₹" not in words[-1]:
        return None
    day = nz.parse_date(" ".join(words[:3]))
    if day is None:
        return None
    return day, _KINDS[key], words[5:-1], words[-1], key[0] == "top-up"


def _is_heading(words: list[str]) -> bool:
    return words[:3] == ["Date", "&", "time"] or words[:2] == ["Transaction", "statement"]


def _looks_like_data(text: str) -> bool:
    return bool(re.search(r"₹", text) or nz.has_amount_text(text) or nz.parse_date(text[:30]))


def _ours(words: list[str]):
    """The bank and last 4 digits of a `Paid by` / `Paid to` line, else None."""
    if len(words) >= 4 and words[0] == "Paid" and words[1] in ("by", "to") and _LAST4.match(words[-1]):
        return words[1], words[-1]
    return None


def parse(doc) -> ParsedStatement:
    rows: list[Row] = []
    unread: list[Unread] = []
    warnings: list[str] = []
    period = (None, None)
    totals: list[Decimal] = []
    cur = None          # the payment being read: [Row, still needs time line, still needs bank line]
    last4: set[str] = set()
    topups: list[Row] = []  # moves to the user's own UPI Lite wallet: the printed total of money sent leaves them out
    pos = 0

    def close():
        nonlocal cur
        if cur is None:
            return
        row, needs_id, needs_bank = cur
        if needs_id or needs_bank:
            # Missing time/bank line: the row is still read from its first line, but say so.
            warnings.append("Some payments had no transaction ID or account line, so those details are missing.")
        rows.append(row)
        cur = None

    for pi, page in enumerate(doc.pages, start=1):
        in_table = False
        in_note = False
        for line in page:
            pos += 1
            words = _texts(line)
            text = " ".join(words)
            if not words:
                continue
            if words[:3] == ["Date", "&", "time"]:
                in_table = True
                close()
                continue
            start = _row_start(words) if in_table else None
            if start:
                close()
                in_note = False
                day, direction, name_words, amt_word, topup = start
                raw_name = " ".join(name_words)
                parsed = nz.parse_amount_ex(amt_word)
                money, mark = parsed
                if not raw_name or mark or money <= 0:
                    unread.append(Unread(text=text, position=pos, reason="The name or amount could not be read.", page=pi))
                    continue
                row = Row(date=day, name=nz.clean_name(raw_name), raw=text, amount=money, direction=direction,
                          direction_source="text" if direction else "", position=pos)
                cur = [row, True, True]
                if topup:
                    topups.append(row)
                continue
            if cur and cur[1] and len(words) >= 5 and _TIME.match(words[0]) and words[1].upper() in ("AM", "PM") \
                    and words[2:5] == ["UPI", "Transaction", "ID:"] and len(words) == 6 and _CODE.match(words[5]):
                cur[0].refs = [words[5]]
                cur[0].raw += " | " + text
                cur[1] = False
                continue
            if cur and cur[2] and (acct := _ours(words)):
                role, tail = acct
                row = cur[0]
                row.raw += " | " + text
                last4.add(tail)
                # The same account always prints the same text (bank and last 4 digits, or the wallet and its bank).
                row.account = " ".join(words[2:])[:100]
                # `Paid by` our account proves money left it, whatever the first line says (a top-up).
                if role == "by" and row.direction == "":
                    row.direction, row.direction_source = "out", "text"
                elif role == "by" and row.direction == "in" or role == "to" and row.direction == "out":
                    row.direction, row.direction_source = "", "conflict"
                cur[2] = False
                continue
            # Lines that are not part of a payment.
            if not in_table:
                if words[:2] == ["Transaction", "statement"] and len(words) == 2:
                    continue
                if pi == 1:
                    got = [a for a in (nz.parse_amount(w) for w in words if "₹" in w) if a is not None]
                    if len(got) == 2 and period == (None, None):
                        period = nz.find_period("from " + " ".join(w for w in words if "₹" not in w).replace(" - ", " to "))
                        if period != (None, None):
                            totals = got
                            continue
                if _looks_like_data(text) and not re.match(r"^\+?\d[\d ]*,?$", text) and not re.search(r"\S+@\S+", text):
                    unread.append(Unread(text=text, position=pos, reason="This line could not be placed.", page=pi))
                continue
            if re.fullmatch(r"Page \d+ of \d+", text):
                close()
                continue
            if text.startswith("Note:"):
                close()
                in_note = True
                continue
            if in_note and not _looks_like_data(text):
                continue
            if _is_heading(words):
                continue
            close()
            unread.append(Unread(text=text, position=pos, reason="This line could not be placed under a payment.", page=pi))
    close()
    if len(last4) == 1:
        hint = next(iter(last4))
    else:
        hint = ""
        # Several accounts: each row carries its own `account`, so no single hint and no warning.
    topup_ids = {id(r) for r in topups}
    if totals:
        sent = sum((r.amount for r in rows if r.direction == "out" and id(r) not in topup_ids), Decimal(0))
        got = sum((r.amount for r in rows if r.direction == "in"), Decimal(0))
        if (sent, got) != (totals[0], totals[1]):
            warnings.append("The totals printed in the file do not match the payments read.")
    return ParsedStatement(source=LABEL, account_hint=hint, period_from=period[0], period_to=period[1],
                           warnings=list(dict.fromkeys(warnings)), rows=rows, unread=unread)

