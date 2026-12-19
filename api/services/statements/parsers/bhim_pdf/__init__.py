"""BHIM UPI app: the "Transaction History" PDF it exports. The file never names the app, so it is recognised by its layout:
the table with Bank Name, Account Number, Sender, Receiver, Payment ID/Reference
Number, Pay/Collect, Amount (in Rs.), DR/CR and Status.

One payment is one line: date, time, the user's bank and masked account, then sender and receiver as
`address(Name)`, the 12-digit reference, PAY or COLLECT, the amount, DR or CR, and the status. DR/CR is the proof of
direction. The other side of the payment is the receiver for DR and the sender for CR. Only SUCCESS lines are
payments; a FAILURE line is counted in a warning because no money moved. There is no balance column and no printed
total, so the balance check will say "not checked".
"""
import re

from ...contract import ParsedStatement, Row, Unread
from ... import normalize as nz

ID = "bhim_pdf"
LABEL = "BHIM UPI transaction history (PDF)"
VERSION = "1"
KINDS = ("pdf",)

_DATE = re.compile(r"^\d{2}/\d{2}/\d{4}$")
_TIME = re.compile(r"^\d{2}:\d{2}:\d{2}$")
_REF = re.compile(r"^\d{12}$")
_ACCOUNT = re.compile(r"^[Xx*#]{2,}\d{2,6}$")
_HEADER = ("Date", "Time", "Bank", "Name", "Account", "Number", "Sender", "Receiver", "Payment")
_FAILED = {"FAILURE", "FAILED", "DECLINED", "REJECTED", "EXPIRED"}


def matches(doc) -> float:
    if doc.kind != "pdf" or not doc.pages:
        return 0.0
    head = [[w.text for w in line] for line in doc.pages[0][:6]]
    flat = " ".join(" ".join(line) for line in head)
    if "Transaction History" not in flat:
        return 0.0
    ok = any(line[:len(_HEADER)] == list(_HEADER) for line in head) and "Pay/Collect" in flat and "DR/CR" in flat
    return 0.95 if ok else 0.0


def _parties(tokens: list[str]):
    """Split `a@b(Name) c@d(Name)` into two parties by their brackets. A party without brackets is one address
    on its own (`c@d`). None unless it is exactly two, so a line that cannot be told apart is never guessed."""
    out, cur, depth = [], [], 0
    for tok in tokens:
        if depth == 0 and not cur and "(" not in tok and ")" not in tok and "@" in tok:
            out.append(tok)
            continue
        cur.append(tok)
        for ch in tok:
            depth += (ch == "(") - (ch == ")")
        if depth == 0 and "(" in " ".join(cur):
            out.append(" ".join(cur))
            cur = []
        elif depth < 0:
            return None
    if cur or depth != 0 or len(out) != 2:
        return None
    return out


def _party_name(party: str) -> str:
    """The display name inside the brackets, else the address without its bank."""
    m = re.match(r"^([^()]*)\((.*)\)$", party)
    address, shown = (m[1], m[2]) if m else (party, "")
    return nz.clean_name(shown) or address.split("@")[0].strip() or address


def parse(doc) -> ParsedStatement:
    entries: list[tuple] = []   # (date text, row pieces) in file order
    unread: list[Unread] = []
    failed = 0
    accounts: set[str] = set()
    period_text = ""
    pos = 0
    for pi, page in enumerate(doc.pages, start=1):
        for line in page:
            pos += 1
            words = [w.text for w in line]
            if not words:
                continue
            text = " ".join(words)
            if words[:2] == ["Transaction", "History"] and len(words) == 2:
                continue
            if words[:3] == ["Customer", "Mobile", "Number:"]:
                period_text = text
                continue
            if words[:len(_HEADER)] == list(_HEADER):
                continue
            problem = _split(words)
            if isinstance(problem, str):
                unread.append(Unread(text=text, position=pos, reason=problem, page=pi))
                continue
            if problem["status"].upper() in _FAILED:
                failed += 1
                continue
            if problem["status"].upper() != "SUCCESS":
                unread.append(Unread(text=text, position=pos, reason="The payment status is not final.", page=pi))
                continue
            problem.update(text=text, position=pos, page=pi)
            entries.append(problem)
    m = re.search(r"from (\d{2}/\d{2}/\d{4}) to (\d{2}/\d{2}/\d{4})", period_text)
    period_cells = (m[1], m[2]) if m else None
    first = last = None
    order, ambiguous = nz.detect_date_order([e["date"] for e in entries] + list(period_cells or ()), (None, None))
    if period_cells:
        first, last = nz.parse_date(period_cells[0], order), nz.parse_date(period_cells[1], order)
        if first and last:
            order, ambiguous = nz.detect_date_order([e["date"] for e in entries], (first, last))
            first, last = nz.parse_date(period_cells[0], order), nz.parse_date(period_cells[1], order)
    rows: list[Row] = []
    for e in entries:
        day, direction = nz.parse_date(e["date"], order), nz.direction_of(e["dr"])
        got = nz.parse_amount_ex(e["amount"])
        if day is None or direction is None or got is None or got[1] or got[0] <= 0:
            unread.append(Unread(text=e["text"], position=e["position"], page=e["page"],
                                 reason="The date, amount or DR/CR could not be read."))
            continue
        party = e["receiver"] if direction == "out" else e["sender"]
        accounts.add(e["account"][-4:])
        rows.append(Row(date=day, name=_party_name(party), raw=e["text"], amount=got[0], direction=direction,
                        direction_source="column", refs=[e["ref"]], position=e["position"],
                        account=e["label"]))
    warnings = []
    if failed:
        warnings.append(f"{failed} payment{'s' if failed != 1 else ''} marked as failed {'were' if failed != 1 else 'was'} "
                        "left out, because no money moved.")
    if ambiguous:
        warnings.append("The dates could be read day first or month first.")
    return ParsedStatement(source=LABEL, account_hint=next(iter(accounts)) if len(accounts) == 1 else "",
                           period_from=first, period_to=last, warnings=warnings, rows=rows, unread=unread,
                           date_order=order, date_order_ambiguous=ambiguous)


def _split(words: list[str]):
    """The pieces of one payment line, or the reason it cannot be read."""
    if len(words) < 12 or not (_DATE.match(words[0]) and _TIME.match(words[1])):
        return "This line could not be read as a payment."
    status, dr, amount, kind, ref = words[-1], words[-2], words[-3], words[-4], words[-5]
    if not _REF.match(ref) or kind.upper() not in ("PAY", "COLLECT"):
        return "The reference or the Pay/Collect column could not be found."
    mid = words[2:-5]
    acct = next((i for i, w in enumerate(mid) if _ACCOUNT.match(w)), None)
    if acct is None:
        return "The account number could not be found."
    parties = _parties(mid[acct + 1:])
    if parties is None:
        return "The sender and the receiver could not be told apart."
    bank = " ".join(mid[:acct])
    return {"date": words[0], "account": mid[acct], "label": f"{bank} {mid[acct][-4:]}".strip()[:100], "sender": parties[0], "receiver": parties[1], "ref": ref,
            "amount": amount, "dr": dr, "status": status}
