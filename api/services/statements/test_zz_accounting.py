"""The general test: every line of the grid is accounted for, line by line. The reader marks each line it uses; a line that
holds a digit and nobody used must be in `unread` or in the counted warning. The test checks those marks for every file
the other tests read, and for odd lines in every place; it also shows that it fails when a mark is removed."""
import pytest

from . import read_statement_direct as read, reader, testaccount
from .contract import ParsedStatement, StatementError
from .parsers import generic


def test_every_line_of_every_file_read_by_the_generic_tests_is_accounted_for():
    if not testaccount.SEEN:
        pytest.skip("run the whole folder: this test checks the files the other tests read")
    bad = {}
    for data, ps in testaccount.SEEN:
        try:
            gone = testaccount.check(data)
        except StatementError:
            continue  # a password-protected file read with its password: not readable here without it
        if gone:
            bad[data[:60]] = gone
    assert not bad, bad


def _marked(data):
    result, grid, marks = generic.read_marked(reader.read(data))
    return result, grid, marks


def test_the_check_fails_when_a_mark_is_removed_or_a_line_is_not_reported():
    data = (b"Date,Narration,Debit,Credit\n13/03/2025,Tea,10.00,\n14/03/2025,Cake,25.00,\n14/03/2025,Zero,0.00,\n"
            b"TOTAL,,35.00,\n,Fee Rs.250.00,,,\n")
    result, grid, marks = _marked(data)
    assert testaccount.verify(grid, marks, result) == []
    # a line that nobody used and that holds a digit, and is not in `unread`, is found
    for i, mark in enumerate(marks):
        if mark in (generic.ROW, generic.ZERO, generic.TOTAL, generic.PART):
            changed = list(marks)
            changed[i] = None
            assert testaccount.verify(grid, changed, result), (i, mark)
    # a row that was lost is found: the mark says row, the result has none
    result.rows.pop()
    assert any("marked as a row" in b for b in testaccount.verify(grid, marks, result))


def test_whole_rupees_and_rs_amounts_and_equal_amounts_are_accounted_for_by_line():
    h = "Date,Narration,Debit,Credit\n13/03/2025,Tea,10.00,\n"
    for line in ("14/03/2025,Shop Rs.250.00,,", "14/03/2025,Shop,777,", "14/03/2025,Shop,\"1,777\",", "14/03/2025,Shop,77.5,",
                 "14/03/2025 Shop 250,,", "14/03/2025,Shop,Rs.250.00,", "Rs.250.00,,,", "777,,,", "x,10.00,,"):
        data = (h + line + "\n").encode()
        assert testaccount.check(data) == [], line
        ps = read(data, parser="generic")
        # every line with a digit is a row, part of one, or reported, never dropped: two equal amounts do not hide each other
        assert len(ps.rows) + len(ps.unread) + sum(1 for w in ps.warnings if "lines with figures" in w) >= 2, line
    data = (h + "14/03/2025,Same,10.00,\n,,10.00,\n").encode()
    ps = read(data, parser="generic")
    assert len(ps.rows) == 2 and len(ps.warnings) >= 1 and any("1 lines with figures" in w for w in ps.warnings)


