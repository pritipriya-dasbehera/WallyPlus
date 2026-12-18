"""The fifth check: points 1 to 9, one or more tests each. The reader tests (1 to 3) are about what the shared reader
passes on, the others about the generic reader."""
import io
import re
import zipfile
from decimal import Decimal as D

import pytest

from . import normalize as nz, reader, read_statement_direct as _read, testaccount
from .contract import StatementError
from .parsers import generic
from .test_layouts import draw, tab

P = "Statement period: 01/03/2025 to 31/03/2025\n"
HEAD = "Date,Narration,Debit,Credit\n"
HB = "Date,Narration,Debit,Credit,Balance\n"


def read(data, *a, **k):
    k.setdefault("parser", "generic")
    return testaccount.record(data, _read(data, *a, **k))


# ---- 1. Excel rows cut off by a wrong sheet size ----

def _book(rows):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def _with_dimension(data, ref):
    o = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as zi, zipfile.ZipFile(o, "w") as zo:
        for n in zi.namelist():
            x = zi.read(n)
            if n.endswith("sheet1.xml"):
                x = re.sub(rb'<dimension ref="[^"]*"', b'<dimension ref="' + ref.encode() + b'"', x)
            zo.writestr(n, x)
    return o.getvalue()


@pytest.mark.parametrize("ref", ["A1", "A1:D3", "A1:B6"])
def test_1_a_wrong_sheet_size_in_the_file_does_not_cut_rows_or_columns_off(ref):
    data = _with_dimension(_book([["Date", "Narration", "Debit", "Credit"]] + [[f"{13 + k}/03/2025", f"Shop{k}", 10 + k, None] for k in range(5)]), ref)
    doc = reader.read(data)
    assert len(doc.grid) == 6 and doc.grid[5][2] == "14"
    assert len(read(data).rows) == 5


def test_1_cells_far_to_the_right_are_still_reported_when_the_size_is_wrong():
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["Date", "Narration", "Debit"])
    ws.cell(2, 150).value = 777
    b = io.BytesIO()
    wb.save(b)
    with pytest.raises(StatementError) as e:
        reader.read(_with_dimension(b.getvalue(), "A1"))
    assert e.value.code == "too_large"


# ---- 2. a scanned page in a mixed PDF ----

def _pdf_with_image_page():
    from PIL import Image
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    b = io.BytesIO()
    c = canvas.Canvas(b, pagesize=(595, 842))
    c.setFont("Helvetica", 9)
    for x, y, t in ((40, 60, "Date"), (110, 60, "Narration"), (380, 60, "Debit"), (450, 60, "Credit"), (40, 80, "12/03/2025"),
                    (110, 80, "Shop"), (380, 80, "50.00")):
        c.drawString(x, 842 - y, t)
    c.showPage()
    c.drawImage(ImageReader(Image.new("RGB", (200, 200), "gray")), 40, 300, 400, 400)
    c.showPage()
    c.save()
    return b.getvalue()


def test_2_a_page_with_a_picture_and_no_text_is_reported_with_its_number():
    doc = reader.read(_pdf_with_image_page())
    assert any("Page 2" in w and "no text" in w for w in doc.warnings), doc.warnings
    ps = read(_pdf_with_image_page())
    assert len(ps.rows) == 1 and any("Page 2" in w for w in ps.warnings)


def test_2_text_that_cannot_be_decoded_is_reported():
    from .contract import Word
    from .contract import Document
    doc = reader._pdf_notes([[[Word(0, 10, 0, 10, "(cid:20)(cid:21)"), Word(20, 30, 0, 10, "12.00")]]], [])
    assert any("could not be decoded" in w for w in doc)


# ---- 3. an HTML rowspan must not copy a payment ----

