"""PNB credit card PDF plugin, on invented statements in the same layout."""
import io

import pytest
from decimal import Decimal as D

from reportlab.pdfgen import canvas

from ... import registry, testkit
from ...reader import read
from . import ID, matches, parse

# trans date, post date, details, amount, mark
ROWS = [
    ("03-MAR-2025", "04-MAR-2025", "Example Shop Testville 412345678921", "1,200.50", "Dr"),
    ("10-MAR-2025", "11-MAR-2025", "Sample Cafe Testville", "310.25", "Dr"),
    ("15-MAR-2025", "16-MAR-2025", "Payment Received Thank You", "520.75", "Cr"),
]
SUMMARY = ("275.40", "1,510.75", "0.00", "520.75", "1,265.40")  # previous + 1,510.75 + 0 - 520.75 = 1,265.40


def pdf(rows=ROWS, summary=SUMMARY, card="1111222233334444", after_end=(), left_stray=None, promo=True, table_extra=(), hdr="Transaction Date Post Date Trnx Details", period="From 01-MAR-2025 to 31-MAR-2025"):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(595, 842))
    c.setFont("Helvetica", 7)
    y = 800

    def line(parts, dy=11):
        nonlocal y
        for x, t in parts:
            c.drawString(x, y, t)
        y -= dy

    line([(44, "Card No"), (88, ":"), (205, card)])
    line([(214, "Payment Due Date : 20-APR-2025")])
    line([(52, "Account Summary")])
    line([(52, "Previous Balance Purchases and other charges Cash Advances Payments and Other Credits Total Amount Due for Month")])
    line([(68, summary[0]), (136, summary[1]), (223, summary[2]), (315, summary[3]), (399, summary[4])])
    line([(53, f"{hdr} {period} Amount in Rs.")])
    for i, (d1, d2, det, amt, mark) in enumerate(rows):
        parts = [(49, d1), (109, d2), (169, det), (360, amt), (422, mark)]
        if promo:
            parts.append((495, "Special offer text"))
        line(parts)
    for parts in table_extra:
        line(list(parts))
    if left_stray:
        line([(169, left_stray)])
    line([(202, "*********** End of Statement ***********")] + ([(487, "Always get more")] if promo else []))
    for t in after_end:
        line([(49, t)])
    line([(50, "Terms 1. Pay by 5th at 9.5% p.m. Rs.500/-")])
    c.save()
    return buf.getvalue()


def test_it_recognises_its_own_layout_only():
    assert matches(read(pdf())) >= 0.9
    assert matches(read(testkit.pdf_bytes())) == 0.0


def test_it_reads_each_payment_with_the_mark_as_proof():
    ps = parse(read(pdf()))
    assert [(r.date.isoformat(), r.name, r.amount, r.direction, r.direction_source) for r in ps.rows] == [
        ("2025-03-03", "Example Shop Testville", D("1200.50"), "out", "mark"),
        ("2025-03-10", "Sample Cafe Testville", D("310.25"), "out", "mark"),
        ("2025-03-15", "Received Thank You", D("520.75"), "in", "mark")]
    assert ps.rows[0].refs == ["412345678921"] and "04-MAR-2025" in ps.rows[0].raw
    assert ps.account_hint == "4444" and {r.account for r in ps.rows} == {"PNB Credit Card 4444"}
    assert (ps.opening, ps.closing) == (D("275.40"), D("1265.40"))
    assert (ps.period_from.isoformat(), ps.period_to.isoformat()) == ("2025-03-01", "2025-03-31")
    assert not ps.unread and not ps.warnings and ps.account_kind == "card"


def test_offers_to_the_right_and_terms_after_the_end_are_not_unread():
    assert not parse(read(pdf())).unread
    assert not parse(read(pdf(promo=False))).unread


def test_the_registry_picks_it_and_without_a_balance_column_the_check_is_not_checked():
    ps = registry.parse(read(pdf()), account_kind="card")
    assert ps.parser == ID and not ps.needs_direction and ps.balance.status == "not_checked"


