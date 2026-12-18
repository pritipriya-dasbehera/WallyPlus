from datetime import date, timedelta
from decimal import Decimal as D

from . import check
from .check import check_balances
from .contract import Row


def row(amount, direction, balance, day=1):
    return Row(date=date(2025, 3, 1) + timedelta(days=day - 1), name="x", raw="x", amount=D(amount),
               direction=direction, balance=None if balance is None else D(balance))


OLDEST = [row("100", "out", "900", 1), row("50", "in", "950", 2), row("200", "out", "750", 3)]


def test_oldest_first_adds_up():
    r = check_balances(OLDEST, D("1000"), D("750"))
    assert r.ok and r.status == "ok" and r.order == "oldest_first" and r.breaks == [] and r.verified == r.total == 3
    assert r.opening_ok and r.closing_ok


def test_newest_first_adds_up():
    r = check_balances(list(reversed(OLDEST)), D("1000"), D("750"))
    assert r.ok and r.order == "newest_first" and r.opening_ok and r.closing_ok


def test_break_is_marked():
    rows = [row("100", "out", "900", 1), row("50", "in", "999", 2), row("200", "out", "799", 3)]
    r = check_balances(rows)
    assert r.status == "broken" and r.breaks == [1] and not r.ok


def test_newest_first_break_is_marked_on_the_row():
    rows = list(reversed([row("100", "out", "900", 1), row("50", "in", "999", 2), row("200", "out", "799", 3)]))
    r = check_balances(rows)
    assert r.order == "newest_first" and r.status == "broken" and r.breaks == [1]


def test_wrong_opening_and_closing():
    r = check_balances(OLDEST, D("1"), D("2"))
    assert r.opening_ok is False and r.closing_ok is False and r.status == "broken"


def test_no_balances_is_not_checked_and_never_ok():
    r = check_balances([row("1", "in", None)])
    assert r.status == "not_checked" and not r.ok and r.verified == 0 and r.total == 1


def test_one_balance_is_not_a_pass():
    """A single balance checks nothing: it used to count as ok."""
    r = check_balances([row("1", "in", "5"), row("2", "in", None), row("3", "in", None)])
    assert r.status == "not_checked" and r.verified == 0


def test_the_sum_is_carried_across_rows_without_a_balance():
    rows = [row("100", "out", "900", 1), row("50", "in", None, 2), row("30", "out", None, 3), row("20", "in", "940", 4)]
    r = check_balances(rows, D("1000"))
    assert r.status == "ok" and r.verified == 4
    rows[3] = row("20", "in", "941", 4)
    r = check_balances(rows, D("1000"))
    assert r.status == "broken" and r.breaks == [3]


def test_the_first_row_is_not_verified_without_an_opening_balance():
    r = check_balances(OLDEST)
    assert r.status == "not_checked" and r.verified == 2 and r.total == 3 and not r.breaks


def test_unmarked_rows_cannot_be_verified():
    rows = [row("100", "", "900", 1), row("50", "in", "950", 2)]
    r = check_balances(rows, D("1000"))
    assert r.status == "not_checked" and r.verified < r.total


def test_unread_lines_stop_an_ok():
    assert check_balances(OLDEST, D("1000"), D("750"), unread=1).status == "not_checked"


def test_the_order_comes_from_the_dates_not_from_the_balances():
    # Dates run newest first but the balances only add up read oldest first: that is a broken file, not a pass.
    rows = [row("100", "out", "900", 3), row("50", "in", "950", 2), row("200", "out", "750", 1)]
    # read newest first: 750 -> ... does not follow, so it breaks
    assert check_balances(rows).status in ("broken", "not_checked")
    assert check_balances(rows).order == "newest_first"


def test_one_posting_out_of_date_order_still_checks_when_one_reading_adds_up():
    rows = [row("100", "out", "900", 1), row("50", "in", "950", 3), row("200", "out", "750", 2)]
    r = check_balances(rows, D("1000"))
    assert r.order == "oldest_first" and r.status == "ok"


def test_dates_that_go_both_ways_and_no_reading_adds_up_are_not_checked():
    rows = [row("100", "out", "900", 1), row("50", "in", "951", 3), row("200", "out", "750", 2)]
    r = check_balances(rows, D("1000"))
    assert r.order == "unknown" and r.status == "not_checked"


def test_same_day_rows_use_the_balances_to_pick_the_order():
    rows = [row("100", "out", "900", 1), row("50", "in", "950", 1)]
    assert check_balances(rows, D("1000")).order == "oldest_first"
    assert check_balances(list(reversed(rows)), D("1000")).order == "newest_first"


def test_directions_are_inferred_only_where_the_balance_proves_them():
    rows = [row("100", "", "900", 1), row("50", "", "950", 2), row("150", "", "800", 3)]
    n = check.infer_directions(rows, D("1000"), "oldest_first", "bank")
    assert n == 3 and [r.direction for r in rows] == ["out", "in", "out"] and rows[0].direction_source == "balance"


def test_a_direction_is_not_inferred_when_the_balance_does_not_fit():
    rows = [row("100", "", "850", 1)]
    assert check.infer_directions(rows, D("1000"), "oldest_first", "bank") == 0 and rows[0].direction == ""


def test_one_unknown_between_two_balances_is_solved():
    rows = [row("100", "out", "900", 1), row("30", "", None, 2), row("20", "in", "890", 3)]
    check.infer_directions(rows, D("1000"), "oldest_first", "bank")
    assert rows[1].direction == "out"


def test_a_card_runs_the_other_way_and_the_kind_decides():
    rows = [row("100", "out", "100", 1), row("30", "in", "70", 2)]  # owed: purchase raises it, payment lowers it
    assert check.settle(rows, D("0"), None, "card") == ("oldest_first", "card")
    assert check_balances(rows, D("0"), None, 0, "oldest_first", "card").status == "ok"
    assert check_balances(rows, D("0"), None, 0, "oldest_first", "bank").status == "broken"
    # with no kind, a reading that fits only as a card is not trusted: no convention, and no pass
    assert check.settle(rows, D("0"), None)[1] == ""
    r = check_balances(rows, D("0"), None)
    assert r.status == "not_checked" and r.card_fit and not r.rest_ok and r.verified == 0
    assert check.settle(OLDEST, D("1000"), None)[1] == "bank"


def test_balances_prove_directions_only_when_the_convention_is_known():
    rows = [row("100", "", "900", 1)]
    assert check.infer_directions(rows, D("1000"), "oldest_first", "") == 0 and rows[0].direction == ""
    assert check.infer_directions(rows, D("1000"), "oldest_first", "bank") == 1 and rows[0].direction == "out"
    rows = [row("100", "", "1100", 1)]
    check.infer_directions(rows, D("1000"), "oldest_first", "card")
    assert rows[0].direction == "out"  # on a card a higher balance means more owed: money out


def test_no_opening_balance_but_the_rest_adds_up():
    r = check_balances(OLDEST)
    assert r.status == "not_checked" and r.rest_ok and r.verified == 2
    assert not check_balances(OLDEST, D("1000"), D("750")).rest_ok
    assert not check_balances(OLDEST, unread=1).rest_ok
