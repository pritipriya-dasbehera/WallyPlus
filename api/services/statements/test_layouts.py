"""Realistic layouts, each with the exact result expected. Written before the round 2 fixes, to see them fail.

Two things matter for each: ordinary layouts read completely (nothing unread, no needless question), and nothing is
wrong or missing without a notice. Every name, number and amount is invented. Run `pytest -s -k table` for the table.
"""
import io
from decimal import Decimal as D

import pytest
from reportlab.pdfgen import canvas

from . import testaccount
from . import read_statement_direct as _read


def read(data, *a, **k):
    """These tests are about the generic reader, so bank plugins in other folders must not take the files."""
    k.setdefault("parser", "generic")
    return testaccount.record(data, _read(data, *a, **k))

from .contract import NeedsMapping

RESULTS = []


def draw(pages, size=8):
    """pages: lists of (x, y_from_top, text[, "r"]). A tiny drawing language for statement layouts."""
    b = io.BytesIO()
    c = canvas.Canvas(b, pagesize=(595, 842))
    for p in pages:
        c.setFont("Helvetica", size)
        for it in p:
            x, y, t = it[:3]
            (c.drawRightString if len(it) > 3 and it[3] == "r" else c.drawString)(x, 842 - y, t)
        c.showPage()
    c.save()
    return b.getvalue()


def tab(y, cols, vals):
    return [(x, y, v, a) for (x, a), v in zip(cols, vals) if v]


def expect(name, ps, rows, unread=0, ask=False, status=None, refs=None, **extra):
    """rows: [(iso date, amount, direction)]. Records one line for the table."""
    assert not isinstance(ps, NeedsMapping), f"{name}: needs mapping: {ps.reason}"
    got = [(r.date.isoformat(), r.amount, r.direction) for r in ps.rows]
    ok = got == [(d, D(a), x) for d, a, x in rows] and len(ps.unread) == unread and ps.needs_direction == ask
    ok = ok and (status is None or ps.balance.status == status)
    RESULTS.append((name, "ok" if ok else "FAIL"))
    assert got == [(d, D(a), x) for d, a, x in rows], (name, got, [u.text for u in ps.unread], ps.warnings)
    assert len(ps.unread) == unread, (name, [(u.text, u.reason) for u in ps.unread])
    assert ps.needs_direction == ask, (name, "needs_direction", ps.needs_direction)
    if status:
        assert ps.balance.status == status, (name, ps.balance)
    for i, want in (refs or {}).items():
        assert want in ps.rows[i].refs, (name, i, ps.rows[i].refs)
    for k, v in extra.items():
        assert getattr(ps.balance, k) == v, (name, k, getattr(ps.balance, k))
    return ps


# ---------------------------------------------------------------- bank PDFs

C1 = [(30, "l"), (75, "l"), (290, "l"), (370, "l"), (460, "r"), (520, "r"), (580, "r")]
H1 = ("Date", "Narration", "Chq./Ref.No.", "Value Dt", "Withdrawal Amt.", "Deposit Amt.", "Closing Balance")


def bank_a(summary=True):
    p = [(30, 40, "Account No : 50100012345678"), (30, 52, "Statement From : 01/03/2025 To : 31/03/2025")] + tab(80, C1, H1)
    p += tab(94, C1, ("03/03/25", "UPI-CORNER SHOP-shop@okbank-", "0000412345678901", "03/03/25", "250.00", "", "9,750.00"))
    p += [(75, 103, "412345678901-PAYMENT")]
    p += tab(122, C1, ("05/03/25", "NEFT CR-ACME CORP-SALARY", "N065251234567890", "05/03/25", "", "50,000.00", "59,750.00"))
    p += tab(138, C1, ("15/03/25", "ATW-4012XXXXXX1234-TOWN", "0000000000004512", "15/03/25", "5,000.00", "", "54,750.00"))
    if summary:
        p += [(30, 170, "STATEMENT SUMMARY :-"), (30, 182, "Opening Balance"), (150, 182, "Dr Count"), (220, 182, "Cr Count"),
              (300, 182, "Debits"), (380, 182, "Credits"), (480, 182, "Closing Bal")]
        p += [(30, 194, "10,000.00"), (150, 194, "2"), (220, 194, "1"), (300, 194, "5,250.00"), (380, 194, "50,000.00"),
              (480, 194, "54,750.00")]
        p += [(30, 210, "Generated On: 01-Apr-2025 10:15"), (30, 222, "Registered Office Address: 1 Some Road, Town 400001")]
    return draw([p], 7)


