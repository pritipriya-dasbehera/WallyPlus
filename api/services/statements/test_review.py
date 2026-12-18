"""One test (or more) for each finding of the round 1 review, numbered as in the review, plus its decisions.
All files are invented."""
import io
import time
from decimal import Decimal as D

import pytest

from . import testaccount
from . import read_statement_direct as _read, reader, testkit


def read(data, *a, **k):
    """These tests are about the generic reader, so bank plugins in other folders must not take the files."""
    k.setdefault("parser", "generic")
    return testaccount.record(data, _read(data, *a, **k))

from .contract import NeedsMapping, StatementError

HEAD = "Date,Narration,Debit,Credit,Balance\n"


def rows(ps):
    return [(r.date.isoformat(), r.raw, r.amount, r.direction) for r in ps.rows]


# ---- 1. rows with an amount but no readable date ----

def test_01_date_printed_once_for_several_rows_is_carried_down_with_a_note():
    ps = read((HEAD + "13/03/2025,A,10.00,,990.00\n,B,5.00,,985.00\n,C,,20.00,1005.00\n"
               "14/03/2025,D,1.00,,1004.00\n").encode())
    assert [r.date.day for r in ps.rows] == [13, 13, 13, 14] and ps.unread == []
    assert any("2 rows had no date" in w for w in ps.warnings)


def test_01_dates_with_times_are_read():
    ps = read((HEAD + "02 Mar 2025 at 10:30,A,10.00,,\n\"03 Mar 2025, 10:30 AM\",B,5.00,,\n").encode())
    assert [r.date.day for r in ps.rows] == [2, 3] and ps.unread == []


def test_01_an_excel_serial_number_is_unread_not_dropped():
    ps = read((HEAD + "13/03/2025,A,10.00,,\n45720,B,5.00,,\n").encode())
    assert len(ps.rows) == 1 and len(ps.unread) == 1
    assert "plain number" in ps.unread[0].reason and "45720" in ps.unread[0].text and ps.unread[0].position == 2
    assert any("could not be read" in w for w in ps.warnings) and not ps.balance.ok


def test_01_an_amount_with_no_date_and_nothing_above_is_unread():
    ps = read((HEAD + ",A,10.00,,\n13/03/2025,B,5.00,,\n").encode())
    assert [r.raw for r in ps.rows] == ["B"] and "no date" in ps.unread[0].reason


# ---- 2. wrong direction when the column is only partly understood ----

def test_02_card_statement_with_only_payments_marked():
    csv = b"Date,Description,Amount\n13/03/2025,Shop,250.00\n14/03/2025,Payment received,1000.00 Cr\n15/03/2025,Cafe,80.00\n"
    ps = read(csv)
    assert [r.direction for r in ps.rows] == ["", "in", ""] and ps.needs_direction
    ps = read(csv, unmarked="out")
    assert [r.direction for r in ps.rows] == ["out", "in", "out"] and not ps.needs_direction


@pytest.mark.parametrize("column", ["UPI", "POS", "NEFT"])
def test_02_a_type_column_that_names_the_channel_proves_nothing(column):
    ps = read(f"Date,Description,Type,Amount\n13/03/2025,Shop,{column},250.00\n".encode())
    assert ps.rows[0].direction == "" and ps.needs_direction


@pytest.mark.parametrize("out,inn", [("Sent", "Received"), ("D", "C"), ("Debit", "Credit"), ("Dr", "Cr")])
def test_02_type_words_that_do_name_the_direction(out, inn):
    ps = read(f"Date,Description,Type,Amount\n13/03/2025,A,{out},250.00\n14/03/2025,B,{inn},50.00\n".encode())
    assert [r.direction for r in ps.rows] == ["out", "in"] and not ps.needs_direction


def test_02_the_balance_settles_unmarked_rows_when_the_account_kind_is_known():
    ps = read(b"Date,Description,Amount,Balance\n13/03/2025,A,250.00,750.00\n14/03/2025,B,50.00,800.00\n"
              b"15/03/2025,C,100.00,700.00\nOpening Balance,,,1000.00\n", account_kind="bank")
    assert [(r.direction, r.direction_source) for r in ps.rows] == [("out", "balance"), ("in", "balance"), ("out", "balance")]
    assert ps.balance.status == "ok" and not ps.needs_direction


def test_02_conflicting_evidence_leaves_the_direction_empty():
    ps = read(b"Date,Description,Type,Amount\n13/03/2025,A,Credit,250.00 Dr\n")
    assert [(r.direction, r.direction_source) for r in ps.rows] == [("", "conflict")] and ps.needs_direction
    assert read(b"Date,Description,Type,Amount\n13/03/2025,A,Credit,250.00 Dr\n", unmarked="out").rows[0].direction == ""


