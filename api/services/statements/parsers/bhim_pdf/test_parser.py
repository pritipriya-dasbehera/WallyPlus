"""BHIM UPI transaction history plugin, on invented PDFs in the same layout."""
import io
from decimal import Decimal as D

from reportlab.pdfgen import canvas

from ... import registry, testkit
from ...reader import read
from . import ID, matches, parse

XS = (16, 49, 96, 180, 238, 440, 629, 703, 741, 781, 800)
HEADS = ((24, "Date"), (53, "Time"), (105, "Bank Name"), (177, "Account Number"), (321, "Sender"), (505, "Receiver"),
         (606, "Payment ID/Reference Number"), (694, "Pay/Collect"), (729, "Amount (in Rs.)"), (776, "DR/CR"), (805, "Status"))
ME = "me12345@examplebank(Test Person)"
# date, time, bank, account, sender, receiver, reference, pay/collect, amount, dr/cr, status
ROWS = [
    ("17/03/2025", "09:41:02", "Example Bank", "XXXXXX1234", ME, "shop12345@examplebank(Green Grocer)", "412345678901", "PAY", "250.50", "DR", "SUCCESS"),
    ("18/03/2025", "10:00:00", "Example Bank", "XXXXXX1234", "friend99@examplebank(Asha Example)", ME, "412345678902", "PAY", "1275.00", "CR", "SUCCESS"),
    ("19/03/2025", "11:30:10", "Example Bank", "XXXXXX1234", ME, "bakery@examplebank(Bakery Test)", "412345678903", "COLLECT", "99.00", "DR", "SUCCESS"),
]


def pdf(rows=ROWS, per_page=40, heading=True, extra=None, period="from 01/03/2025 to 31/03/2025"):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(900, 842))
    c.setFont("Helvetica", 6)
    y = 800
    if heading:
        c.drawString(369, y, "Transaction History")
        y -= 12
        c.drawString(14, y, "Customer Mobile Number: +919999999999")
        c.drawString(703, y, f"Transaction History {period}")
        y -= 12
        for x, h in HEADS:
            c.drawString(x, y, h)
        y -= 12
    for i, r in enumerate(rows):
        if i and i % per_page == 0:
            c.showPage()
            c.setFont("Helvetica", 6)
            y = 800
        for x, v in zip(XS, r):
            c.drawString(x, y, v)
        y -= 10
    for text in extra or ():
        c.drawString(16, y, text)
        y -= 10
    c.save()
    return buf.getvalue()


def test_it_recognises_its_own_layout_only():
    assert matches(read(pdf())) >= 0.9
    assert matches(read(testkit.pdf_bytes())) == 0.0
    assert matches(read(testkit.csv_bytes())) == 0.0


def test_it_reads_each_line_with_dr_cr_as_the_proof():
    ps = parse(read(pdf()))
    assert [(r.date.isoformat(), r.name, r.amount, r.direction, r.direction_source) for r in ps.rows] == [
        ("2025-03-17", "Green Grocer", D("250.50"), "out", "column"),
        ("2025-03-18", "Asha Example", D("1275.00"), "in", "column"),
        ("2025-03-19", "Bakery Test", D("99.00"), "out", "column")]
    assert [r.refs for r in ps.rows] == [["412345678901"], ["412345678902"], ["412345678903"]]
    assert ps.account_hint == "1234" and not ps.warnings and not ps.unread
    assert (ps.period_from.isoformat(), ps.period_to.isoformat()) == ("2025-03-01", "2025-03-31")
    assert "Green Grocer" in ps.rows[0].raw and "SUCCESS" in ps.rows[0].raw


def test_the_registry_picks_it_and_says_the_balance_is_not_checked():
    ps = registry.parse(read(pdf()))
    assert ps.parser == ID and len(ps.rows) == 3 and not ps.needs_direction
    assert ps.balance.status == "not_checked" and not ps.balance.ok