BANK_A = [("2025-03-03", "250.00", "out"), ("2025-03-05", "50000.00", "in"), ("2025-03-15", "5000.00", "out")]


BANK_B = [("2025-03-01", "250.00", "out"), ("2025-03-05", "50000.00", "in"), ("2025-03-15", "5000.00", "out")]


def test_table_bank_a_ref_column_dd_mm_yy_summary_block():
    expect("PDF bank A: ref column, dd/mm/yy, summary block", read(bank_a()), BANK_A,
           status="not_checked", refs={0: "412345678901"}, verified=2, rest_ok=True)


def test_table_bank_a_without_summary():
    expect("PDF bank A: same without summary", read(bank_a(False)), BANK_A, status="not_checked", rest_ok=True)


C2 = [(30, "l"), (90, "l"), (150, "l"), (320, "l"), (440, "r"), (500, "r"), (570, "r")]
H2 = ("Txn Date", "Value Date", "Description", "Ref No./Cheque No.", "Debit", "Credit", "Balance")


def test_table_bank_b_cheque_column_beside_debit_and_1_mar_2025_dates():
    p = [(30, 40, "Account Number : 00000012345678901"), (30, 52, "Opening Balance as on 1 Mar 2025 : 10,000.00")]
    p += tab(80, C2, H2)
    p += tab(94, C2, ("1 Mar 2025", "1 Mar 2025", "TO TRANSFER-UPI/DR/412345678901", "412345678901", "250.00", "", "9,750.00"))
    p += [(150, 103, "/CORNER SHOP/OKB/shop@okbank--")]
    p += tab(122, C2, ("5 Mar 2025", "5 Mar 2025", "BY TRANSFER-NEFT ACME", "123456", "", "50,000.00", "59,750.00"))
    p += tab(138, C2, ("15 Mar 2025", "15 Mar 2025", "CHQ PAID TO LANDLORD", "000451", "5,000.00", "", "54,750.00"))
    expect("PDF bank B: cheque col beside debit, 1 Mar 2025", read(draw([p])), BANK_B, status="ok", refs={0: "412345678901"})


C3 = [(30, "l"), (90, "l"), (140, "l"), (390, "r"), (450, "r"), (520, "r"), (540, "l")]
H3 = ("Tran Date", "Chq No", "Particulars", "Debit", "Credit", "Balance", "Init.Br")


def test_table_bank_c_branch_column_after_balance_totals_and_opening_rows():
    p = [(30, 40, "Statement of Account No - 912010012345678 for the period (From : 01-03-2025 To : 31-03-2025)")]
    p += tab(80, C3, H3) + [(140, 92, "OPENING BALANCE"), (520, 92, "10,000.00", "r")]
    p += tab(106, C3, ("03-03-2025", "", "UPI/P2M/412345678901/CORNER SHOP/", "250.00", "", "9,750.00", "248"))
    p += tab(122, C3, ("15-03-2025", "", "NEFT/ACME CORP/SALARY", "", "50,000.00", "59,750.00", "248"))
    p += [(140, 140, "TRANSACTION TOTAL"), (390, 140, "250.00", "r"), (450, 140, "50,000.00", "r"),
          (140, 152, "CLOSING BALANCE"), (520, 152, "59,750.00", "r")]
    ps = expect("PDF bank C: branch col, opening/total/closing rows", read(draw([p])),
                [("2025-03-03", "250.00", "out"), ("2025-03-15", "50000.00", "in")], status="ok")
    assert ps.opening == D("10000.00") and ps.closing == D("59750.00")


C4 = [(30, "l"), (60, "l"), (120, "l"), (190, "l"), (240, "l"), (440, "r"), (500, "r"), (570, "r")]


def test_table_bank_d_two_line_header_serial_numbers_dashes_and_zero_amounts():
    p = tab(80, C4, ("S No.", "Value Date", "Transaction", "Cheque", "Transaction Remarks", "Withdrawal", "Deposit", "Balance"))
    p += tab(89, C4, ("", "", "Date", "Number", "", "Amount (INR)", "Amount (INR)", "(INR)"))
    p += tab(106, C4, ("1", "03/03/2025", "03/03/2025", "-", "UPI/412345678901/Corner Shop", "250.00", "0.00", "9,750.00"))
    p += tab(122, C4, ("2", "15/03/2025", "15/03/2025", "-", "NEFT-ACME CORP", "0.00", "50,000.00", "59,750.00"))
    expect("PDF bank D: two-line header, serial no, zero amounts", read(draw([p])),
           [("2025-03-03", "250.00", "out"), ("2025-03-15", "50000.00", "in")], status="not_checked", rest_ok=True)


