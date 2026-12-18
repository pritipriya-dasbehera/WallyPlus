from datetime import date
from decimal import Decimal

import pytest

from . import normalize as nz


@pytest.mark.parametrize("text,expected", [
    ("1,23,456.78", "123456.78"), ("(500.00)", "-500.00"), ("500.00-", "-500.00"), ("-500", "-500"),
    ("500.00 Dr", "-500.00"), ("500.00Cr", "500.00"), ("Dr 75", "-75"), ("₹ 1,000.50", "1000.50"),
    ("Rs. 2,500", "2500"), ("0.00", "0.00"), (".50", "0.50"),
])
def test_amounts(text, expected):
    assert nz.parse_amount(text) == Decimal(expected)


@pytest.mark.parametrize("text", ["", None, "abc", "12/03/2025", "1.2.3", "--", "1 23 456.00", "12 250.00", "x" * 200])
def test_not_amounts(text):
    assert nz.parse_amount(text) is None


def test_direction():
    assert nz.direction_of("DR") == "out" and nz.direction_of("Withdrawal") == "out"
    assert nz.direction_of("Cr") == "in" and nz.direction_of("Deposit") == "in"
    assert nz.direction_of("") is None and nz.direction_of("xyz") is None


@pytest.mark.parametrize("text,expected", [
    ("07/03/2025", date(2025, 3, 7)), ("07-03-2025", date(2025, 3, 7)), ("07.03.25", date(2025, 3, 7)),
    ("07-Mar-2025", date(2025, 3, 7)), ("7 March 2025", date(2025, 3, 7)), ("07 Mar 25", date(2025, 3, 7)),
    ("2025-03-07", date(2025, 3, 7)), ("2025-03-07 14:05:09", date(2025, 3, 7)), ("07/03/2025 02:15 PM", date(2025, 3, 7)),
    ("Mar 7, 2025", date(2025, 3, 7)), ("2025-03-07T10:00:00", date(2025, 3, 7)),
])
def test_dates(text, expected):
    assert nz.parse_date(text) == expected


def test_date_order_and_bad_dates():
    assert nz.parse_date("03/07/2025", "mdy") == date(2025, 3, 7)
    assert nz.parse_date("03/07/2025", "dmy") == date(2025, 7, 3)
    assert nz.parse_date("31/02/2025") is None and nz.parse_date("hello") is None and nz.parse_date("") is None
    assert nz.detect_date_order(["13/01/2025"]) == ("dmy", False)
    assert nz.detect_date_order(["01/13/2025"]) == ("mdy", False)
    assert nz.detect_date_order(["01/02/2025", "03/04/2025"])[1] is True  # nothing decides it: reported


def test_refs():
    assert nz.extract_refs("UPI/DR/412345678901/SWIGGY") == ["412345678901"]
    assert nz.extract_refs("x 412345678901 y", "412345678901 and 512345678902") == ["412345678901", "512345678902"]
    assert nz.extract_refs("1234567890123") == []  # 13 digits is not a UPI reference
    assert nz.extract_refs(None, "") == []


@pytest.mark.parametrize("raw,expected", [
    ("UPI/DR/412345678901/SWIGGY/swiggy@okaxis/Payment", "Swiggy"),
    ("UPI/CR/412345678901/Ravi Kumar/ravi@ybl/Gift", "Ravi Kumar"),
    ("NEFT-ABCDN12345-ACME CORP-SALARY", "Acme Corp"),
    ("POS 4012XXXXXX1234 BIGBAZAAR MUMBAI", "Bigbazaar Mumbai"),
    ("ATM CASH WITHDRAWAL 4012XXXXXX1234", "Atm Cash Withdrawal"),
    ("Coca-Cola Store", "Coca-Cola Store"),
    ("", ""),
])
def test_clean_name(raw, expected):
    assert nz.clean_name(raw) == expected


def test_clean_name_is_short():
    assert len(nz.clean_name("A" * 200)) <= 60


def test_text_details():
    assert nz.account_hint("Account No: XXXXXX4321") == "4321"
    assert nz.account_hint("A/c 1234 5678 9012") == "9012"
    assert nz.account_hint("Nothing here") == ""
    assert nz.find_period("Statement period: 01/03/2025 to 31/03/2025") == (date(2025, 3, 1), date(2025, 3, 31))
    assert nz.find_period("From 01-Mar-2025 to 31-Mar-2025") == (date(2025, 3, 1), date(2025, 3, 31))
    assert nz.find_period("none") == (None, None)
    assert nz.find_balance("Opening Balance: 10,000.00\nrest", "opening balance") == Decimal("10000.00")
    assert nz.find_balance("Closing Balance 1,500.25 Cr", "closing balance") == Decimal("1500.25")
    assert nz.find_balance("Date Narration Closing Balance\n", "closing balance") is None


