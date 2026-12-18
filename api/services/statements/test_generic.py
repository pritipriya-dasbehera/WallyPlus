"""The generic reader and the entry point, on invented files."""
from decimal import Decimal as D

import pytest

from . import testaccount
from . import read_statement_direct as _read, testkit


def read_statement(data, *a, **k):
    """These tests are about the generic reader, so bank plugins in other folders must not take the files."""
    k.setdefault("parser", "generic")
    return testaccount.record(data, _read(data, *a, **k))

from .contract import NeedsMapping, ParsedStatement, StatementError


def summary(ps):
    return [(r.date.isoformat(), r.amount, r.direction, r.balance) for r in ps.rows]


EXPECTED = [("2025-03-01", D("250.00"), "out", D("9750.00")), ("2025-03-02", D("50000.00"), "in", D("59750.00")),
            ("2025-03-15", D("5000.00"), "out", D("54750.00")), ("2025-03-17", D("123456.78"), "out", D("-68706.78"))]


@pytest.mark.parametrize("make", [testkit.csv_bytes, testkit.xlsx_bytes, testkit.xls_bytes, testkit.html_xls_bytes,
                                  testkit.pdf_bytes])
def test_every_file_type_gives_the_same_rows(make):
    ps = read_statement(make())
    assert isinstance(ps, ParsedStatement)
    assert summary(ps) == EXPECTED
    assert ps.parser == "generic" and ps.parser_version == "3"
    assert ps.rows[0].name == "Swiggy" and ps.rows[0].refs == ["412345678901"]
    assert ps.rows[0].raw.startswith("UPI/DR/412345678901/SWIGGY")  # the original text is kept
    assert ps.balance.status == "ok" and ps.balance.verified == 4 and ps.opening == D("10000.00")
    assert ps.closing == D("-68706.78") and ps.warnings == [] and ps.unread == [] and not ps.needs_direction
    assert all(r.direction_source == "columns" for r in ps.rows)


def test_pdf_details_from_the_text_above_the_table():
    ps = read_statement(testkit.pdf_bytes())
    assert ps.account_hint == "4321"
    assert (ps.period_from.isoformat(), ps.period_to.isoformat()) == ("2025-03-01", "2025-03-31")


def test_pdf_wrapped_line_and_repeated_headers():
    ps = read_statement(testkit.pdf_bytes(wrap_first=True, per_page=2))
    assert summary(ps) == EXPECTED  # the header on pages 2 and 3 is not a row, the footer is not a row
    assert ps.rows[1].raw == "NEFT-ABCDN12345-ACME CORP-SALARY"  # the wrapped line is joined
    assert ps.unread == []


def test_csv_preamble_footer_and_repeated_header():
    body = testkit.csv_bytes(testkit.ROWS, preamble=[("Account Statement",), ("Opening Balance", "10,000.00"), ()])
    extra = body + b"Date,Narration,Debit,Credit,Balance\nTotal,,5,250.00,,\nClosing Balance,-68706.78\n"
    ps = read_statement(extra)
    assert summary(ps) == EXPECTED and ps.unread == []
    assert ps.opening == D("10000.00") and ps.closing == D("-68706.78")


def test_wrapped_line_in_a_csv():
    data = testkit.csv_bytes(testkit.ROWS[:1]) + b",continued text,,,\n"
    ps = read_statement(data)
    assert len(ps.rows) == 1 and ps.rows[0].raw.endswith("continued text") and ps.unread == []


def test_newest_first_file():
    ps = read_statement(testkit.csv_bytes(newest_first=True))
    assert ps.balance.order == "newest_first" and ps.balance.status == "ok"
    assert ps.opening == D("10000.00") and ps.closing == D("-68706.78")
    assert [r.date.isoformat() for r in ps.rows] == sorted((r[0] for r in EXPECTED), reverse=True)


def test_balance_that_breaks_is_reported():
    rows = [list(r) for r in testkit.ROWS]
    rows[2][4] = "54,000.00"
    ps = read_statement(testkit.csv_bytes(rows))
    assert ps.balance.status == "broken" and ps.balance.breaks[0] == 2
    assert any("row 3" in w for w in ps.warnings)


def test_single_signed_amount_column_with_balances():
    csv = (b"Txn Date,Description,Amount,Closing Balance\n"
           b"01/03/2025,Coffee,(120.00),880.00\n02/03/2025,Refund,20.00,900.00\n13/03/2025,Rent,\"-1,000.00\",-100.00\n")
    # A minus proves only that a row is the opposite of the unmarked ones: nothing is set without an answer
    ps = read_statement(csv)
    assert [(r.direction, r.sign) for r in ps.rows] == [("", "neg"), ("", ""), ("", "neg")]
    assert ps.needs_direction and ps.direction_question == "unmarked"
    # One answer sets both groups
    ps = read_statement(csv, unmarked="in")
    assert [r.direction for r in ps.rows] == ["out", "in", "out"] and not ps.needs_direction
    # The balances prove the directions, but only when the kind of account is known
    ps = read_statement(csv, account_kind="bank")
    # (the first row has no balance before it, so nothing proves it; it stays a question)
    assert [(r.direction, r.direction_source) for r in ps.rows] == [("", ""), ("in", "balance"), ("out", "balance")]
    assert ps.needs_direction and ps.balance.status == "not_checked"
    assert ps.direction_question == "minus"  # only a row with a minus is left, so the question is what a minus means
    ps = read_statement(csv, account_kind="bank", unmarked="out")
    assert [r.direction for r in ps.rows] == ["out", "in", "out"] and ps.balance.status == "not_checked" and ps.balance.verified == 2
    # On a card the balance is what is owed, so it runs the other way
    ps = read_statement(csv, account_kind="card")
    assert [r.direction for r in ps.rows] == ["", "out", "in"]


