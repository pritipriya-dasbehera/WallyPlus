"""PNB ONE spreadsheet plugin, on invented sheets in the same layout."""
import io
from decimal import Decimal as D

from openpyxl import Workbook

from ... import registry, testkit
from ...reader import read
from . import ID, matches, parse

HEAD = ("Txn No.", "Txn Date", "Description", "", "Branch Name", "Cheque No.", "Dr Amount", "Cr Amount", "Balance")
# Newest first, as the bank prints it. Balances: 5,543.20 before the first (oldest) row.
ROWS = [
    ("S1000003", "20/03/2025", "UPI/DR/412345678911/BAKERY TEST/okbank/q", "", "-", "", "99.00", "", "6,567.60 Cr."),
    ("S1000002", "04/03/2025", "UPI/CR/412345678912/ACME CORP/okbank/q", "", "-", "", "", "1,234.50", "6,666.60 Cr."),
    ("S1000001", "03/03/2025", "RENT EXAMPLE TOWN", "", "-", "", "111.10", "", "5,432.10 Cr."),
]


def sheet(rows=ROWS, number="Account Number 1234567890123456", footer=True):
    wb = Workbook()
    ws = wb.active
    ws.append([f"Account Statement for Savings {number}"])
    ws.append(["Branch Details"])
    ws.append(["Branch Name:", "Example Branch"])
    ws.append(["Statement Period: 01-03-2025 to 31-03-2025"])
    ws.append(list(HEAD))
    for r in rows:
        ws.append(list(r))
    if footer:
        ws.append(["***Generated through PNB ONE***"])
        ws.append(["1. An invented note that follows the table."])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def test_it_recognises_its_own_layout_only():
    assert matches(read(sheet())) >= 0.9
    assert matches(read(testkit.csv_bytes())) == 0.0
    assert matches(read(testkit.pdf_bytes())) == 0.0


def test_it_reads_each_row_with_the_debit_and_credit_columns_as_proof():
    ps = parse(read(sheet()))
    assert [(r.date.isoformat(), r.name, r.amount, r.direction, r.balance) for r in ps.rows] == [
        ("2025-03-20", "Bakery Test", D("99.00"), "out", D("6567.60")),
        ("2025-03-04", "Acme Corp", D("1234.50"), "in", D("6666.60")),
        ("2025-03-03", "Rent Example Town", D("111.10"), "out", D("5432.10"))]
    assert {r.direction_source for r in ps.rows} == {"columns"}
    assert ps.rows[0].refs == ["412345678911"] and ps.rows[2].refs == []
    assert ps.account_hint == "3456" and {r.account for r in ps.rows} == {"PNB 3456"}
    assert (ps.period_from.isoformat(), ps.period_to.isoformat()) == ("2025-03-01", "2025-03-31")
    assert not ps.unread and not ps.warnings


def test_the_rows_after_the_first_are_checked_but_the_statement_is_not_fully_checked():
    ps = registry.parse(read(sheet()), account_kind="bank")
    assert ps.parser == ID and ps.balance.status == "not_checked" and ps.balance.rest_ok
    assert ps.balance.verified == 2 and ps.balance.order == "newest_first"


def test_a_balance_that_does_not_follow_is_broken():
    rows = [ROWS[0], ROWS[1][:8] + ("6,700.00 Cr.",), ROWS[2]]
    ps = registry.parse(read(sheet(rows)))
    assert ps.balance.status == "broken"


def test_an_overdrawn_balance_is_negative():
    rows = [ROWS[0][:8] + ("13.40 Dr.",)]
    assert parse(read(sheet(rows))).rows[0].balance == D("-13.40")


def test_a_balance_without_cr_or_dr_is_unread_not_guessed():
    rows = [ROWS[0][:8] + ("6,567.60",), ROWS[1]]
    ps = parse(read(sheet(rows)))
    assert len(ps.rows) == 1 and len(ps.unread) == 1


def test_a_debit_and_a_credit_together_or_neither_is_unread():
    both = ("S1000004", "21/03/2025", "ODD", "", "-", "", "7.35", "7.35", "6,567.60 Cr.")
    none = ("S1000005", "21/03/2025", "ODD", "", "-", "", "", "", "6,567.60 Cr.")
    ps = parse(read(sheet(list(ROWS) + [both, none])))
    assert len(ps.rows) == 3 and len(ps.unread) == 2


def test_text_that_is_not_a_footer_after_the_table_is_unread():
    ps = parse(read(sheet(list(ROWS) + [("", "", "Something else", "", "", "", "", "", "")])))
    assert len(ps.rows) == 3 and len(ps.unread) == 1


def test_no_account_number_means_no_account():
    ps = parse(read(sheet(number="")))
    assert ps.account_hint == "" and {r.account for r in ps.rows} == {""}