def test_header_signature_ignores_case_and_spacing():
    assert nz.header_signature(["Date", "Narration "]) == nz.header_signature(["date", "NARRATION"])
    assert nz.header_signature(["Date"]) != nz.header_signature(["Date", "Narration"])


# ---------- findings of the review ----------

def test_decimal_commas_are_not_read_a_hundred_times_too_large():
    assert nz.parse_amount("12,50") is None  # in the default style a comma only groups digits
    assert nz.parse_amount("12,50", "eu") == Decimal("12.50")
    assert nz.parse_amount("1.234,56", "eu") == Decimal("1234.56")
    assert nz.parse_amount("1,234.56") == Decimal("1234.56") and nz.parse_amount("12,34,567.00") == Decimal("1234567.00")
    assert nz.parse_amount("1,23") is None and nz.parse_amount("1234,567") is None and nz.parse_amount("12,3456") is None
    assert nz.amount_style(["12,50", "1.234,56", "3,00"]) == ("eu", False)
    assert nz.amount_style(["1,234.50", "250.00"]) == ("en", False)
    assert nz.amount_style(["12,50", "250.00"]) == ("en", True)  # both styles: the caller must warn


def test_currency_words_and_unicode_minus():
    assert nz.parse_amount("INR250.00") == Decimal("250.00") and nz.parse_amount("INR 1,000") == Decimal("1000")
    assert nz.parse_amount("Rs.2,500.50") == Decimal("2500.50") and nz.parse_amount("\u2212500.00") == Decimal("-500.00")
    assert nz.parse_amount("500.00\u2212") == Decimal("-500.00") and nz.parse_amount("\u2013 75") == Decimal("-75")
    assert nz.parse_amount("1\u00a0234.00") is None  # a number is one piece


def test_the_evidence_for_a_direction():
    assert nz.parse_amount_ex("500 Dr") == (Decimal("-500"), "dr")
    assert nz.parse_amount_ex("500 CR") == (Decimal("500"), "cr")
    assert nz.parse_amount_ex("(5.00)") == (Decimal("-5.00"), "neg")
    assert nz.parse_amount_ex("+5.00") == (Decimal("5.00"), "pos")
    assert nz.parse_amount_ex("5.00") == (Decimal("5.00"), "")


def test_direction_words():
    for w in ("D", "Dr", "DEBIT", "Sent", "Withdrawal", "dr."):
        assert nz.direction_of(w) == "out", w
    for w in ("C", "Cr", "Credit", "Received", "Deposit"):
        assert nz.direction_of(w) == "in", w
    # None of these proves anything: instruments, channels, and words that fit both directions
    for w in ("UPI", "POS", "NEFT", "UPI/POS", "", "Transfer", "paid in received", "Credit Card", "Debit Card",
              "Payment", "Paid", "Interest Paid", "Refund"):
        assert nz.direction_of(w) is None, w
    assert nz.text_direction("Paid to Corner Shop") == "out" and nz.text_direction("Received from Ann") == "in"
    assert nz.text_direction("Payment received from Ann") is None and nz.text_direction("UPI Paid to X") is None


def test_dates_with_times_and_words():
    assert nz.parse_date("02 Mar 2025 at 10:30") == date(2025, 3, 2)
    assert nz.parse_date("03 Mar 2025, 10:30 AM") == date(2025, 3, 3)
    assert nz.parse_date("03-03-2025 10:30:15 IST") == date(2025, 3, 3)
    assert nz.parse_date("45720") is None and nz.parse_date("1" * 200) is None


def test_date_order_uses_every_row_the_period_and_the_sort_order():
    assert nz.detect_date_order(["01/02/2025", "02/02/2025", "15/02/2025"]) == ("dmy", False)
    # Year first, two digit years: 25/03/07 is 7 March 2025, not 25 March 2007
    year_first = ["25/03/07", "25/03/08", "2025-03-09", "25/03/15"]  # another date shows the year comes first
    assert nz.detect_date_order(year_first) == ("ymd", False)
    # Nothing else decides it: reported, never picked quietly
    assert nz.detect_date_order(["25/03/07", "25/03/08", "25/03/09"]) == ("dmy", True)
    assert nz.detect_date_order(["25/03/07", "25/03/08"], (date(2025, 3, 1), date(2025, 3, 31))) == ("ymd", False)
    assert nz.parse_date("25/03/07", "ymd") == date(2025, 3, 7)
    # The printed period decides
    assert nz.detect_date_order(["02/01/2025", "03/01/2025"], (date(2025, 1, 1), date(2025, 1, 31))) == ("dmy", False)
    assert nz.detect_date_order(["02/01/2025", "03/01/2025"], (date(2025, 2, 1), date(2025, 3, 31))) == ("mdy", False)
    # The sort order decides
    assert nz.detect_date_order(["01/02/2025", "03/01/2025", "05/01/2025"]) == ("mdy", True)  # the sort order supports mdy, it does not decide
    assert nz.detect_date_order(["05/01/2025", "01/02/2025", "03/02/2025"]) == ("dmy", True)  # the sort order supports dmy, it does not decide
    assert nz.detect_date_order(["01/02/2025", "01/03/2025"]) [1] is True
    # No numeric dates at all: the order does not matter
    assert nz.detect_date_order(["02 Mar 2025", "2025-03-03"]) == ("dmy", False)