def test_amount_with_dr_cr_marks_and_direction_column():
    ps = read_statement(b"Date,Particulars,Amount\n13/03/2025,A,10.00 Dr\n14/03/2025,B,5.00 Cr\n")
    assert [(r.direction, r.direction_source) for r in ps.rows] == [("out", "mark"), ("in", "mark")]
    assert not ps.needs_direction
    ps = read_statement(b"Date,Particulars,Amount,Dr/Cr\n13/03/2025,A,10.00,DR\n14/03/2025,B,5.00,CR\n")
    assert [(r.direction, r.direction_source) for r in ps.rows] == [("out", "column"), ("in", "column")]


def test_unmarked_amounts_need_an_answer_and_are_never_guessed():
    csv = b"Date,Description,Amount\n13/03/2025,A,10.00\n14/03/2025,B,5.00\n"
    ps = read_statement(csv)
    assert [r.direction for r in ps.rows] == ["", ""] and ps.needs_direction
    ps = read_statement(csv, unmarked="out")
    assert [(r.direction, r.direction_source) for r in ps.rows] == [("out", "user"), ("out", "user")]
    assert not ps.needs_direction
    with pytest.raises(StatementError):
        read_statement(csv, unmarked="maybe")


def test_value_date_does_not_replace_the_transaction_date():
    ps = read_statement(b"Value Date,Txn Date,Narration,Withdrawal Amt.,Deposit Amt.\n"
                        b"19/03/2025,17/03/2025,X,1.00,\n")
    assert ps.rows[0].date.isoformat() == "2025-03-17"


def test_reference_column():
    ps = read_statement(b"Date,Narration,Chq/Ref No.,Debit,Credit\n13/03/2025,Shop,ABC123456,1.00,\n"
                        b"14/03/2025,Shop,000000,1.00,\n")
    assert ps.rows[0].refs == ["ABC123456"] and ps.rows[1].refs == []


def test_unrecognised_columns_return_a_grid_for_mapping():
    csv = b"When,What,How much\n13/03/2025,Coffee,120.00\n14/03/2025,Tea,30.00\n"
    r = read_statement(csv)
    assert isinstance(r, NeedsMapping) and r.grid[1] == ["13/03/2025", "Coffee", "120.00"] and r.signature and r.reason
    ps = read_statement(csv, mapping={"header_row": 0, "date": 0, "description": 1, "amount": 2})
    assert [r.amount for r in ps.rows] == [D("120.00"), D("30.00")] and ps.parser == "generic"


def test_mapping_is_checked():
    csv = b"When,What,How much\n13/03/2025,Coffee,120.00\n"
    for bad in ({"date": 9, "amount": 2}, {"date": 0}, {"date": "a", "amount": 1}, {"header_row": 99, "date": 0, "amount": 1},
                {"date": 0, "amount": 2, "date_order": "xyz"}, [], "x", 5):
        with pytest.raises(StatementError) as e:
            read_statement(csv, mapping=bad)
        assert e.value.code == "unsupported"


def test_mapping_with_date_order():
    csv = b"When,What,How much\n03/07/2025,Coffee,120.00\n"
    ps = read_statement(csv, mapping={"header_row": 0, "date": 0, "description": 1, "amount": 2, "date_order": "mdy"})
    assert ps.rows[0].date.isoformat() == "2025-03-07"


def test_pdf_without_a_header_needs_mapping():
    r = read_statement(testkit.pdf_bytes(header=("A", "B", "C", "D", "E")))
    assert isinstance(r, NeedsMapping) and r.grid


def test_two_identical_payments_stay_two_rows():
    ps = read_statement(b"Date,Description,Debit,Credit\n13/03/2025,Tea,10.00,\n13/03/2025,Tea,10.00,\n")
    assert len(ps.rows) == 2


def test_errors_use_the_shared_codes():
    with pytest.raises(StatementError) as e:
        read_statement(testkit.pdf_bytes(password="pw"))
    assert e.value.code == "password_needed"
    assert read_statement(testkit.pdf_bytes(password="pw"), password="pw").rows


def test_result_can_be_turned_into_plain_data_and_back():
    import json
    ps = read_statement(testkit.csv_bytes())
    d = ps.as_dict()
    assert json.dumps(d) and d["rows"][0]["amount"] == "250.00" and d["balance"]["status"] == "ok"
    assert ParsedStatement.from_dict(json.loads(json.dumps(d))).as_dict() == d
    nm = read_statement(b"When,What,How much\n13/03/2025,Coffee,120.00\n")
    assert NeedsMapping.from_dict(json.loads(json.dumps(nm.as_dict()))).as_dict() == nm.as_dict()