def test_3_rowspan_copies_only_a_date():
    h = ("<table><tr><th>Date</th><th>Narration</th><th>Debit</th><th>Credit</th></tr>"
         "<tr><td rowspan=2>13/03/2025</td><td>Shop</td><td rowspan=2>50.00</td><td rowspan=2></td></tr>"
         "<tr><td>UPI/412345678901</td></tr><tr><td>14/03/2025</td><td>Pay</td><td></td><td>9.00</td></tr></table>")
    doc = reader.read(h.encode())
    assert doc.grid[1] == ("13/03/2025", "Shop", "50.00")
    assert doc.grid[2] == ("13/03/2025", "UPI/412345678901") and doc.grid[3][1] == "Pay"
    ps = read(h.encode())
    assert [(r.raw, r.amount) for r in ps.rows] == [("Shop", D("50.00")), ("Pay", D("9.00"))]
    assert len(ps.unread) == 1  # the second line has a date but no amount: reported, not a second payment


# ---- other places in the reader that lost content ----

def test_a_formula_with_no_stored_value_and_text_outside_html_tables_and_damaged_text_are_reported():
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["Date", "Narration", "Debit"])
    ws.append(["13/03/2025", "Shop", "=5+5"])
    b = io.BytesIO()
    wb.save(b)  # written by openpyxl: the formula has no stored result
    assert any("formula" in w for w in reader.read(b.getvalue()).warnings)
    h = "<p>Opening balance 1,000.00</p><table><tr><th>Date</th><th>Narration</th><th>Debit</th></tr><tr><td>13/03/2025</td><td>A</td><td>5.00</td></tr></table>"
    assert any("outside the tables" in w for w in reader.read(h.encode()).warnings)
    assert any("could not be decoded" in w for w in reader.read(("Date,Narration,Debit\n13/03/2025,A\ufffd,5.00\n").encode("utf-16")).warnings)


# ---- 4. a zero mark only when no other cell holds an amount ----

def test_4_a_real_payment_is_not_a_zero_row():
    xs = [(380, "l"), (450, "l")]
    for z in ("0.00", "-"):
        q = [(40, 40, "Statement period 01/03/2025 to 31/03/2025")] + tab(60, [(40, "l"), (110, "l"), *xs], ("Date", "Narration", "Debit", "Credit"))
        for k, (d, n, v) in enumerate((("12/03/2025", "Shop", "250.00"), ("13/03/2025", "Tea", "1,200.00"), ("14/03/2025", "Rent", "45,000.00"))):
            q += tab(80 + 16 * k, [(40, "l"), (110, "l"), *xs], (d, n, v, z))
        ps = read(draw([q]))
        assert [r.amount for r in ps.rows] == [D("250.00"), D("1200.00"), D("45000.00")] or len(ps.rows) + len(ps.unread) == 3
        assert not any("zero" in w for w in ps.warnings)
    ps = read((P + HEAD + "13/03/2025,Tea 5.00,0.00,0.00\n").encode())
    assert ps.rows == [] and len(ps.unread) == 1  # an amount in another cell: not a zero row


# ---- 5. payments above the first recognised header ----

def test_5_lines_that_start_with_a_date_and_hold_a_number_above_the_table_are_reported():
    pre = P + "14/03/2025 Shop 250.00\n14/03/2025 Cafe,250.00\n14/03/2025,Bar,Rs.77.00\n14 Mar,Pub,55.00\n14/03/2025 Taxi 90\n"
    ps = read((pre + HEAD + "13/03/2025,Tea,10.00,\n").encode())
    assert len(ps.rows) == 1 and len(ps.unread) == 5
    ok = read(("Statement period 01/03/2025 to 31/03/2025\n01/03/2025 to 31/03/2025\nFrom 01/03/2025 To 31/03/2025\n" + HEAD
               + "13/03/2025,Tea,10.00,\n").encode())
    assert ok.unread == []


# ---- 6. exact footers only ----

