"""Builds invented statement files for the tests. Test-only: needs reportlab and xlwt.

Every name, number and amount here is made up.
"""
import io

# date, narration, debit, credit, balance. Oldest first, and the balances add up from an opening of 10,000.00.
ROWS = [
    ("01/03/2025", "UPI/DR/412345678901/SWIGGY/swiggy@okaxis/Payment", "250.00", "", "9,750.00"),
    ("02/03/2025", "NEFT-ABCDN12345-ACME CORP-SALARY", "", "50,000.00", "59,750.00"),
    ("15/03/2025", "ATM CASH WITHDRAWAL 4012XXXXXX1234", "5,000.00", "", "54,750.00"),
    ("17/03/2025", "UPI/DR/412345678902/GREEN GROCER/shop@ybl", "1,23,456.78", "", "-68,706.78"),
]
HEADER = ("Date", "Narration", "Debit", "Credit", "Balance")
OPENING = "10,000.00"


def csv_bytes(rows=ROWS, header=HEADER, preamble=(("Account Statement",), ("Opening Balance", OPENING)), delimiter=",", newest_first=False) -> bytes:
    import csv
    out = io.StringIO()
    w = csv.writer(out, delimiter=delimiter)
    for p in preamble:
        w.writerow(p)
    w.writerow(header)
    for r in (reversed(rows) if newest_first else rows):
        w.writerow(r)
    return out.getvalue().encode()


def pdf_bytes(rows=ROWS, header=HEADER, preamble=("Account Statement", "Account No: XXXXXX4321",
                                                   "Statement period: 01/03/2025 to 31/03/2025",
                                                   "Opening Balance 10,000.00"),
              password=None, wrap_first=False, per_page=3, footer=True, text=True, xs=(40, 110, 400, 470, 550),
              bold=False, notice=None, header_dx=0) -> bytes:
    """A statement PDF. `wrap_first` puts the end of the second narration on a second line, `per_page` makes
    page breaks that repeat the header, `password` protects it, `text=False` draws a rectangle only (a scan).
    `xs` are the left edges of the date and narration and the right edges of the three amount columns, `header_dx`
    moves the amount headers (a negative number gives left-aligned headers over right-aligned amounts), `bold`
    draws every amount twice at nearly the same spot, `notice` is a line of text far below the last row."""
    from reportlab.lib.pdfencrypt import StandardEncryption
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(595, 842), encrypt=StandardEncryption(password, strength=128) if password else None)
    if not text:
        c.rect(50, 50, 400, 600, fill=1)
        c.save()
        return buf.getvalue()
    rights = (None, None, 400, 470, 550)

    def head(y):
        c.setFont("Helvetica-Bold", 9)
        for i, (x, h) in enumerate(zip(xs, header)):
            if i >= 2 and header_dx:
                c.drawString(x + header_dx, y, h)
            else:
                (c.drawString if rights[i] is None else c.drawRightString)(x, y, h)
        c.setFont("Helvetica", 9)

    y = 800
    c.setFont("Helvetica", 9)
    for line in preamble:
        c.drawString(40, y, line)
        y -= 14
    y -= 10
    head(y)
    y -= 16
    n = 0
    for k, r in enumerate(rows):
        if n and n % per_page == 0:
            if footer:
                c.drawString(250, 40, f"Page {n // per_page} of {-(-len(rows) // per_page)}")
            c.showPage()
            c.setFont("Helvetica", 9)
            y = 800
            head(y)
            y -= 16
        desc = r[1]
        second = None
        if wrap_first and k == 1:  # the second narration has a space to break at
            cut = desc.rfind(" ")
            desc, second = desc[:cut], desc[cut + 1:]
        c.drawString(40, y, r[0])
        c.drawString(110, y, desc)
        for x, v in zip(xs[2:], r[2:]):
            if v:
                c.drawRightString(x, y, v)
                if bold:
                    c.drawRightString(x + 0.3, y, v)
        y -= 12
        if second:
            c.drawString(110, y, second)
            y -= 12
        y -= 4
        n += 1
    if notice:
        c.drawString(40, y - 120, notice)
    if footer:
        c.drawString(250, 40, f"Page {-(-len(rows) // per_page)} of {-(-len(rows) // per_page)}")
    c.save()
    return buf.getvalue()


def xls_bytes(rows=ROWS, header=HEADER) -> bytes:
    import xlwt
    wb = xlwt.Workbook()
    ws = wb.add_sheet("Statement")
    ws.write(0, 0, "Account Statement")
    ws.write(1, 0, "Opening Balance")
    ws.write(1, 1, OPENING)
    for j, h in enumerate(header):
        ws.write(2, j, h)
    for i, r in enumerate(rows):
        for j, v in enumerate(r):
            ws.write(3 + i, j, v)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def xlsx_bytes(rows=ROWS, header=HEADER) -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["Account Statement"])
    ws.append(["Opening Balance", OPENING])
    ws.append(list(header))
    for r in rows:
        ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def html_xls_bytes(rows=ROWS, header=HEADER) -> bytes:
    """What many banks call .xls: an HTML table."""
    def tr(cells, tag="td"):
        return "<tr>" + "".join(f"<{tag}>{c}</{tag}>" for c in cells) + "</tr>"
    body = tr(["Account Statement"]) + tr(["Opening Balance", OPENING]) + tr(header, "th") + "".join(tr(r) for r in rows)
    return f"<html><body><table>{body}</table></body></html>".encode()
