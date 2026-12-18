"""What happens to every ParsedStatement, whichever plugin made it: the order and convention of the balances,
directions the balances prove (only when the account kind is known), the user's answer for rows the file does not
settle, the balance check, and the warnings."""
from . import check
from .contract import ACCOUNT_KINDS, MAX_ROWS, ParsedStatement, StatementError

_OPPOSITE = {"in": "out", "out": "in"}


def _apply_answer(ps: ParsedStatement, answer: str) -> None:
    """One answer sets both groups. For the question `unmarked` it is what amounts without a minus mean, and the
    rows with a minus are the opposite. For `minus` (every amount has one) it is what the minus rows mean."""
    for r in ps.rows:
        if r.direction in ("in", "out") or r.direction_source == "conflict":
            continue
        if ps.direction_question == "minus":
            r.direction, r.direction_source = answer, "user"
        elif r.sign == "neg":
            r.direction, r.direction_source = _OPPOSITE[answer], "user"
        else:
            r.direction, r.direction_source = answer, "user"


def finish(ps: ParsedStatement, unmarked: str | None = None, account_kind: str | None = None) -> ParsedStatement:
    """`unmarked` is the user's answer, `in` or `out`. `account_kind` is bank, cash, card or wallet, if known."""
    if len(ps.rows) > MAX_ROWS:
        raise StatementError("too_large", "The file has more than 20,000 rows.")
    kind = account_kind if account_kind in ACCOUNT_KINDS else ""
    order, conv = check.settle(ps.rows, ps.opening, ps.closing, kind)
    check.infer_directions(ps.rows, ps.opening, order, conv)
    pending = [r for r in ps.rows if r.direction not in ("in", "out")]
    open_rows = [r for r in pending if r.direction_source != "conflict"]
    ps.direction_question = ""
    if open_rows:
        ps.direction_question = "unmarked" if any(r.sign != "neg" for r in open_rows) else "minus"
    if unmarked in ("in", "out"):
        _apply_answer(ps, unmarked)
    ps.needs_direction = any(r.direction not in ("in", "out") for r in ps.rows)
    if not ps.needs_direction:
        ps.direction_question = ""
    ps.account_kind = kind or conv
    ps.balance = check.check_balances(ps.rows, ps.opening, ps.closing, len(ps.unread), order, conv)
    rep = ps.balance
    if rep.order in ("oldest_first", "newest_first"):
        oldest, newest = (ps.rows[0], ps.rows[-1]) if rep.order == "oldest_first" else (ps.rows[-1], ps.rows[0])
        s = lambda r: r.amount if r.direction == "in" else -r.amount
        if ps.opening is None and oldest.balance is not None and oldest.direction in ("in", "out"):
            ps.opening = oldest.balance - (-s(oldest) if conv == "card" else s(oldest))
        if ps.closing is None and newest.balance is not None:
            ps.closing = newest.balance
    if len({r.account for r in ps.rows}) > 1:
        ps.warnings.append("The rows belong to different accounts, so the balances were not checked.")
    elif rep.order == "unknown" and any(r.balance is not None for r in ps.rows):
        ps.warnings.append("The dates are not in order, so the balances could not be checked.")
    if rep.card_fit:
        ps.warnings.append("The balances only add up if this is a card account. Tell Wally the kind of account to check them.")
    if rep.breaks:
        ps.warnings.append(f"The balances do not add up from row {rep.breaks[0] + 1}.")
    if rep.opening_ok is False:
        ps.warnings.append("The first balance does not follow from the opening balance.")
    if rep.closing_ok is False:
        ps.warnings.append("The last balance does not match the closing balance.")
    if not ps.rows and not ps.unread:
        ps.warnings.append("No transactions were found in this file.")
    return ps
