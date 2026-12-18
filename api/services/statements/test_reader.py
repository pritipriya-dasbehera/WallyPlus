import pytest

from . import reader, testkit
from .contract import MAX_BYTES, MAX_PAGES, StatementError


def grid(doc):
    return [list(r) for r in doc.grid]


def code(fn, *a, **k):
    with pytest.raises(StatementError) as e:
        fn(*a, **k)
    return e.value.code


def test_types_come_from_content_not_name():
    assert reader.sniff(testkit.pdf_bytes()) == "pdf"
    assert reader.sniff(testkit.csv_bytes()) == "csv"
    assert reader.sniff(testkit.xlsx_bytes()) == "xlsx"
    assert reader.sniff(testkit.xls_bytes()) == "xls"
    assert reader.sniff(testkit.html_xls_bytes()) == "html"


@pytest.mark.parametrize("make", [testkit.csv_bytes, testkit.xlsx_bytes, testkit.xls_bytes, testkit.html_xls_bytes])
def test_grids_hold_the_rows(make):
    doc = reader.read(make())
    assert doc.kind in ("csv", "xlsx", "xls", "html")
    assert ["Date", "Narration", "Debit", "Credit", "Balance"] in grid(doc)
    assert any(r[0] == "17/03/2025" and "1,23,456.78" in r for r in grid(doc))


def test_csv_delimiters_and_encodings():
    assert ["Date", "Narration", "Debit", "Credit", "Balance"] in grid(reader.read(testkit.csv_bytes(delimiter=";")))
    assert ["Date", "Narration", "Debit", "Credit", "Balance"] in grid(reader.read(testkit.csv_bytes(delimiter="\t")))
    latin = testkit.csv_bytes().replace(b"SWIGGY", "CAF\u00c9".encode("cp1252"))
    assert any("CAF\u00c9" in c for r in reader.read(latin).grid for c in r)


def test_pdf_words_have_positions():
    doc = reader.read(testkit.pdf_bytes())
    assert doc.kind == "pdf" and len(doc.pages) == 2
    words = [w for line in doc.pages[0] for w in line]
    date_word = next(w for w in words if w.text == "01/03/2025")
    assert 0 < date_word.x0 < date_word.x1 and date_word.top < date_word.bottom
    assert "Narration" in doc.text


def test_protected_pdf():
    pdf = testkit.pdf_bytes(password="s3cret")
    assert code(reader.read, pdf) == "password_needed"
    assert code(reader.read, pdf, "nope") == "password_wrong"
    assert reader.read(pdf, "s3cret").kind == "pdf"


def test_password_never_in_the_error():
    pdf = testkit.pdf_bytes(password="s3cret")
    with pytest.raises(StatementError) as e:
        reader.read(pdf, "tops3cretwrong")
    assert "s3cret" not in str(e.value) and "s3cret" not in repr(e.value.__dict__)


def test_pdf_without_text():
    assert code(reader.read, testkit.pdf_bytes(text=False)) == "no_text"


def test_damaged_and_unsupported_files():
    assert code(reader.read, b"%PDF-1.4 this is not really a pdf") == "unsupported"
    assert code(reader.read, testkit.xlsx_bytes()[:200]) == "unsupported"
    assert code(reader.read, testkit.xls_bytes()[:300]) == "unsupported"
    assert code(reader.read, b"") == "unsupported"
    assert code(reader.read, b"\x00\x01\x02\x03binary") == "unsupported"
    assert code(reader.read, b"PK\x03\x04" + b"\x00" * 50) == "unsupported"


def test_zip_that_is_not_a_spreadsheet():
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", "<x/>")
    assert code(reader.read, buf.getvalue()) == "unsupported"


def test_encrypted_excel_asks_for_a_password_and_says_plainly_when_it_cannot_open_it():
    data = reader._OLE + "EncryptedPackage".encode("utf-16-le") + b"\x00" * 100
    assert code(reader.read, data) == "unsupported"   # not a real protected workbook: said plainly, not guessed at
    with pytest.raises(StatementError) as e:   # a damaged or unsupported protection, with a password given
        reader.read(data, "invented-password")
    assert e.value.code == "unsupported" and "not supported" in e.value.message


def test_oversized_file():
    assert code(reader.read, b"a," * (MAX_BYTES // 2 + 1)) == "too_large"


def test_too_many_rows():
    big = ("Date,Narration,Debit\n" + "01/03/2025,x,1.00\n" * 20_001).encode()
    assert code(reader.read, big) == "too_large"


def test_too_many_pages():
    from reportlab.pdfgen import canvas
    import io
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for i in range(MAX_PAGES + 1):
        c.drawString(50, 700, f"page {i}")
        c.showPage()
    c.save()
    assert code(reader.read, buf.getvalue()) == "too_large"


def test_html_with_hostile_content_is_only_text():
    html = (b"<html><table><tr><td>Date</td><td><script>alert(1)</script>x &lt;b&gt;</td></tr></table>"
            b"<!DOCTYPE x [<!ENTITY e SYSTEM 'file:///etc/passwd'>]></html>")
    doc = reader.read(html)
    assert grid(doc) == [["Date", "x <b>"]]


def test_xlsx_dates_and_numbers_become_text():
    import io
    from datetime import datetime
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append([datetime(2025, 3, 7), 250.5, 1000.0, "text"])
    buf = io.BytesIO()
    wb.save(buf)
    assert grid(reader.read(buf.getvalue())) == [["2025-03-07", "250.5", "1000", "text"]]