def test_6_lines_that_start_like_a_footer_but_are_payments_are_reported():
    h = P + "Date,Narration,Ref No,Debit,Credit\n12/03/2025,Tea,,10.00,\n"
    for w in ("Statement fee Rs.250.00", "Statement charges 590", "Generated e-challan 777", "Page 3 printing charge 45",
              "End of month fee 1,250", "Registered Office rent 12000"):
        ps = read((h + f'"{w}",,,,\n').encode())
        assert len(ps.rows) == 1 and (len(ps.unread) == 1 or any("1 lines with figures" in x for x in ps.warnings)), w
    for ok in ("Page 3 of 5", "This is a computer generated statement", "Generated on 01-Apr-2025 10:15"):
        ps = read((h + f'"{ok}",,,,\n').encode())
        assert ps.unread == [] and not any("lines with figures" in x for x in ps.warnings), ok


# ---- 7. columns that nobody uses ----

def test_7_unused_columns_with_amounts_are_named():
    ps = read(b"Date,Description,Amount,Fee\n13/03/2025,Shop,-100.00,5.00\n14/03/2025,Pay,500.00,0.00\n")
    assert any("Fee" in w and "not used" in w for w in ps.warnings)


def test_7_failed_rows_are_left_out_with_a_count_and_odd_statuses_are_unread():
    h = "Date,Description,Debit,Credit,Status\n"
    ps = read((h + "13/03/2025,Paid to Shop,100.00,,SUCCESS\n14/03/2025,Paid to Cafe,70.00,,FAILED\n15/03/2025,Paid to Bar,20.00,,Declined\n"
               "16/03/2025,Paid to Pub,30.00,,REVERSED\n17/03/2025,Paid to Inn,40.00,,\n18/03/2025,Paid to Zoo,50.00,,pending\n").encode())
    assert [r.raw for r in ps.rows] == ["Paid to Shop", "Paid to Inn"]
    assert any("2 rows marked failed or declined were left out" in w for w in ps.warnings)
    assert len(ps.unread) == 2 and all("status" in u.reason.lower() for u in ps.unread)


def test_7_a_different_currency_is_reported():
    ps = read(b"Date,Description,Debit,Credit,Currency\n13/03/2025,Shop,100.00,,INR\n14/03/2025,Hotel,70.00,,USD\n15/03/2025,Bar,5.00,,INR\n")
    assert [r.raw for r in ps.rows] == ["Shop", "Bar"] and len(ps.unread) == 1 and "currency" in ps.unread[0].reason.lower()


# ---- 8. a mapping is not applied to a table with other columns ----

def test_8_a_later_table_with_other_columns_does_not_use_the_mapping():
    CC = [(40, "l"), (110, "l"), (400, "r"), (470, "r")]
    p = ([(40, 40, "Statement period 01/03/2025 to 31/03/2025")] + tab(60, CC, ("Date", "Narration", "Debit", "Credit"))
         + tab(80, CC, ("12/03/2025", "A", "50.00", "")) + tab(94, CC, ("13/03/2025", "B", "", "10.00"))
         + tab(134, CC, ("Date", "Narration", "Credit", "Debit")) + tab(150, CC, ("14/03/2025", "Salary", "900.00", "")))
    ps = read(draw([p]), mapping={"date": 0, "description": 1, "debit": 2, "credit": 3, "header_row": 1})
    assert [(r.raw, r.direction) for r in ps.rows] == [("A", "out"), ("B", "in"), ("Salary", "in")]


# ---- 9. page headers and notes do not flood unread ----

def _statement(pages, head, foot, wrap=True, n=18):
    C = [(40, "l"), (110, "l"), (400, "r"), (470, "r"), (550, "r")]
    H = ("Date", "Narration", "Debit", "Credit", "Balance")
    out, b, d = [], 100000, 0
    for p in range(pages):
        q, y = [], 40
        for line in head:
            q.append((40, y, line.replace("#", str(p + 1))))
            y += 14
        y += 14
        q += tab(y, C, H)
        y += 20
        for k in range(n):
            b -= 10
            q += tab(y, C, (f"{1 + d * 28 // (pages * n):02}/03/2025", f"UPI/PAY/SHOP{d}", "10.00", "", f"{b:,}.00"))
            if wrap:
                q.append((110, y + 10, f"REF 4123456{d:05}"))
            d += 1
            y += 28 if wrap else 18
        y += 40
        for line in foot:
            q.append((40, y, line.replace("#", str(p + 1))))
            y += 12
        out.append(q)
    return draw(out)