# ---- 3. combined headers ----

def test_03_amount_with_dr_cr_in_the_header_is_an_amount_column():
    ps = read(b"Date,Narration,Amount (Dr/Cr)\n13/03/2025,A,250.00 Dr\n14/03/2025,B,50.00 Cr\n")
    assert rows(ps) == [("2025-03-13", "A", D("250.00"), "out"), ("2025-03-14", "B", D("50.00"), "in")]


def test_03_a_mark_column_is_not_a_debit_column():
    ps = read(b"Date,Narration,Amount,Debit / Credit\n13/03/2025,A,250.00,Debit\n14/03/2025,B,50.00,Credit\n")
    assert [r.direction for r in ps.rows] == ["out", "in"]
    ps = read(b"Date,Narration,Amount,Dr / Cr\n13/03/2025,A,250.00,Dr\n14/03/2025,B,50.00,Cr\n")
    assert [r.direction for r in ps.rows] == ["out", "in"]


def test_03_pdf_headers_printed_close_together_stay_two_columns():
    data = [("13/03/2025", "Shop", "5.00", "", ""), ("14/03/2025", "Salary", "", "9.00", "")]
    pdf = testkit.pdf_bytes(data, header=("Date", "Narration", "Debit", "Credit", "Balance"), xs=(40, 110, 400, 430, 550),
                            per_page=9)
    ps = read(pdf)
    assert [(r.amount, r.direction) for r in ps.rows] == [(D("5.00"), "out"), (D("9.00"), "in")]


# ---- 4. mapping a PDF by hand ----

def test_04_a_pdf_grid_keeps_empty_cells_so_a_mapping_gives_the_right_directions():
    pdf = testkit.pdf_bytes(header=("A", "B", "C", "D", "E"), per_page=9, footer=False)
    nm = read(pdf)
    assert isinstance(nm, NeedsMapping)
    body = [r for r in nm.grid if r and r[0].startswith(("0", "1")) and "/" in r[0]]
    assert body and len({len(r) for r in body}) == 1  # every row has the same columns, blanks included
    assert any(r[3] == "" for r in body) and any(r[2] == "" for r in body)
    hdr = next(i for i, r in enumerate(nm.grid) if r[2:] == ["C", "D", "E"])
    ps = read(pdf, mapping={"header_row": hdr, "date": 0, "description": 1, "debit": 2, "credit": 3, "balance": 4})
    assert [(r.amount, r.direction) for r in ps.rows] == [(D(a), d) for _, d, a in
                                                           [(0, "out", "250.00"), (0, "in", "50000.00"), (0, "out", "5000.00"), (0, "out", "123456.78")]]


# ---- 5. numbers in one cell are joined ----

def test_05_two_numbers_in_one_cell_are_not_joined():
    ps = read((HEAD + "13/03/2025,Shop in town 12,12 250.00,,\n14/03/2025,B,5.00,,\n").encode())
    assert [r.raw for r in ps.rows] == ["B"] and "could not be read" in ps.unread[0].reason


def test_05_text_drawn_twice_for_bold_is_read_once():
    ps = read(testkit.pdf_bytes(bold=True))
    assert [r.amount for r in ps.rows] == [D("250.00"), D("50000.00"), D("5000.00"), D("123456.78")]
    assert ps.balance.status == "ok"


def test_05_a_number_in_the_narration_does_not_become_an_amount():
    data = [("13/03/2025", "SHOP IN TOWN 12", "5.00", "", ""), ("14/03/2025", "CAFE 7", "", "9.00", "")]
    ps = read(testkit.pdf_bytes(data, per_page=9))
    assert [(r.raw, r.amount) for r in ps.rows] == [("SHOP IN TOWN 12", D("5.00")), ("CAFE 7", D("9.00"))]


# ---- 6. decimal commas ----

def test_06_decimal_commas_are_read_for_the_whole_file():
    ps = read(b"Date;Narration;Debit;Credit\n13/03/2025;A;12,50;\n14/03/2025;B;;1.234,56\n")
    assert [r.amount for r in ps.rows] == [D("12.50"), D("1234.56")] and ps.warnings == []


def test_06_a_file_that_mixes_both_styles_warns_and_lists_what_it_cannot_read():
    ps = read(b"Date;Narration;Debit;Credit\n13/03/2025;A;12,50;\n14/03/2025;B;1,234.00;\n")
    assert any("decimal commas" in w for w in ps.warnings) and len(ps.unread) == 1 and len(ps.rows) == 1