def test_printed_totals_that_do_not_match_are_reported():
    ps = parse(read(pdf(summary=("275.40", "1,510.75", "0.00", "410.10", "1,265.40"))))
    assert any("do not match" in w for w in ps.warnings) and len(ps.rows) == 3


def test_a_line_left_of_the_mark_column_inside_the_table_is_unread():
    ps = parse(read(pdf(left_stray="Wrapped text 13.65")))
    assert len(ps.rows) == 3 and len(ps.unread) == 1


def test_a_payment_after_the_end_of_the_statement_is_unread():
    ps = parse(read(pdf(after_end=["20-MAR-2025 21-MAR-2025 Late Row 5.25 Dr"])))
    assert len(ps.rows) == 3 and len(ps.unread) == 1 and "after the end" in ps.unread[0].reason


def test_a_day_printed_in_two_pieces_in_the_period_is_closed_up():
    ps = parse(read(pdf(period="From 01-MAR-2025 to 3 1-MAR-2025")))
    assert ps.period_to.isoformat() == "2025-03-31"


def test_an_amount_with_a_bad_mark_or_none_is_not_a_payment():
    ps = parse(read(pdf(rows=ROWS + [("20-MAR-2025", "21-MAR-2025", "Odd Row", "5.25", "Xx")])))
    assert len(ps.rows) == 3 and len(ps.unread) == 1


def test_no_card_number_means_no_account():
    ps = parse(read(pdf(card="")))
    assert ps.account_hint == "" and {r.account for r in ps.rows} == {""}


@pytest.mark.parametrize("text", ["20-MAR-2025 Late Fee 5.25 Dr", "Late payment fee 5.25 Dr",
                                  "20/03/2025 21/03/2025 Late Row 5.25 Dr", "Late fee on 20 Mar 2025"])
def test_a_charge_after_the_end_in_any_form_is_unread_but_plain_terms_are_not(text):
    ps = parse(read(pdf(after_end=[text])))
    assert len(ps.rows) == 3 and len(ps.unread) == 1
    assert not parse(read(pdf(after_end=["Plain terms without a date or a charge."]))).unread


def test_a_charge_printed_right_of_the_mark_column_is_unread_but_offers_are_not():
    ps = parse(read(pdf(table_extra=[[(495, "Late payment fee 5.25 Dr")]])))
    assert len(ps.rows) == 3 and len(ps.unread) == 1
    ps = parse(read(pdf(table_extra=[[(495, "Offer ends 31-MAR-2025")]])))
    assert len(ps.unread) == 1
    assert not parse(read(pdf(table_extra=[[(495, "Win rewards on every swipe")]]))).unread


def test_the_mark_nearest_the_column_is_used_not_the_first_one():
    tricky = ("20-MAR-2025", "21-MAR-2025", "Reversal 250 Cr Shop Test", "1,000.00", "Dr")
    ps = parse(read(pdf(rows=ROWS + [tricky], summary=("275.40", "2,510.75", "0.00", "520.75", "2,265.40"))))
    assert (ps.rows[-1].amount, ps.rows[-1].direction) == (D("1000.00"), "out") and not ps.unread
    assert not ps.warnings


def test_a_repeated_table_header_and_page_numbers_are_skipped():
    ps = parse(read(pdf(table_extra=[[(53, "Transaction Date Post Date Trnx Details Amount in Rs.")], [(250, "Page 2 of 3")]])))
    assert len(ps.rows) == 3 and not ps.unread


def test_a_changed_table_header_is_not_mine_so_the_generic_reader_can_try():
    with pytest.raises(ValueError):
        parse(read(pdf(hdr="Transaction Date Post Date Narration")))
    ps = registry.parse(read(pdf(hdr="Transaction Date Post Date Narration")), ID)
    assert getattr(ps, "parser", "generic") == "generic"  # the generic reader answered, with rows or a request to map