def test_failed_payments_are_counted_in_a_warning_not_dropped_quietly():
    failed = ROWS[0][:-1] + ("FAILURE",)
    ps = parse(read(pdf(list(ROWS) + [failed, failed])))
    assert len(ps.rows) == 3 and not ps.unread
    assert "2 payments marked as failed were left out" in ps.warnings[0]


def test_a_status_that_is_not_final_is_unread():
    pending = ROWS[0][:-1] + ("PENDING",)
    ps = parse(read(pdf(list(ROWS) + [pending])))
    assert len(ps.rows) == 3 and [u.reason for u in ps.unread] == ["The payment status is not final."]


def test_a_receiver_without_a_name_in_brackets_is_still_read():
    row = ROWS[0][:5] + ("plainshop@examplebank",) + ROWS[0][6:]
    ps = parse(read(pdf([row])))
    assert ps.rows[0].name == "plainshop" and ps.rows[0].direction == "out" and not ps.unread


def test_a_line_that_cannot_be_read_is_unread_with_its_page():
    ps = parse(read(pdf(list(ROWS), extra=["17/03/2025 09:00:00 some text 12.50"])))
    assert len(ps.rows) == 3 and len(ps.unread) == 1 and ps.unread[0].page == 1
    assert ps.unread[0].reason


def test_a_party_that_cannot_be_told_apart_is_unread_not_guessed():
    row = ROWS[0][:4] + ("a@bank(Name", "b@bank(Other)") + ROWS[0][6:]
    ps = parse(read(pdf([row] + list(ROWS[1:]))))
    assert len(ps.rows) == 2 and len(ps.unread) == 1


def test_each_row_carries_its_bank_and_last_four_digits_and_nothing_more():
    other = ROWS[2][:2] + ("Other Bank", "XXXXXX5678") + ROWS[2][4:]
    ps = parse(read(pdf(list(ROWS[:2]) + [other])))
    assert [r.account for r in ps.rows] == ["Example Bank 1234", "Example Bank 1234", "Other Bank 5678"]
    assert ps.account_hint == "" and not ps.warnings
    assert all("XXXXXX" not in r.account for r in ps.rows)


def test_the_header_is_not_repeated_so_later_pages_have_only_lines():
    rows = [ROWS[i % 3][:6] + (f"41234567{i:04d}",) + ROWS[i % 3][7:] for i in range(7)]
    ps = parse(read(pdf(rows, per_page=3)))
    assert len(ps.rows) == 7 and not ps.unread
    assert [r.position for r in ps.rows] == sorted(r.position for r in ps.rows)


def test_a_date_that_could_be_read_two_ways_is_flagged():
    rows = [("01/02/2025",) + ROWS[0][1:], ("03/02/2025",) + ROWS[1][1:]]
    ps = parse(read(pdf(rows, period="from 01/02/2025 to 28/02/2025")))
    assert ps.date_order == "dmy" and not ps.date_order_ambiguous  # the printed period settles it
    ps = parse(read(pdf(rows, heading=True, period="")))
    assert ps.date_order_ambiguous and any("day first or month first" in w for w in ps.warnings)


def test_an_amount_with_a_minus_or_a_bad_dr_cr_is_unread():
    bad = ROWS[0][:8] + ("-7.35", "DR", "SUCCESS")
    worse = ROWS[0][:9] + ("XX", "SUCCESS")
    ps = parse(read(pdf(list(ROWS) + [bad, worse])))
    assert len(ps.rows) == 3 and len(ps.unread) == 2


def test_reversed_is_unread_because_money_may_have_moved_and_expired_is_failed():
    rev = ROWS[0][:-1] + ("REVERSED",)
    exp = ROWS[0][:-1] + ("EXPIRED",)
    ps = parse(read(pdf(list(ROWS) + [rev, exp])))
    assert len(ps.rows) == 3 and len(ps.unread) == 1 and "1 payment marked as failed was left out" in ps.warnings[0]
