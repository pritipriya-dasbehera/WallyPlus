"""State Bank of India spreadsheet plugin, on invented sheets in the same layout."""
import io
from decimal import Decimal as D

from openpyxl import Workbook

from ... import registry, testkit
from ...reader import read
from . import ID, matches, parse

HEAD = ("Date", "Details", "Ref No/Cheque No", "Debit", "Credit", "Balance")
# date, details, ref, debit, credit, balance. Oldest first; the balances follow from 10,420.10.
ROWS = [
    ("03/03/2025", "UPI/DR/412345678901/GREEN GROCER/okbank/x", "", "250.50", "", "10169.60"),
    ("04/03/2025", "UPI/CR/412345678903/ACME CORP/okbank/z", "", "", "50000.00", "60169.60"),
    ("20/03/2025", "UPI/DR/412345678902/BAKERY TEST/okbank/y", "", "99.00", "", "60070.60"),
]
SUMMARY = ("10,420.10CR", "2", "1", "349.50", "50,000.00", "60,070.60CR")


def sheet(rows=ROWS, summary=SUMMARY, head=HEAD, account="Account Number : 12345678901", extra_first=()):
    wb = Workbook()
    ws = wb.active
    ws.append(["Example Branch Statement"])
    ws.append(["Date of Statement : 31-03-2025", account])
    ws.append(["Statement From : 01-03-2025 to 31-03-2025"])
    ws.append(list(head))
    for r in extra_first:
        ws.append(list(r))
    for r in rows:
        ws.append(list(r))
    ws.append(["Statement Summary : 01-03-2025 To 31-03-2025"])
    ws.append(["Brought Forward (₹)", "Dr Count", "Cr Count", "Total Debits (₹)", "Total Credits (₹)", "Closing Balance (₹)"])
    ws.append(list(summary))
    ws.append(["This is a computer generated statement and does not require a signature."])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def test_it_recognises_its_own_layout_only():
    assert matches(read(sheet())) >= 0.9
    assert matches(read(testkit.csv_bytes())) == 0.0
    assert matches(read(testkit.pdf_bytes())) == 0.0


def test_it_reads_every_row_and_the_summary_agrees():
    ps = parse(read(sheet()))
    assert [(r.date.isoformat(), r.name, r.amount, r.direction, r.balance) for r in ps.rows] == [
        ("2025-03-03", "Green Grocer", D("250.50"), "out", D("10169.60")),
        ("2025-03-04", "Acme Corp", D("50000.00"), "in", D("60169.60")),
        ("2025-03-20", "Bakery Test", D("99.00"), "out", D("60070.60"))]
    assert {r.direction_source for r in ps.rows} == {"columns"}
    assert ps.rows[0].refs == ["412345678901"]
    assert (ps.opening, ps.closing) == (D("10420.10"), D("60070.60"))
    assert ps.account_hint == "8901" and {r.account for r in ps.rows} == {"SBI 8901"}
    assert not ps.warnings and not ps.unread
    assert (ps.period_from.isoformat(), ps.period_to.isoformat()) == ("2025-03-01", "2025-03-31")


def test_the_balance_check_passes_against_the_running_balance_and_summary():
    ps = registry.parse(read(sheet()))
    assert ps.parser == ID and ps.balance.status == "ok" and ps.balance.verified == 3 and not ps.needs_direction


def test_a_wrong_balance_is_broken_not_ok():
    rows = [ROWS[0], ROWS[1][:5] + ("59700.00",), ROWS[2]]
    ps = registry.parse(read(sheet(rows)))
    assert ps.balance.status == "broken"


def test_counts_and_totals_that_do_not_match_are_reported():
    ps = parse(read(sheet(summary=("10,420.10CR", "3", "1", "349.50", "50,000.00", "60,070.60CR"))))
    assert any("do not match" in w for w in ps.warnings) and len(ps.rows) == 3
    ps = parse(read(sheet(summary=("10,420.10CR", "2", "1", "349.10", "50,000.00", "60,070.60CR"))))
    assert any("do not match" in w for w in ps.warnings)