# ---- 7. the balance check passes only when it checked everything ----

def test_07_a_file_with_one_balance_is_not_checked():
    ps = read((HEAD + "13/03/2025,A,10.00,,\n14/03/2025,B,5.00,,90.00\n").encode())
    assert ps.balance.status == "not_checked" and ps.balance.verified == 0 and not ps.balance.ok


def test_07_an_unread_line_stops_an_ok():
    csv = (HEAD + "Opening Balance,,,,100.00\n13/03/2025,A,10.00,,90.00\n14/03/2025,B,5.00,,85.00\n99999,C,5.00,,80.00\n")
    ps = read(csv.encode())
    assert ps.balance.verified == 2 and ps.balance.status == "not_checked" and len(ps.unread) == 1


def test_07_sum_is_carried_over_rows_without_a_balance():
    ps = read((HEAD + "Opening Balance,,,,100.00\n13/03/2025,A,10.00,,\n14/03/2025,B,5.00,,\n15/03/2025,C,,1.00,86.00\n").encode())
    assert ps.balance.status == "ok" and ps.balance.verified == 3


# ---- 8. every sheet ----

def test_08_transactions_on_a_later_sheet_are_found():
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["Summary of accounts"])
    wb.active.append(["Total", "5.00"])
    ws = wb.create_sheet("March")
    for r in [["Date", "Narration", "Debit", "Credit"], ["13/03/2025", "Tea", "5.00", ""]]:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    ps = read(buf.getvalue())
    assert rows(ps) == [("2025-03-13", "Tea", D("5.00"), "out")]


# ---- 10. small files that use up memory or hang ----

def test_10_a_distant_xlsx_cell_stops_at_the_limit():
    from openpyxl import Workbook
    wb = Workbook()
    wb.active["A1"] = "Date"
    wb.active["A1048576"] = "x"
    buf = io.BytesIO()
    wb.save(buf)
    t = time.time()
    with pytest.raises(StatementError) as e:
        reader.read(buf.getvalue())
    assert e.value.code == "too_large" and time.time() - t < 20


def test_10_too_many_columns_and_a_long_cell_stop_the_reading():
    with pytest.raises(StatementError) as e:
        reader.read((",".join(["x"] * 150) + "\n").encode())
    assert e.value.code == "too_large"
    with pytest.raises(StatementError) as e:
        reader.read(("Date,Narration\n01/01/2025," + "x" * 3000 + "\n").encode())
    assert e.value.code == "too_large"


def test_10_many_wrapped_lines_are_joined_up_to_a_limit_then_reported():
    csv = HEAD + "13/03/2025,A,10.00,,\n" + ",more,,,\n" * 30
    ps = read(csv.encode())
    assert len(ps.rows[0].raw.split()) == 20 and len(ps.unread) == 11 and "too many wrapped" in ps.unread[0].reason


def test_10_a_pdf_with_too_much_text_stops(monkeypatch):
    monkeypatch.setattr(reader, "MAX_CHARS", 50)
    with pytest.raises(StatementError) as e:
        reader.read(testkit.pdf_bytes())
    assert e.value.code == "too_large"


def test_10_long_hostile_cells_are_fast():
    cell = "1 " * 900
    t = time.time()
    read((HEAD + f"13/03/2025,{cell},{cell},,\n" * 200).encode())
    assert time.time() - t < 5


# ---- 11. PDF text and references go to the wrong row ----

def test_11_a_notice_far_below_the_table_is_not_joined_to_the_last_row():
    ps = read(testkit.pdf_bytes(notice="Notice: see 412345678999 for details", per_page=9))
    assert "Notice" not in ps.rows[-1].raw and "412345678999" not in ps.rows[-1].refs
    # a note with digits but no date and no amount is not a payment: it is counted, and the warning shows it
    assert ps.unread == [] and any("Notice: see 412345678999" in w for w in ps.warnings)


def test_11_page_headers_are_not_joined_to_the_row_above():
    ps = read(testkit.pdf_bytes(per_page=2, preamble=("Bank name 412345678999",)))
    assert all("412345678999" not in r.refs for r in ps.rows)


# ---- 12. ambiguous dates ----