ODD = [  # lines that are not ordinary rows, each with an amount or a digit somewhere in it
    ",,,77.00,", ",,,,88.00", ",12345,,77.00,", ",,UPI/Shop,77.00,", ",Shop,,-77.00,", ",Cafe,,77.00 Cr,", ",Taxi,,7x7.00,",
    ",Paid Shop 77.00,,,", ",\u091a\u093e\u092f \u0915\u0940 \u0926\u0941\u0915\u093e\u0928,,77.00,", "14/03/2025 Shop,,,77.00,",
    "14.Mar.2025,Cafe,,78.00,", "Summary Books,,,20.00,", "Legend,,,,", "Statement fee,,,9.00,", "Total Amount Due,,,1349.00,",
    "Page Total,,50.00,60.00,", "Grand Total,,,,5000.00", "Opening Balance,,,,1000.00", "Brought Forward,,,,950.00",
    "Carried Forward,,,,950.00", "Closing Balance,,,,1100.00", "Generated on 01/04/2025 total 33.00,,,,", "End of statement 44.00,,,,",
    "Registered Office 1 Some Road 400001,,,,", "Please pay 500.00 by 05/04/2025,,,,", "Rs. 99.00 will be charged,,,,",
    "Note,Interest rate 7.25 percent,,,", "Dr Count 1 Cr Count 1,,50.00,100.00,1050.00", "13/03/2025,,,,5.00", "13/03/2025,Zero,0.00,0.00,",
    "13/03/2025,Dash,-,-,", "13/03/2025,Both,5.00,6.00,", "13/03/2025,Bad date 31/02/2025,5.00,,", "99/99/2025,Nonsense,5.00,,",
    "13/03/2025,Neg,-5.00,,", "13/03/2025,Three,1.500,,", "2025,Year only,5.00,,", "13/03/2025,Text amount,five hundred,,",
    ",,,,", "Date,Narration,Debit,Credit,Balance", "*** End of statement ***,,,,", "Summary,,,,", "Legend,Dr = debit 5.00,,,",
    "Rs.250.00,,,,", "777,,,,", ",Cafe 777,,,", "12:30,,,,", ",VALUE DATE 12.03.2025,,,", ",IGST 18.00,,,", ",TXN AT 10.30 HRS,,,",
]
BASE = "Date,Narration,Debit,Credit,Balance\n12/03/2025,Tea,10.00,,990.00\n13/03/2025,Cake,25.00,,965.00\n14/03/2025,Pay,,100.00,1065.00\n"


def test_an_odd_line_anywhere_is_accounted_for_line_by_line():
    lines = BASE.splitlines()
    bad = {}
    for odd in ODD:
        for at in (1, 2, 3, 4):
            for tail in ("", ",,,,\nSummary,,,,\n"):
                body = lines[:at] + [odd] + lines[at:]
                data = ("Opening Balance 1,000.00\n" + "\n".join(body) + "\n" + tail).encode()
                try:
                    gone = testaccount.check(data)
                except StatementError:
                    continue
                if gone:
                    bad[(odd, at, bool(tail))] = gone
    assert not bad, list(bad.items())[:8]


def test_odd_lines_in_a_pdf_are_accounted_for_line_by_line():
    from .test_layouts import draw, tab
    C = [(40, "l"), (110, "l"), (400, "r"), (470, "r"), (550, "r")]
    H = ("Date", "Narration", "Debit", "Credit", "Balance")
    odd = [[(40, "Total Amount Due"), (470, "1,349.00", "r")], [(110, "Late charge of Rs 590.00 applied")],
           [(110, "Summary Stores"), (400, "20.00", "r")], [(40, "Legend: Dr = debit 5.00")], [(550, "9,999.00", "r")],
           [(40, "Opening Balance"), (550, "1,000.00", "r")], [(110, "Brought Forward"), (550, "965.00", "r")],
           [(40, "14/03/2025"), (110, "Date and an amount"), (330, "77.00", "r")], [(110, "Ref 412345678901 for 77.00")],
           [(300, "Statement fee 9.00")], [(40, "05/04/2025"), (470, "5.00", "r")], [(110, "Interest 7.25 percent")],
           [(110, "VALUE DATE 12.03.2025")], [(110, "IGST 18.00")], [(110, "Rs.250.00")], [(110, "777")]]
    bad = {}
    for k, extra in enumerate(odd):
        for gap in (10, 14, 40):
            for after in (1, 2):
                rows = [("12/03/2025", "Tea", "10.00", "", "990.00"), ("13/03/2025", "Cake", "25.00", "", "965.00")]
                p = [(40, 30, "Statement period 01/03/2025 to 31/03/2025")] + tab(60, C, H)
                y = 80
                for n, r in enumerate(rows, 1):
                    p += tab(y, C, r)
                    if n == after:
                        p += [(e[0], y + gap, *e[1:]) for e in extra]
                        y += gap
                    y += 16
                data = draw([p], 9)
                gone = testaccount.check(data)
                if gone:
                    bad[(k, gap, after)] = gone
    assert not bad, list(bad.items())[:8]