def test_a_debit_and_a_credit_on_one_row_or_neither_is_unread():
    both = ("21/03/2025", "ODD", "", "7.35", "7.35", "60070.60")
    none = ("21/03/2025", "ODD", "", "", "", "60070.60")
    ps = parse(read(sheet(list(ROWS) + [both, none])))
    assert len(ps.rows) == 3 and len(ps.unread) == 2


def test_a_line_that_is_not_a_payment_is_unread_inside_the_table():
    ps = parse(read(sheet(list(ROWS[:1]) + [("a note without a date", "", "", "", "", "")] + list(ROWS[1:]))))
    assert len(ps.rows) == 3 and len(ps.unread) == 1


def test_columns_are_found_by_their_headings_when_moved():
    head = ("Date", "Details", "Ref No/Cheque No", "Credit", "Debit", "Balance")
    rows = [(r[0], r[1], r[2], r[4], r[3], r[5]) for r in ROWS]
    ps = parse(read(sheet(rows, head=head)))
    assert [r.direction for r in ps.rows] == ["out", "in", "out"]


def test_no_account_number_means_no_account():
    ps = parse(read(sheet(account="Branch : Somewhere")))
    assert ps.account_hint == "" and {r.account for r in ps.rows} == {""}


def test_a_csv_copy_with_the_same_layout_is_read_too():
    import csv
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Statement From : 01-03-2025 to 31-03-2025"])
    w.writerow(HEAD)
    w.writerows(ROWS)
    w.writerow(["Statement Summary : 01-03-2025 To 31-03-2025"])
    w.writerow(["Brought Forward (₹)", "Dr Count", "Cr Count", "Total Debits (₹)", "Total Credits (₹)", "Closing Balance (₹)"])
    w.writerow(SUMMARY)
    ps = registry.parse(read(out.getvalue().encode()))
    assert ps.parser == ID and ps.balance.status == "ok"


def test_a_dated_line_after_the_summary_or_on_a_second_sheet_is_unread_and_the_balance_check_cannot_pass():
    wb_bytes = sheet()
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(wb_bytes))
    wb.active.append(["21/03/2025", "UPI/DR/412345678909/LATE ROW/okbank/z", "", "5.25", "", "60065.35"])
    ws2 = wb.create_sheet("Second")
    ws2.append(["22/03/2025", "ANOTHER SHEET ROW", "", "", "8.10", "60073.45"])
    out = io.BytesIO()
    wb.save(out)
    ps = registry.parse(read(out.getvalue()))
    assert len(ps.rows) == 3 and len(ps.unread) == 2
    assert ps.balance.status != "ok"
    assert "after the summary" in ps.unread[0].reason


def test_the_closing_note_after_the_summary_is_not_unread():
    assert not parse(read(sheet())).unread


def test_charges_after_the_summary_in_any_form_are_unread():
    from openpyxl import load_workbook
    for extra in (["Service charge Rs.250.00"], ["Service charge Rs 250"], ["Fee", "", "", "500"], ["Fee", "", "", "1,250"]):
        wb = load_workbook(io.BytesIO(sheet()))
        wb.active.append(extra)
        out = io.BytesIO()
        wb.save(out)
        ps = registry.parse(read(out.getvalue()))
        assert len(ps.unread) == 1 and ps.balance.status != "ok", extra


def test_a_closing_note_cannot_hide_an_amount():
    from openpyxl import load_workbook
    note = "This is a computer generated statement and does not require a signature."
    for extra in ([note + " Fee Rs.250.00"], [note, "", "", "250.00"], ["", note + " 21/03/2025 LATE 500.00"], [note, "21/03/2025 LATE 500.00"]):
        wb = load_workbook(io.BytesIO(sheet()))
        wb.active.append(extra)
        out = io.BytesIO()
        wb.save(out)
        ps = registry.parse(read(out.getvalue()))
        assert len(ps.unread) == 1 and ps.balance.status != "ok", extra
