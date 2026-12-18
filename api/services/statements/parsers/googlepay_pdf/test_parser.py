"""Google Pay PDF plugin, on invented statements in the same layout.

The pages are built as positioned words, because the rupee sign is not in the fonts reportlab ships with. One test
makes a real PDF when the computer has a font with the sign.
"""
from decimal import Decimal as D

import pytest

from ... import registry
from ...contract import Document, Word
from . import ID, matches, parse

NOTE = ["Note: An invented note about the Google Pay app and what the totals leave out.", "A second invented line of the same note."]
# day, month, year, kind, name, amount, time, ref, role, bank, last 4
ROWS = [
    ("17", "Nov,", "2025", "Paid to", "Green Grocer", "₹250.50", "09:41 AM", "412345678901", "by", "Example Bank", "1234"),
    ("16", "Nov,", "2025", "Received from", "Asha Example", "₹1,000", "07:05 PM", "412345678902", "to", "Example Bank", "1234"),
    ("02", "Nov,", "2025", "Paid to", "Bakery Test", "₹99", "01:15 PM", "412345678903", "by", "Example Bank", "1234"),
]


def _words(text, x, top):
    out, cur = [], x
    for tok in text.split(" "):
        out.append(Word(cur, cur + 5.5 * len(tok), top, top + 9, tok))
        cur += 5.5 * len(tok) + 3
    return out


def _line(top, *parts):
    return tuple(w for text, x in parts for w in _words(text, x, top))


def _head(top=20, contact=True):
    lines = [_line(top, ("Transaction statement", 448))]
    if contact:
        lines += [_line(top + 12, ("9999999999,", 322)), _line(top + 24, ("someone@example.com", 322))]
    return lines


def _table_head(top):
    return _line(top, ("Date & time", 24), ("Transaction details", 151), ("Amount", 536))


def _summary(top, sent="₹349.50", received="₹1,000"):
    return [_line(top, ("Transaction statement period", 24), ("Sent", 332), ("Received", 490)),
            _line(top + 12, ("01 November 2025 - 30 November 2025", 24), (sent, 317), (received, 490))]


def _payment(top, r):
    day, mon, year, kind, name, amt, time, ref, role, bank, last = r
    return [_line(top, (f"{day} {mon} {year}", 24), (f"{kind} {name}", 151), (amt, 540)),
            _line(top + 12, (time, 24), (f"UPI Transaction ID: {ref}", 151)),
            _line(top + 24, (f"Paid {role} {bank} {last}", 168))]


def doc(rows=ROWS, sent="₹349.50", received="₹1,000", per_page=2, extra_on_page=None, note=True):
    pages, i = [], 0
    while i < len(rows) or not pages:
        lines = _head()
        if not pages:
            lines += _summary(60, sent, received)
        lines.append(_table_head(100 if not pages else 70))
        top = 120 if not pages else 90
        for r in rows[i:i + per_page]:
            lines += _payment(top, r)
            top += 40
        i += per_page
        if extra_on_page and len(pages) == extra_on_page[0]:
            lines.append(_line(top, *extra_on_page[1]))
        if i >= len(rows) and note:
            lines += [_line(top + 20, (NOTE[0], 24)), _line(top + 32, (NOTE[1], 24))]
        lines.append(_line(800, (f"Page {len(pages) + 1} of 9", 538)))
        pages.append(tuple(lines))
    return Document(kind="pdf", pages=tuple(pages))


def test_it_recognises_its_own_layout_only():
    assert matches(doc()) >= 0.9
    from ... import testkit
    from ...reader import read
    assert matches(read(testkit.pdf_bytes())) == 0.0
    assert matches(Document(kind="csv", grid=(("a",),))) == 0.0


def test_it_reads_every_payment_with_its_proof():
    ps = parse(doc())
    assert [(r.date.isoformat(), r.name, r.amount, r.direction, r.direction_source) for r in ps.rows] == [
        ("2025-11-17", "Green Grocer", D("250.50"), "out", "text"),
        ("2025-11-16", "Asha Example", D("1000"), "in", "text"),
        ("2025-11-02", "Bakery Test", D("99"), "out", "text")]
    assert [r.refs for r in ps.rows] == [["412345678901"], ["412345678902"], ["412345678903"]]
    assert ps.account_hint == "1234" and {r.account for r in ps.rows} == {"Example Bank 1234"}
    assert (ps.period_from.isoformat(), ps.period_to.isoformat()) == ("2025-11-01", "2025-11-30")
    assert not ps.unread and not ps.warnings
    assert "Green Grocer" in ps.rows[0].raw and "412345678901" in ps.rows[0].raw


def test_the_registry_picks_it_and_the_balance_is_not_checked():
    ps = registry.parse(doc())
    assert ps.parser == ID and len(ps.rows) == 3 and not ps.needs_direction
    assert ps.balance.status == "not_checked"