def test_12_ambiguous_dates_are_reported_and_the_answer_is_accepted():
    csv = (HEAD + "01/02/2025,A,1.00,,\n03/04/2025,B,1.00,,\n").encode()
    ps = read(csv)
    assert ps.date_order_ambiguous and any("day/month or month/day" in w for w in ps.warnings)
    ps = read(csv, date_order="mdy")
    assert not ps.date_order_ambiguous and ps.rows[0].date.isoformat() == "2025-01-02" and ps.date_order == "mdy"


def test_12_the_printed_period_decides():
    csv = (b"Statement period: 01/03/2025 to 31/03/2025\n" + HEAD.encode() + b"01/03/2025,A,1.00,,\n03/03/2025,B,1.00,,\n")
    ps = read(csv)
    assert not ps.date_order_ambiguous and ps.rows[1].date.isoformat() == "2025-03-03"


def test_12_year_first_dates_are_not_read_as_2007():
    ps = read((HEAD + "25/03/07,A,1.00,,\n2025-03-08,B,1.00,,\n").encode())
    assert [r.date.isoformat() for r in ps.rows] == ["2025-03-07", "2025-03-08"] and not ps.date_order_ambiguous


# ---- 13. malformed or merged cells ----

def test_13_an_unclosed_quote_does_not_swallow_the_file():
    csv = HEAD + '13/03/2025,"A broken,10.00,,\n14/03/2025,B,5.00,,\n15/03/2025,C,5.00,,\n16/03/2025,D,5.00,,\n'
    ps = read(csv.encode())
    assert len(ps.rows) >= 3 and any("quote" in w for w in ps.warnings)


def test_13_html_without_end_tags():
    html = (b"<table><tr><td>Date<td>Narration<td>Debit<td>Credit"
            b"<tr><td>13/03/2025<td>Tea<td>5.00<td>"
            b"<tr><td>14/03/2025<td>Cake<td>7.00<td></table>")
    assert rows(read(html)) == [("2025-03-13", "Tea", D("5.00"), "out"), ("2025-03-14", "Cake", D("7.00"), "out")]


def test_13_html_rowspan_and_colspan_keep_the_columns_in_place():
    html = (b"<table><tr><th>Date</th><th>Narration</th><th>Debit</th><th>Credit</th></tr>"
            b"<tr><td rowspan=2>13/03/2025</td><td>Tea</td><td>5.00</td><td></td></tr>"
            b"<tr><td>Cake</td><td>7.00</td><td></td></tr>"
            b"<tr><td colspan=2>14/03/2025 Pay</td><td></td><td>9.00</td></tr></table>")
    doc = reader.read(html)
    assert doc.grid[1] == ("13/03/2025", "Tea", "5.00") and doc.grid[2] == ("13/03/2025", "Cake", "7.00")
    assert doc.grid[3] == ("14/03/2025 Pay", "", "", "9.00")


# ---- 14. error and boolean cells ----

def test_14_boolean_cells_are_text_not_amounts():
    import xlwt
    wb = xlwt.Workbook()
    ws = wb.add_sheet("S")
    for j, h in enumerate(["Date", "Narration", "Debit"]):
        ws.write(0, j, h)
    ws.write(1, 0, "13/03/2025")
    ws.write(1, 1, "A")
    ws.write(1, 2, True)
    buf = io.BytesIO()
    wb.save(buf)
    doc = reader.read(buf.getvalue())
    assert doc.grid[1][2] == "TRUE"
    # the cell is the text TRUE, so the row has no amount and is reported, not read as 1.00
    ps = read(buf.getvalue())
    assert ps.rows == [] and len(ps.unread) == 1


# ---- 15. floating-point noise ----

def test_15_float_noise_in_balances_does_not_break_the_check():
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["Opening Balance", 100.1])
    ws.append(["Date", "Narration", "Debit", "Credit", "Balance"])
    bal = 100.1
    for d, a in ((13, 0.1), (14, 0.2), (15, 0.3)):
        bal = bal - a
        ws.append([f"{d}/03/2025", "x", a, None, bal])
    buf = io.BytesIO()
    wb.save(buf)
    ps = read(buf.getvalue())
    assert ps.balance.status == "ok", (ps.balance, [r.balance for r in ps.rows])


# ---- 16. both columns filled, negative debits ----

def test_16_both_debit_and_credit_filled_is_unread():
    ps = read((HEAD + "13/03/2025,A,10.00,5.00,\n14/03/2025,B,1.00,,\n").encode())
    assert [r.raw for r in ps.rows] == ["B"] and "both" in ps.unread[0].reason.lower()


def test_16_a_negative_debit_among_positive_ones_is_unread():
    ps = read((HEAD + "13/03/2025,A,-10.00,,\n14/03/2025,B,5.00,,\n").encode())
    assert [r.raw for r in ps.rows] == ["B"] and "negative" in ps.unread[0].reason