def test_account_hint_ignores_dates():
    assert nz.account_hint("Account - 01-03-2025") == ""
    assert nz.account_hint("A/c Statement of 01/03/2025") == ""
    assert nz.account_hint("Account Number: 1234 5678") == "5678"


def test_summary_lines():
    assert nz.summary_kind("Opening Balance") == "opening" and nz.summary_kind("B/F") == "opening"
    assert nz.summary_kind("Closing balance") == "closing" and nz.summary_kind("Carried forward") == "closing"
    assert nz.summary_kind("Total") == "total" and nz.summary_kind("Grand Total") == "total"
    assert nz.summary_kind("Totally Tea Shop") is None and nz.summary_kind("Swiggy") is None


def test_patterns_do_not_blow_up_on_long_text():
    import time
    t = time.time()
    for text in (" " * 50_000 + "1", "1" + "," * 50_000, "-" * 50_000, "Dr " * 20_000):
        nz.parse_amount(text), nz.parse_date(text), nz.clean_name(text), nz.direction_of(text)
    nz.find_balance("closing balance " + "x " * 100_000, "closing balance")
    nz.find_period("period " + "1 " * 100_000)
    nz.account_hint("a/c " + "1 " * 100_000)
    assert time.time() - t < 2


def test_readings_that_spread_over_years_or_into_the_future_are_dropped():
    # dd/mm/yy: read year first these would be 2003, 2013 and 2025
    assert nz.detect_date_order(["03/03/25", "13/03/25", "25/03/25"]) == ("dmy", False)
    assert nz.detect_date_order(["03/03/25", "05/03/25"]) [1] is True  # dmy and mdy both fit: asked
    # day and month both under 13, 40 years apart if read month first: only one reading is sane
    assert nz.detect_date_order(["03/04/25", "05/04/25"])[1] is True


def test_period_with_colons_and_amount_helpers():
    assert nz.find_period("Statement From : 01/03/2025 To : 31/03/2025") == (date(2025, 3, 1), date(2025, 3, 31))
    assert nz.find_balance("Opening Balance as on 1 Mar 2025 : 10,000.00", "opening balance") == Decimal("10000.00")
    assert nz.find_balance("Opening Balance  10000", "opening balance") == Decimal("10000")
    assert nz.find_balance("Opening Balance 10000 as of 2025", "opening balance") is None
    assert nz.parse_amount_ex("50.00(Dr)") == (Decimal("-50.00"), "dr") and nz.parse_amount_ex("60.00 (Cr)")[1] == "cr"
    assert nz.is_placeholder("NIL") and nz.is_placeholder("-") and not nz.is_placeholder("0.00")
    assert nz.has_amount_text("Late charge of Rs 590.00 applied") and not nz.has_amount_text("SHOP NUMBER 12")
    assert nz.summary_kind("TRANSACTION TOTAL") == "total" and nz.summary_kind("TOTAL ENERGIES") is None
    assert nz.summary_kind("CF Fitness Club") is None and nz.summary_kind("BF Traders") is None


def test_amount_text_after_a_currency_and_what_is_not_an_amount():
    for yes in ("Rs.250.00", "Rs 250.00", "RS.250.00.", "INR 1,250.00", "\u20b9250.00", "Rs.250", "Rs 250", "INR 1,250", "\u20b9 99",
                "Paid Rs.77.50 to Shop", "250.00", "1,250.00 Cr"):
        assert nz.has_amount_text(yes), yes
    for no in ("12/03/2025", "10:30", "10:30.15", "2.75%", "v2.10", "412345678901", "SHOP NUMBER 12", "Rs", "Page 3 of 5", "250",
               "1.2.3", "Call 1800 123 4567", "IGST 18", "ref12.50"):
        assert not nz.has_amount_text(no), no