def test_a_top_up_is_out_because_the_line_below_says_paid_by_and_is_not_in_the_printed_total():
    top = ("10", "Nov,", "2025", "Top-up to", "UPI Lite", "₹500", "10:00 AM", "412345678904", "by", "Example Bank", "1234")
    ps = parse(doc(ROWS + [top]))
    assert ps.rows[-1].direction == "out" and ps.rows[-1].amount == D("500")
    assert not ps.warnings  # the printed "sent" total leaves top-ups out


def test_a_top_up_without_paid_by_has_no_direction():
    top = ("10", "Nov,", "2025", "Top-up to", "UPI Lite", "₹500", "10:00 AM", "412345678904", "x", "Example Bank", "1234")
    d = doc(ROWS + [top])
    ps = parse(d)
    assert ps.rows[-1].direction == ""
    assert registry.parse(d).needs_direction


def test_a_first_line_that_says_paid_but_a_line_below_that_says_received_is_a_conflict():
    bad = ("10", "Nov,", "2025", "Paid to", "Bakery Test", "₹99", "10:00 AM", "412345678904", "to", "Example Bank", "1234")
    ps = parse(doc([bad], sent="₹99", received="₹0"))
    assert ps.rows[0].direction == "" and ps.rows[0].direction_source == "conflict"


def test_totals_that_do_not_match_are_reported():
    ps = parse(doc(sent="₹999.99"))
    assert any("totals" in w for w in ps.warnings)
    assert len(ps.rows) == 3


def test_every_row_carries_the_account_it_was_paid_from_and_the_same_account_the_same_text():
    wallet = ("10", "Nov,", "2025", "Paid to", "Bakery Test", "₹10", "10:00 AM", "412345678904", "by", "UPI Lite | Example Bank", "5678")
    ps = parse(doc(ROWS + [wallet, wallet], sent="₹369.50"))
    assert [r.account for r in ps.rows] == ["Example Bank 1234"] * 3 + ["UPI Lite | Example Bank 5678"] * 2
    assert ps.account_hint == "" and not ps.warnings and not ps.unread


def test_a_top_up_keeps_its_wording_and_carries_the_bank_it_left():
    top = ("10", "Nov,", "2025", "Top-up to", "UPI Lite", "₹500", "10:00 AM", "412345678904", "by", "Example Bank", "1234")
    ps = parse(doc(ROWS + [top]))
    assert ps.rows[-1].account == "Example Bank 1234" and "Top-up to UPI Lite" in ps.rows[-1].raw


def test_no_account_line_means_no_account():
    d = doc(ROWS[:1], sent="₹250.50", received="₹0")
    lines = tuple(l for l in d.pages[0] if not (l[0].text == "Paid" and l[1].text == "by"))
    ps = parse(Document(kind="pdf", pages=(lines,)))
    assert ps.rows[0].account == ""


def test_a_payment_whose_amount_cannot_be_read_goes_to_unread_and_is_never_dropped():
    bad = ("10", "Nov,", "2025", "Paid to", "Bakery Test", "₹1,2", "10:00 AM", "412345678904", "by", "Example Bank", "1234")
    ps = parse(doc(ROWS + [bad]))
    assert len(ps.rows) == 3
    assert [u.page for u in ps.unread][:1] == [2] and ps.unread[0].text.startswith("10 Nov, 2025")
    assert all(u.reason for u in ps.unread)


def test_an_unknown_line_with_an_amount_is_unread_but_headings_notes_and_page_numbers_are_not():
    ps = parse(doc(extra_on_page=(1, (("Fee reversal ₹7.35", 151),))))
    assert [u.text for u in ps.unread] == ["Fee reversal ₹7.35"]
    assert len(ps.rows) == 3


def test_the_headings_repeat_on_every_page_without_trouble():
    many = [ROWS[0], ROWS[1], ROWS[2], ROWS[0], ROWS[2]]
    ps = parse(doc(many, sent="₹699.00", received="₹1,000", per_page=1))
    assert len(ps.rows) == 5 and not ps.unread


def test_a_page_with_no_payments_gives_no_rows_and_no_error():
    ps = parse(Document(kind="pdf", pages=(tuple(_head()),)))
    assert ps.rows == [] and ps.unread == []


def test_a_real_pdf_round_trip_when_a_font_with_the_rupee_sign_exists(tmp_path):
    import io
    from pathlib import Path
    font = next((p for p in ("/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
                 if Path(p).exists()), None)
    if font is None:
        pytest.skip("no font with the rupee sign")
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    from ...reader import read
    pdfmetrics.registerFont(TTFont("Rupee", font))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(595, 842))
    c.setFont("Rupee", 9)
    y = 800
    for line in doc().pages[0]:
        # the same text and left edges, drawn from the top down
        c.drawString(line[0].x0, y, " ".join(w.text for w in line))
        y -= 12
    c.save()
    d = read(buf.getvalue())
    assert matches(d) > 0.5