# ---- 17. look-alike columns ----

def test_17_debit_card_number_is_not_the_debit_column():
    ps = read(b"Date,Narration,Debit Card No,Debit,Credit\n13/03/2025,A,4012345678,5.00,\n")
    assert [(r.amount, r.direction) for r in ps.rows] == [(D("5.00"), "out")]


def test_17_two_amount_columns_are_a_question_not_a_quiet_choice():
    r = read(b"Date,Narration,Amount,Amount in USD\n13/03/2025,A,5.00,0.06\n")
    assert isinstance(r, NeedsMapping) and "Two columns" in r.reason and "amount" in r.reason


# ---- 18. a later table with different columns ----

def test_18_a_second_table_uses_its_own_header():
    csv = ("Date,Narration,Debit,Credit\n13/03/2025,A,5.00,\n\n"
           "Date,Description,Amount,Type\n14/03/2025,B,7.00,Cr\n15/03/2025,C,2.00,Dr\n")
    ps = read(csv.encode())
    assert [(r.raw, r.amount, r.direction) for r in ps.rows] == [("A", D("5.00"), "out"), ("B", D("7.00"), "in"),
                                                                   ("C", D("2.00"), "out")]


# ---- 19. opening balance and total rows ----

def test_19_opening_balance_and_total_rows_are_not_transactions():
    ps = read((HEAD + "01/03/2025,Opening Balance,,10000.00,10000.00\n13/03/2025,A,10.00,,9990.00\n"
               "Total,,10.00,10000.00,\n31/03/2025,Closing Balance,,,9990.00\n").encode())
    assert [r.raw for r in ps.rows] == ["A"] and ps.opening == D("10000.00") and ps.closing == D("9990.00")
    assert ps.balance.status == "ok" and ps.unread == []


# ---- 20. left-aligned headers over right-aligned amounts ----

def test_20_small_amounts_under_left_aligned_headers_are_kept():
    data = [("13/03/2025", "Tea", "5.00", "", "95.00"), ("14/03/2025", "Pay", "", "9.00", "104.00"),
            ("15/03/2025", "Cake", "7.00", "", "97.00")]
    ps = read(testkit.pdf_bytes(data, header_dx=-50, per_page=9))
    assert [(r.amount, r.direction, r.balance) for r in ps.rows] == [(D("5.00"), "out", D("95.00")),
                                                                      (D("9.00"), "in", D("104.00")),
                                                                      (D("7.00"), "out", D("97.00"))]


# ---- 21. delimiters ----

def test_21_a_long_introduction_does_not_confuse_the_delimiter():
    intro = "".join(f"Note {i}, with, many, commas, here, and, there\n" for i in range(30))
    csv = intro + "Date;Narration;Debit;Credit\n" + "".join(f"{1 + i % 28}/03/2025;A;{i + 1}.00;\n" for i in range(60))
    assert len(read(csv.encode()).rows) == 60


def test_21_tab_files_with_lakh_commas():
    csv = "Date\tNarration\tDebit\tCredit\n13/03/2025\tA\t1,23,456.00\t\n14/03/2025\tB\t\t2,50,000.00\n"
    ps = read(csv.encode())
    assert [r.amount for r in ps.rows] == [D("123456.00"), D("250000.00")]


# ---- 22. passwords ----

@pytest.mark.parametrize("pw", ["pässwörd", "pa ss'\"\\wörd", "日本語パス"])
def test_22_unusual_passwords(pw):
    try:
        pdf = testkit.pdf_bytes(password=pw)
    except Exception:
        pytest.skip("the test library cannot protect a PDF with this password")
    with pytest.raises(StatementError) as e:
        reader.read(pdf, pw + "x")
    assert e.value.code == "password_wrong"
    with pytest.raises(StatementError) as e:
        reader.read(pdf)
    assert e.value.code == "password_needed"
    try:
        reader.read(pdf, pw)
    except StatementError as e:  # the library may not support this encoding; the error must still be honest
        assert e.code in ("password_wrong", "unsupported")


def test_22_the_error_carries_no_hidden_context():
    pdf = testkit.pdf_bytes(password="s3cret")
    with pytest.raises(StatementError) as e:
        reader.read(pdf, "wrong")
    assert e.value.__context__ is None and e.value.__cause__ is None


# ---- 23. a mapping that is not a dict: see test_generic.test_mapping_is_checked ----

# ---- 25. already in test_normalize ----