C5 = [(30, "l"), (90, "l"), (330, "l"), (480, "r"), (570, "r")]


def test_table_bank_e_amounts_with_dr_cr_in_brackets():
    p = tab(80, C5, ("Date", "Narration", "Chq/Ref No", "Withdrawal (Dr)/ Deposit (Cr)", "Balance"))
    p += tab(96, C5, ("03-03-2025", "UPI/CORNER SHOP/412345678901", "UPI-412345678901", "250.00(Dr)", "9,750.00(Cr)"))
    p += tab(112, C5, ("15-03-2025", "SALARY ACME", "NEFT-1234", "50,000.00(Cr)", "59,750.00(Cr)"))
    expect("PDF bank E: 50.00(Dr) marks", read(draw([p])), [("2025-03-03", "250.00", "out"), ("2025-03-15", "50000.00", "in")],
           status="not_checked", refs={0: "412345678901"})


def test_table_bank_f_narration_wrapped_over_three_lines_below_the_date_line():
    C = [(40, "l"), (110, "l"), (400, "r"), (470, "r"), (550, "r")]
    H = ("Date", "Narration", "Debit", "Credit", "Balance")
    p = [(40, 40, "Statement period 01/03/2025 to 31/03/2025"), (40, 50, "Opening Balance 1,000.00")] + tab(70, C, H)
    p += tab(90, C, ("03/03/2025", "UPI/DR/412345678901/ALPHA", "50.00", "", "950.00"))
    p += [(110, 99, "SHOP IN TOWN"), (110, 108, "PAYMENT FOR GOODS"), (110, 117, "ref 12")]
    p += tab(140, C, ("15/03/2025", "Tea", "10.00", "", "940.00"))
    ps = expect("PDF bank F: narration over 3 lines below", read(draw([p])),
                [("2025-03-03", "50.00", "out"), ("2025-03-15", "10.00", "out")], status="ok", refs={0: "412345678901"})
    assert ps.rows[0].raw == "UPI/DR/412345678901/ALPHA SHOP IN TOWN PAYMENT FOR GOODS ref 12"


def test_table_bank_g_narration_above_and_below_the_date_line_is_reported_not_guessed():
    C = [(40, "l"), (110, "l"), (400, "r"), (470, "r"), (550, "r")]
    H = ("Date", "Narration", "Debit", "Credit", "Balance")
    p = tab(60, C, H) + [(110, 78, "UPI/DR/412345678901/")] + tab(84, C, ("01/03/2025", "", "50.00", "", "950.00"))
    p += [(110, 90, "Alpha"), (110, 106, "UPI/DR/412345678902/")] + tab(112, C, ("02/03/2025", "", "10.00", "", "940.00"))
    p += [(110, 118, "Beta")]
    ps = read(draw([p], 9))
    assert [(r.amount, r.direction) for r in ps.rows] == [(D("50.00"), "out"), (D("10.00"), "out")]
    # No row gets the other row's reference, and the lines that cannot be placed are reported.
    assert all(not r.refs or r.refs == ["412345678901"] and i == 0 or r.refs == ["412345678902"] and i == 1
               for i, r in enumerate(ps.rows))
    assert not ps.rows[0].refs or "412345678902" not in ps.rows[0].refs
    # the line above the first row has digits but no date or amount: it is counted, with its text shown in the warning
    assert len(ps.unread) >= 1 and any("lines with figures" in w for w in ps.warnings)
    RESULTS.append(("PDF bank G: narration around the date line", "ok"))


# ---------------------------------------------------------------- card PDFs

C6 = [(30, "l"), (110, "l"), (560, "r")]


def card(*rows, extra=()):
    p = [(30, 40, "Card No: 4012 XXXX XXXX 1234"), (30, 52, "Payment Due Date 05/04/2025   Total Dues 1,349.00   Minimum 200.00")]
    p += tab(80, C6, ("Date", "Transaction Description", "Amount (in Rs.)"))
    for i, r in enumerate(rows):
        p += tab(94 + 12 * i, C6, r)
    return draw([p + list(extra)])


