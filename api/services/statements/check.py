"""Running balance check, and the directions the balances prove.

The check has three results: `ok`, `broken` and `not_checked`, with how many rows were verified.
`ok` needs every row verified and nothing unread. A file that cannot be checked is never shown as a pass.

Balances prove directions only when the kind of account is known, because a card's balance runs the other way:
on a bank account money in raises the balance, on a card (the amount owed) money out raises it.
"""
from decimal import Decimal

from .contract import BalanceReport, Row


def _signed(r: Row, flip: bool = False) -> Decimal | None:
    """+amount for money in, -amount for money out (the other way round for a card), None when unknown."""
    if r.direction not in ("in", "out"):
        return None
    s = r.amount if r.direction == "in" else -r.amount
    return -s if flip else s


def _run(rows, idxs, opening, closing, flip=False):
    """Walk the rows oldest to newest, carrying the sum across rows that have no balance.
    Returns (breaks, verified, opening_ok, closing_ok)."""
    running, pending, verified, breaks = opening, [], 0, []
    opening_ok, first_anchor = None, True
    for i in idxs:
        r = rows[i]
        s = _signed(r, flip)
        if running is not None and s is not None:
            running += s
            pending.append(i)
        else:
            running, pending = None, []  # the thread is lost until the next balance
        if r.balance is not None:
            if running is not None:
                if running == r.balance:
                    verified += len(pending)
                else:
                    breaks.append(i)
                if first_anchor and opening is not None:
                    opening_ok = running == r.balance
            running, pending, first_anchor = r.balance, [], False
    closing_ok = None
    if closing is not None and running is not None:
        closing_ok = running == closing
        if closing_ok:
            verified += len(pending)
    return sorted(breaks), verified, opening_ok, closing_ok


def _idx(rows, order):
    n = len(rows)
    return list(reversed(range(n))) if order == "newest_first" else list(range(n))


def _orders(rows) -> list[str]:
    """The reading orders the dates allow: one, or both when the dates go both ways or say nothing."""
    days = [r.date for r in rows]
    up = any(a < b for a, b in zip(days, days[1:]))
    down = any(a > b for a, b in zip(days, days[1:]))
    if up and not down:
        return ["oldest_first"]
    if down and not up:
        return ["newest_first"]
    return ["oldest_first", "newest_first"]


def settle(rows: list[Row], opening: Decimal | None, closing: Decimal | None, kind: str = "") -> tuple[str, str]:
    """(order, convention). Takes the order from the dates. When they go both ways (one posting out of place),
    uses the one reading order that adds up for every row, if there is exactly one; otherwise `unknown`.
    The convention is `bank` or `card`: from the account kind if given. Without a kind it is `bank` when the rows with
    proven directions fit the balances that way, and otherwise ``: a reading that fits only as a card is never
    trusted without being told, because the same rows read the other way round are just as wrong as they are right."""
    if not rows:
        return "oldest_first", ""
    if len({r.account for r in rows}) > 1:
        return "unknown", ""  # one running balance cannot belong to rows of different accounts
    orders = _orders(rows)
    flips = {"bank": [False], "cash": [False], "wallet": [False], "card": [True]}.get(kind, [False, True])
    fits = []
    for order in orders:
        for flip in flips:
            breaks, verified, o_ok, c_ok = _run(rows, _idx(rows, order), opening, closing, flip)
            if verified > 0 and not breaks and o_ok is not False and c_ok is not False:
                fits.append((order, flip))
    days = [r.date for r in rows]
    mixed = any(a < b for a, b in zip(days, days[1:])) and any(a > b for a, b in zip(days, days[1:]))
    if mixed:
        good = {o for o, _ in fits}
        order = good.pop() if len(good) == 1 else "unknown"
    else:
        order = orders[0] if len(orders) == 1 else (fits[0][0] if fits else "oldest_first")
    conv = {"bank": "bank", "cash": "bank", "wallet": "bank", "card": "card"}.get(kind, "")
    if not conv:
        flipset = {f for o, f in fits if o == order}
        if False in flipset:
            conv = "bank"
    return order, conv


def infer_directions(rows: list[Row], opening: Decimal | None, order: str, conv: str) -> int:
    """Set the direction of rows that have none, where the balances prove it: the change in balance since the
    last known balance, less the rows in between whose direction is known, equals one unknown row's amount.
    Only when the convention (bank or card) is known. Returns how many rows were set."""
    if order == "unknown" or not conv:
        return 0
    flip = conv == "card"
    running, seg, done = opening, [], 0
    for i in _idx(rows, order):
        seg.append(i)
        r = rows[i]
        if r.balance is None:
            continue
        if running is not None:
            unknown = [j for j in seg if rows[j].direction not in ("in", "out")]
            if len(unknown) == 1 and rows[unknown[0]].direction_source != "conflict":
                known = sum(_signed(rows[j], flip) for j in seg if rows[j].direction in ("in", "out"))
                s = r.balance - running - known
                u = rows[unknown[0]]
                if s != 0 and abs(s) == u.amount:
                    money_in = (s > 0) != flip
                    u.direction, u.direction_source = ("in" if money_in else "out"), "balance"
                    done += 1
        running, seg = r.balance, []
    return done


def check_balances(rows: list[Row], opening: Decimal | None = None, closing: Decimal | None = None,
                   unread: int = 0, order: str | None = None, conv: str | None = None) -> BalanceReport:
    """Does each balance follow from the one before? Works for oldest-first and newest-first files, takes the
    order from the dates, and carries the sum across rows that have no balance."""
    report = BalanceReport(total=len(rows))
    if not rows or not any(r.balance is not None for r in rows):
        return report
    if len({r.account for r in rows}) > 1:
        return report  # rows of different accounts: each has its own balance, so nothing is checked
    if order is None or conv is None:
        order, conv = settle(rows, opening, closing)
    report.order, report.convention = order, conv
    if order == "unknown":
        return report  # no reading order adds up, so there is nothing to check the balances against
    report.breaks, report.verified, report.opening_ok, report.closing_ok = _run(
        rows, _idx(rows, order), opening, closing, conv == "card")
    if not conv and (report.breaks or report.opening_ok is False or report.closing_ok is False):
        # Without the account kind, balances that fit only the card way round are not a pass and not a failure
        b, v, o_ok, c_ok = _run(rows, _idx(rows, order), opening, closing, True)
        if v > 0 and not b and o_ok is not False and c_ok is not False:
            report.breaks, report.verified, report.opening_ok, report.closing_ok = [], 0, None, None
            report.card_fit = True
            return report
    if report.breaks or report.opening_ok is False or report.closing_ok is False:
        report.status = "broken"
    elif report.verified == report.total and not unread:
        report.status = "ok"
    elif opening is None and not unread and report.verified == report.total - 1:
        report.rest_ok = True  # "everything after the first row adds up": not a pass, but the app can say it
    return report