HEADLINES = ["Some Bank Limited", "Account No: XXXXXX4321", "Customer ID 99887766", "12 Some Road, Sometown 400001",
             "IFSC SOME0001234", "Statement period 01/03/2025 to 31/03/2025"]
FOOTLINES = ["Page # of 5", "Registered Office: 1 Main Road 400021", "Call 1800 123 4567 or visit the branch",
             "This is a computer generated statement"]
NOTES = ["Important: report errors within 15 days", "GSTIN 27ABCDE1234F1Z5", "Branch phone 022 1234 5678"]


def test_9_a_five_page_statement_with_page_headers_and_notes_has_almost_no_unread_lines():
    ps = read(_statement(5, HEADLINES, FOOTLINES + NOTES))
    assert len(ps.rows) == 90 and len(ps.unread) <= 1, [u.text for u in ps.unread][:5]
    assert any("lines with figures" in w and "for example" in w for w in ps.warnings)


ODD_PAYMENTS = [  # in a page's notes: each holds a payment and must be reported
    [(40, "14/03/2025"), (110, "Late fee"), (400, "9.00", "r")], [(110, "Charge of Rs.250.00 applied")],
    [(40, "14 Mar 2025 Annual fee 500")], [(400, "77.00", "r")], [(40, "Interest credited 12.50")],
]


def test_9_every_odd_line_that_holds_a_payment_is_still_reported():
    for k, extra in enumerate(ODD_PAYMENTS):
        pages = _statement(2, HEADLINES[:3], FOOTLINES[:1], True, 6)
        # put the odd line under the last row of page 1 by drawing a one-page statement instead
        C = [(40, "l"), (110, "l"), (400, "r"), (470, "r"), (550, "r")]
        q = [(40, 40, "Statement period 01/03/2025 to 31/03/2025")] + tab(60, C, ("Date", "Narration", "Debit", "Credit", "Balance"))
        q += tab(80, C, ("12/03/2025", "Tea", "10.00", "", "990.00"))
        q += [(e[0], 150, *e[1:]) for e in extra]
        q += [(40, 165, "Page 1 of 1")]
        data = draw([q])
        ps = read(data)
        # a row, or reported, or (a bare figure with nothing else) counted with its text in the warning: never dropped
        assert len(ps.rows) + len(ps.unread) >= 2 or any("lines with figures" in w for w in ps.warnings), (k, extra, ps.warnings)
        assert testaccount.check(data) == []


# ---- the short reference of a joined line ----

def test_a_short_reference_of_a_joined_line_is_kept_in_raw():
    ps = read((P + "Date,Narration,Ref No,Debit,Credit\n13/03/2025,Tea,,10.00,\n,more text,CHQ 45,,\n,even more,77,,\n").encode())
    assert len(ps.rows) == 1 and "CHQ 45" in ps.rows[0].raw and "77" in ps.rows[0].raw and ps.unread == []


# ---- the stricter test of the marks ----

def test_the_marks_check_is_stricter_about_heading_above_and_zero():
    data = (HEAD + "13/03/2025,Tea,10.00,\n14/03/2025,Zero,0.00,0.00\n").encode()
    doc = reader.read(data)
    result, grid, marks = generic.read_marked(doc)
    assert testaccount.verify(grid, marks, result) == []
    bad = list(marks)
    bad[1] = generic.HEADING  # a payment hidden as a heading
    assert any("heading" in x for x in testaccount.verify(grid, bad, result))
    bad = list(marks)
    bad[1] = generic.ABOVE
    assert any("above" in x for x in testaccount.verify(grid, bad, result))
    g2 = [list(r) for r in grid] + [["14/03/2025", "Real", "250.00", "0.00"]]
    m2 = list(marks) + [generic.ZERO]
    assert any("zero" in x for x in testaccount.verify(g2, m2, result))