def test_table_card_unmarked_purchases_and_cr_payment_with_a_space():
    pdf = card(("03/03/2025", "CORNER SHOP TOWN", "1,250.00"), ("13/03/2025", "PAYMENT RECEIVED THANK YOU", "5,000.00 Cr"),
               ("14/03/2025", "CAFE TOWN", "99.00"))
    ps = expect("PDF card: unmarked purchases, '5,000.00 Cr'", read(pdf), [("2025-03-03", "1250.00", ""), ("2025-03-13", "5000.00", "in"),
                                                                       ("2025-03-14", "99.00", "")], ask=True)
    expect("PDF card: same, user says unmarked = out", read(pdf, unmarked="out"),
           [("2025-03-03", "1250.00", "out"), ("2025-03-13", "5000.00", "in"), ("2025-03-14", "99.00", "out")])


def test_table_card_payment_with_a_minus_proves_only_that_it_is_the_opposite():
    pdf = card(("03/03/2025", "CORNER SHOP TOWN", "1,250.00"), ("13/03/2025", "PAYMENT RECEIVED", "- 5,000.00"),
               ("14/03/2025", "CAFE TOWN", "99.00"))
    expect("PDF card: spaced minus, both groups empty", read(pdf), [("2025-03-03", "1250.00", ""), ("2025-03-13", "5000.00", ""),
                                                                 ("2025-03-14", "99.00", "")], ask=True)
    expect("PDF card: one answer sets both groups", read(pdf, unmarked="out"),
           [("2025-03-03", "1250.00", "out"), ("2025-03-13", "5000.00", "in"), ("2025-03-14", "99.00", "out")])


def test_table_card_every_amount_has_a_minus_asks_what_a_minus_means():
    pdf = card(("03/03/2025", "CORNER SHOP TOWN", "-1,250.00"), ("14/03/2025", "CAFE TOWN", "-99.00"))
    ps = expect("PDF card: all amounts have a minus", read(pdf), [("2025-03-03", "1250.00", ""), ("2025-03-14", "99.00", "")], ask=True)
    assert ps.direction_question == "minus"
    expect("PDF card: answer = what a minus means", read(pdf, unmarked="out"),
           [("2025-03-03", "1250.00", "out"), ("2025-03-14", "99.00", "out")])


# ---------------------------------------------------------------- UPI app PDFs

C7 = [(30, "l"), (130, "l"), (400, "l"), (560, "r")]


def upi_a():
    def ph(y, d, t, w, ty, a, tid, utr, by):
        return tab(y, C7, (d, w, ty, a)) + [(30, y + 12, t), (130, y + 12, "Transaction ID " + tid),
                                           (130, y + 24, "UTR No. " + utr), (130, y + 36, by)]
    p = [(30, 40, "Transaction Statement for 9XXXXXXXX0"), (30, 52, "01 Mar, 2025 - 31 Mar, 2025")]
    p += tab(80, C7, ("Date", "Transaction Details", "Type", "Amount"))
    p += ph(100, "Mar 07, 2025", "02:15 pm", "Paid to Corner Shop", "DEBIT", "Rs. 250", "T2503071234567890", "412345678901", "Paid by XXXXXX1234")
    p += ph(150, "Mar 13, 2025", "09:05 am", "Received from Ann", "CREDIT", "Rs. 900", "T2503131234567890", "412345678902", "Credited to XXXXXX1234")
    return draw([p])


def test_table_upi_app_with_type_column_time_line_and_utr():
    expect("PDF UPI app A: type column, time line, UTR", read(upi_a()), [("2025-03-07", "250", "out"), ("2025-03-13", "900", "in")],
           refs={0: "412345678901", 1: "412345678902"})


def test_table_upi_app_without_type_column_uses_paid_to_and_received_from():
    C8 = [(30, "l"), (130, "l"), (560, "r")]

    def gp(y, d, t, w, a, utr, by):
        return tab(y, C8, (d, w, a)) + [(30, y + 12, t), (130, y + 12, "UPI Transaction ID: " + utr), (130, y + 24, by)]
    p = [(30, 40, "Transaction statement period 01 March 2025 - 31 March 2025")] + tab(80, C8, ("Date & time", "Transaction details", "Amount"))
    p += gp(100, "07 Mar, 2025", "02:15 PM", "Paid to Corner Shop", "Rs.250", "412345678901", "Paid by Some Bank 1234")
    p += gp(140, "13 Mar, 2025", "09:05 AM", "Received from Ann", "Rs.900", "412345678902", "Paid to Some Bank 1234")
    expect("PDF UPI app B: no type, Paid to / Received from", read(draw([p])),
           [("2025-03-07", "250", "out"), ("2025-03-13", "900", "in")], refs={0: "412345678901"})


# ---------------------------------------------------------------- CSV and Excel

HEAD = "Txn Date,Value Date,Description,Ref No./Cheque No.,Debit,Credit,Balance\n"
BODY = ('1 Mar 2025,1 Mar 2025,UPI/DR/412345678901/CORNER SHOP,412345678901,250.00,,"9,750.00"\n'
        '5 Mar 2025,5 Mar 2025,NEFT ACME,123456,,"50,000.00","59,750.00"\n'
        '15 Mar 2025,15 Mar 2025,CHQ LANDLORD,000451,"5,000.00",,"54,750.00"\n')


def test_table_csv_bank_with_and_without_a_printed_opening_balance():
    expect("CSV bank: opening printed", read(('Opening Balance,"10,000.00"\n' + HEAD + BODY).encode()), BANK_B, status="ok")
    expect("CSV bank: no opening printed", read((HEAD + BODY).encode()), BANK_B, status="not_checked", verified=2, rest_ok=True)


def test_table_xlsx_bank_with_and_without_opening():
    from openpyxl import Workbook

    def book(opening):
        wb = Workbook()
        ws = wb.active
        if opening:
            ws.append(["Opening Balance", 10000.0])
        ws.append(HEAD.strip().split(","))
        for r in ((1, 250.0, None, 9750.0), (5, None, 50000.0, 59750.0), (15, 5000.0, None, 54750.0)):
            ws.append([f"{r[0]} Mar 2025", f"{r[0]} Mar 2025", "X", "", r[1], r[2], r[3]])
        b = io.BytesIO()
        wb.save(b)
        return b.getvalue()
    expect("Excel bank: opening printed", read(book(True)), BANK_B, status="ok")
    expect("Excel bank: no opening printed", read(book(False)), BANK_B, status="not_checked", rest_ok=True)


def test_table_csv_card_and_upi_app():
    csv = "Date,Transaction Description,Amount (in Rs.)\n03/03/2025,Shop,1250.00\n13/03/2025,Payment,5000.00 Cr\n"
    expect("CSV card: unmarked + Cr", read(csv.encode()), [("2025-03-03", "1250.00", ""), ("2025-03-13", "5000.00", "in")], ask=True)
    csv = ('Date,Transaction Details,Type,Transaction ID,UTR,Amount\n"Mar 07, 2025 02:15 pm",Paid to Corner Shop,DEBIT,T250307,412345678901,₹250\n'
           '"Mar 13, 2025 09:05 am",Received from Ann,CREDIT,T250313,412345678902,₹900\n')
    expect("CSV UPI app: type column", read(csv.encode()), [("2025-03-07", "250", "out"), ("2025-03-13", "900", "in")])


def test_table_payees_that_look_like_headings():
    csv = ("Date,Narration,Debit,Credit,Balance\nOpening Balance,,,,3000.00\n01/03/2025,TOTAL ENERGIES FUEL,1500.00,,1500.00\n"
           "13/03/2025,CF Fitness Club,900.00,,600.00\n14/03/2025,SHOP NUMBER 12,50.00,,550.00\n15/03/2025,Statement fee,10.00,,540.00\n"
           "16/03/2025,BF Traders,40.00,,500.00\n")
    expect("CSV payees Total / CF / SHOP NUMBER 12 / Statement fee / BF", read(csv.encode()),
           [("2025-03-01", "1500.00", "out"), ("2025-03-13", "900.00", "out"), ("2025-03-14", "50.00", "out"),
            ("2025-03-15", "10.00", "out"), ("2025-03-16", "40.00", "out")], status="ok")


def test_table_payees_in_a_pdf_with_numbers_in_the_narration():
    C = [(40, "l"), (110, "l"), (400, "r"), (470, "r"), (550, "r")]
    p = tab(60, C, ("Date", "Narration", "Debit", "Credit", "Balance")) + [(110, 70, "x")][:0]
    names = ["TOTAL ENERGIES", "CF Fitness Club", "SHOP NUMBER 12", "Statement fee", "SHOP IN TOWN 12"]
    bal = 1000
    for i, n in enumerate(names):
        bal -= 10
        p += tab(80 + 14 * i, C, (f"{i + 1:02d}/03/2025", n, "10.00", "", f"{bal}.00"))
    expect("PDF payees with numbers in the narration", read(draw([p], 9)),
           [(f"2025-03-{i + 1:02d}", "10.00", "out") for i in range(5)], status="not_checked", rest_ok=True)


def test_table_placeholder_cells_and_signed_debit_columns():
    csv = "Date,Narration,Debit,Credit,Balance\n03/03/2025,A,50.00,-,950.00\n13/03/2025,B,-,60.00,1010.00\n14/03/2025,C,NIL,NA,1010.00\n"
    expect("CSV placeholders - / NIL / NA (a row with no amount is skipped)", read(csv.encode()),
           [("2025-03-03", "50.00", "out"), ("2025-03-13", "60.00", "in")], unread=0)
    csv = "Date,Narration,Debit,Credit,Balance\n03/03/2025,A,-50.00,,950.00\n13/03/2025,B,,60.00,1010.00\n14/03/2025,C,-10.00,,1000.00\n"
    expect("CSV debit column all negative", read(csv.encode()), [("2025-03-03", "50.00", "out"), ("2025-03-13", "60.00", "in"),
                                                                 ("2025-03-14", "10.00", "out")])
    csv = "Date,Narration,Debit,Credit,Balance\n03/03/2025,A,50.00 Dr,,950.00 Cr\n13/03/2025,B,,60.00 Cr,1010.00 Cr\n"
    expect("CSV debit column with Dr marks", read(csv.encode()), [("2025-03-03", "50.00", "out"), ("2025-03-13", "60.00", "in")])
    csv = "Date,Narration,Amount,Balance\n03/03/2025,A,50.00(Dr),950.00(Cr)\n13/03/2025,B,60.00(Cr),1010.00(Cr)\n"
    expect("CSV 50.00(Dr) / 60.00(Cr)", read(csv.encode()), [("2025-03-03", "50.00", "out"), ("2025-03-13", "60.00", "in")])


# ---------------------------------------------------------------- notices: nothing wrong or missing quietly

def test_table_a_wrapped_reference_is_not_a_payment_of_412_billion():
    C = [(40, "l"), (110, "l"), (400, "r"), (470, "r"), (550, "r")]
    H = ("Date", "Narration", "Debit", "Credit", "Balance")
    base = [(40, 40, "Statement period 01/03/2025 to 31/03/2025")] + tab(60, C, H)
    p = base + tab(80, C, ("03/03/2025", "NEFT transfer to the corner shop in town for", "50.00", "", "950.00"))
    p += [(110, 90, "invoice and delivery to the other address in 412345678901")]
    p += tab(104, C, ("13/03/2025", "Tea", "10.00", "", "940.00"))
    ps = expect("PDF wrapped line ending in a 12-digit number", read(draw([p])),
                [("2025-03-03", "50.00", "out"), ("2025-03-13", "10.00", "out")], status="not_checked")
    assert "412345678901" in ps.rows[0].refs


def test_table_undated_lines_with_an_amount_are_reported():
    csv = ("Date,Narration,Debit,Credit\n13/03/2025,Tea,10.00,\n,Statement fee,99.00,\n,Late charge of Rs 590.00 applied,,\n"
           ",End of month charge,5.00,\n")
    ps = read(csv.encode())
    # Without a balance of their own that follows from the row above, undated lines are never rows: they are reported
    assert [r.amount for r in ps.rows] == [D("10.00")] and len(ps.unread) == 3
    assert not any("took the date" in w for w in ps.warnings)
    RESULTS.append(("CSV undated lines with amounts", "ok"))


def test_table_rows_before_the_first_recognised_header_are_reported():
    csv = "Posted,What,Debit\n03/03/2025,Lost one,500.00\n04/03/2025,Lost two,600.00\nDate,Narration,Debit,Credit\n13/03/2025,Tea,10.00,\n"
    ps = read(csv.encode())
    assert len(ps.rows) == 1 and len(ps.unread) == 2
    RESULTS.append(("CSV rows before the first header", "ok"))


def test_table_summary():
    print()
    for n, r in RESULTS:
        print(f"{r:5} {n}")
    assert all(r == "ok" for _, r in RESULTS)
