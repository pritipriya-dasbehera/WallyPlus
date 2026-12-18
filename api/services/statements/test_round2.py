"""Findings N1 to N13 of the round 2 review, one test each (the layouts are in test_layouts.py)."""
import io
import os
import signal
import subprocess
import sys
import threading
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
from .test_layouts import draw, tab

P = "Statement period: 01/03/2025 to 31/03/2025\n"
HEAD = "Date,Narration,Debit,Credit\n"
HB = "Date,Narration,Debit,Credit,Balance\n"
C = [(40, "l"), (110, "l"), (400, "r"), (470, "r"), (550, "r")]
H = ("Date", "Narration", "Debit", "Credit", "Balance")


def rows(ps):
    return [(r.date.day, r.amount, r.direction) for r in ps.rows]


# ---- N1: numbers in text columns are text ----

def test_n1_a_long_statement_with_references_and_numbers_in_the_narration_reads_completely():
    def make(n, text):
        bal = 100000
        for i in range(n):
            bal -= 1
            yield (f"{1 + i * 27 // n:02d}/03/2025", text.format(i=i), "1.00", "", f"{bal:,}.00")
    for text in ("UPI/DR/4123{i:08d}/SHOP {i}/shop@okbank", "SHOP NUMBER {i}", "SHOP IN TOWN",
                 "CHQ 412345 PAID", "Payment for invoice 12 in town"):
        ps = read(testkit.pdf_bytes(rows=list(make(120, text)), per_page=40,
                                    preamble=("Account No: XXXXXX4321", "Statement period: 01/03/2025 to 31/03/2025", "Opening Balance 100,000.00")))
        assert len(ps.rows) == 120 and ps.unread == [] and ps.balance.verified == 120, text
        assert all(r.amount == D("1.00") and r.direction == "out" for r in ps.rows), text


def test_n1_a_single_amount_in_a_column_is_still_found_and_a_number_under_its_header_in_the_narration_is_not():
    p = tab(60, C, H) + [(40, 80, "03/03/2025"), (110, 80, "Invoice 12 for goods"), (470, 80, "9.00", "r"), (550, 80, "9.00", "r"),
                         (40, 96, "13/03/2025"), (110, 96, "Tea 7"), (400, 96, "5.00", "r"), (550, 96, "4.00", "r")]
    assert rows(read(draw([p], 9))) == [(3, D("9.00"), "in"), (13, D("5.00"), "out")]


# ---- N2: nothing dropped without a notice ----

def test_n2_payees_starting_like_totals_and_headings_are_transactions():
    ps = read((P + HEAD + "01/03/2025,TOTAL ENERGIES FUEL,1500.00,\n13/03/2025,CF Fitness Club,900.00,\n"
               "14/03/2025,BF Traders,70.00,\n15/03/2025,Statement fee,10.00,\n16/03/2025,Generated invoice,5.00,\n"
               "17/03/2025,End of month charge,6.00,\n").encode())
    assert [r.raw for r in ps.rows] == ["TOTAL ENERGIES FUEL", "CF Fitness Club", "BF Traders", "Statement fee",
                                        "Generated invoice", "End of month charge"] and ps.unread == []


def test_n2_undated_lines_that_start_like_a_footer_but_hold_an_amount_are_not_dropped():
    ps = read((P + HEAD + "13/03/2025,Tea,10.00,\n,Statement fee,99.00,\n,Generated charge,5.00,\n,End of month charge,6.00,\n").encode())
    assert [r.amount for r in ps.rows] == [D("10.00")] and len(ps.unread) == 3  # reported, never a row, never silent
    ps = read((P + HB + "13/03/2025,Tea,10.00,,990.00\n,Statement fee,99.00,,891.00\n").encode())
    assert [r.amount for r in ps.rows] == [D("10.00"), D("99.00")] and any("took the date" in w for w in ps.warnings)


def test_n2_a_row_before_the_first_recognised_header_is_reported():
    ps = read((P + "Posted,What,Debit\n03/03/2025,Lost one,500.00\n04/03/2025,Lost two,600.00\n" + HEAD + "13/03/2025,Tea,10.00,\n").encode())
    assert [r.raw for r in ps.rows] == ["Tea"] and len(ps.unread) == 2 and "before the first header" in ps.unread[0].reason


def test_n2_text_with_an_amount_that_cannot_be_placed_is_reported():
    ps = read((P + HEAD + ",Late charge of Rs 590.00 applied,,\n13/03/2025,Tea,10.00,\n").encode())
    assert len(ps.rows) == 1 and len(ps.unread) == 1 and "590.00" in ps.unread[0].text


def test_n2_a_date_and_an_amount_in_the_text_of_an_unreadable_date_row_is_reported():
    ps = read((P + HEAD + "13/03/2025,Tea,10.00,\n2025 March 14,Refund of 500.00,,\n").encode())
    assert len(ps.unread) == 1 and "date" in ps.unread[0].reason


def test_n2_cells_beyond_the_column_limit_are_not_cut_off():
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["Date", "Narration", "Debit", "Credit"])
    ws.append(["13/03/2025", "Tea", 10])
    ws.cell(3, 150).value = 777.0
    b = io.BytesIO()
    wb.save(b)
    with pytest.raises(StatementError) as e:
        reader.read(b.getvalue())
    assert e.value.code == "too_large" and "columns" in e.value.message
    import xlwt
    w = xlwt.Workbook()
    s = w.add_sheet("a")
    for j, v in enumerate(["Date", "Narration", "Debit"]):
        s.write(0, j, v)
    s.write(1, 150, 777)
    b = io.BytesIO()
    w.save(b)
    with pytest.raises(StatementError) as e:
        reader.read(b.getvalue())
    assert e.value.code == "too_large"


# ---- N3: carried dates ----

def test_n3_a_date_is_carried_only_when_the_row_above_was_read():
    ps = read((P + HEAD + "01/03/2025,A,50.00,\n15-Mrz-2025,B,60.00,\n,C,70.00,\n").encode())
    assert [r.raw for r in ps.rows] == ["A"] and len(ps.unread) == 2  # B has no readable date, so C cannot borrow one


def test_n3_a_date_is_not_carried_when_the_balance_disagrees_or_there_is_no_description():
    ps = read((P + HB + "01/03/2025,A,50.00,,950.00\n,B,60.00,,100.00\n").encode())
    assert len(ps.rows) == 1 and "cannot be tied" in ps.unread[0].reason
    ps = read((P + HB + "01/03/2025,A,50.00,,950.00\n,,60.00,,890.00\n").encode())
    assert len(ps.rows) == 1 and ps.unread == [] and any("1 lines with figures but no date, amount or description" in w for w in ps.warnings)
    ps = read((P + HB + "01/03/2025,A,50.00,,950.00\n,B,60.00,,890.00\n").encode())
    assert len(ps.rows) == 2 and ps.rows[1].date.day == 1


def test_n3_a_summary_block_after_the_table_makes_no_rows():
    ps = read((P + HB + "01/03/2025,A,50.00,,950.00\n13/03/2025,B,,100.00,1050.00\n\nStatement Summary\n"
               ",,50.00,100.00,1050.00\n").encode())
    assert len(ps.rows) == 2 and ps.unread == [] and any("1 lines with figures but no date, amount or description" in w for w in ps.warnings)
    # a summary line with words and figures after the end marker is reported, not dropped
    ps = read((P + HB + "01/03/2025,A,50.00,,950.00\n13/03/2025,B,,100.00,1050.00\n\nStatement Summary\n"
               ",Dr Count 1 Cr Count 1,50.00,100.00,1050.00\n").encode())
    assert len(ps.rows) == 2 and len(ps.unread) == 1
    ps = read((P + HB + "01/03/2025,A,50.00,,950.00\n13/03/2025,B,60.00,,890.00\n,,110.00,,\n").encode())
    assert len(ps.rows) == 2 and ps.unread == [] and any("1 lines with figures but no date, amount or description" in w for w in ps.warnings)  # bare numbers: counted


def test_n3_a_date_is_not_carried_across_tables():
    ps = read((P + HEAD + "20/03/2025,A,50.00,\n\nSecond account\n" + HEAD + ",B,70.00,\n02/03/2025,C,5.00,\n").encode())
    assert [r.raw for r in ps.rows] == ["A", "C"] and len(ps.unread) == 1


# ---- N4: directions ----

def test_n4_a_minus_alone_decides_nothing():
    ps = read((P + "Date,Description,Amount\n01/03/2025,Shop,1250.00\n12/03/2025,Cafe,99.00\n23/03/2025,Payment received,-5000.00\n").encode())
    assert [r.direction for r in ps.rows] == ["", "", ""] and ps.needs_direction and ps.direction_question == "unmarked"
    assert [r.direction for r in read((P + "Date,Description,Amount\n01/03/2025,Shop,1250.00\n23/03/2025,Payment,-5000.00\n").encode(),
                                      unmarked="out").rows] == ["out", "in"]


def test_n4_type_words_that_prove_nothing():
    ps = read((P + "Date,Description,Type,Amount\n01/03/2025,Shop,Credit Card,1250.00\n13/03/2025,Shop,Debit Card,10.00\n"
               "14/03/2025,Interest,Interest Paid,3.00\n15/03/2025,Card bill,Payment,5000.00\n").encode())
    assert [r.direction for r in ps.rows] == ["", "", "", ""] and ps.needs_direction


def test_n4_paid_to_and_received_from_are_proof_and_conflicts_leave_it_empty():
    ps = read(b"Date,Transaction Details,Amount\n13/03/2025,Paid to Corner Shop,Rs.250\n14/03/2025,Received from Ann,Rs.900\n")
    assert [(r.direction, r.direction_source) for r in ps.rows] == [("out", "text"), ("in", "text")]
    ps = read(b"Date,Transaction Details,Amount,Dr/Cr\n13/03/2025,Paid to Corner Shop,Rs.250,CR\n")
    assert [(r.direction, r.direction_source) for r in ps.rows] == [("", "conflict")]


def test_n4_without_the_kind_a_card_reading_is_never_ok():
    csv = (P + "Date,Narration,Debit,Credit,Balance\nOpening Balance,,,,0.00\n01/03/2025,Shop,100.00,,100.00\n"
           "02/03/2025,Pay,,30.00,70.00\n03/03/2025,Shop2,20.00,,90.00\n")
    ps = read(csv.encode())
    # the columns say out/in and the balances only fit the other way round, but without the kind that is not proof
    assert ps.balance.status == "not_checked" and ps.balance.card_fit and not ps.balance.rest_ok
    assert ps.balance.convention == "" and ps.account_kind == "" and any("card account" in w for w in ps.warnings)
    ps = read(csv.encode(), account_kind="card")
    assert ps.balance.status == "ok" and ps.balance.convention == "card" and not ps.balance.card_fit
    assert read(csv.encode(), account_kind="bank").balance.status == "broken"
    # the same without an opening balance: never rest_ok for the card reading
    ps = read(csv.replace("Opening Balance,,,,0.00\n", "").encode())
    assert ps.balance.status == "not_checked" and not ps.balance.rest_ok


def test_n4_invalid_account_kind_is_refused():
    with pytest.raises(StatementError):
        read(testkit.csv_bytes(), account_kind="pension")


# ---- N5 / N9: the date question ----

def test_n5_n9_ordinary_files_do_not_raise_the_date_question():
    csv = ("Statement From : 01/03/2025 To : 31/03/2025\nDate,Narration,Chq./Ref.No.,Value Dt,Withdrawal Amt.,Deposit Amt.,Closing Balance\n"
           "03/03/25,A,,03/03/25,50.00,,950.00\n05/03/25,B,,05/03/25,60.00,,890.00\n")
    ps = read(csv.encode())
    assert not ps.date_order_ambiguous and ps.rows[0].date.isoformat() == "2025-03-03"
    ps = read(b"Date,Narration,Withdrawal Amt.,Deposit Amt.,Closing Balance\n03/03/25,A,50.00,,950.00\n13/03/25,B,60.00,,890.00\n25/03/25,C,,10.00,900.00\n")
    assert not ps.date_order_ambiguous and [r.date.day for r in ps.rows] == [3, 13, 25]


def test_n5_the_sort_order_alone_does_not_decide():
    ps = read(b"Date,Narration,Debit,Credit\n01/02/2025,A,1.00,\n03/01/2025,B,1.00,\n05/01/2025,C,1.00,\n")
    assert ps.date_order_ambiguous and ps.date_order == "mdy"  # the sort order picks the default, the question stays


# ---- N6 ----

def test_n6_a_line_that_starts_with_a_time_does_not_stop_the_joining():
    ps = read(_upi())
    assert ps.rows[0].refs == ["412345678901"] and ps.unread == []


def _upi():
    from .test_layouts import upi_a
    return upi_a()


# ---- N7: stray quotes ----

def test_n7_two_stray_quotes_do_not_merge_rows():
    csv = P + 'Date,Narration,Debit,Credit\n01/03/2025,A,50.00,\n12/03/2025,"Bob shop,75.00,\n13/03/2025,"Cafe,1.00,\n14/03/2025,D,2.00,\n'
    ps = read(csv.encode())
    assert [r.amount for r in ps.rows] == [D("50.00"), D("75.00"), D("1.00"), D("2.00")] and any("quote" in w for w in ps.warnings)


def test_n7_a_real_multi_line_narration_is_kept():
    csv = P + 'Date,Narration,Debit,Credit\n01/03/2025,"line one\nline two",50.00,\n02/03/2025,B,1.00,\n'
    ps = read(csv.encode())
    assert len(ps.rows) == 2 and ps.warnings == []


# ---- N8: stdout ----

def test_n8_xlrd_notes_and_plugin_prints_never_reach_the_answer(tmp_path):
    from . import read_statement
    x = testkit.xls_bytes()
    assert len(read_statement(x + b"\0" * 7).rows) == 4  # xlrd prints a note about the extra bytes
    # a plugin that prints, in a private copy of the package
    import shutil
    root = tmp_path / "copy"
    dst = root / "api" / "services" / "statements"
    (root / "api" / "services").mkdir(parents=True)
    (root / "api" / "__init__.py").write_text("")
    (root / "api" / "services" / "__init__.py").write_text("")
    shutil.copytree(os.path.dirname(__file__), dst, ignore=shutil.ignore_patterns("__pycache__", "test_*"))
    (dst / "parsers" / "noisy").mkdir()
    (dst / "parsers" / "noisy" / "__init__.py").write_text(
        'ID, LABEL, VERSION, KINDS = "noisy", "Noisy", "1", ("csv",)\ndef matches(doc):\n    print("checking")\n    return 0.9\n'
        'def parse(doc):\n    print("parsing")\n    raise ValueError\n')
    code = ("import sys; sys.path.insert(0, %r)\nfrom api.services.statements import read_statement, testkit\n"
            "r = read_statement(testkit.csv_bytes()); print(len(r.rows), r.plugin_failures)\n") % str(root)
    out = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, cwd=str(root), timeout=60)
    assert out.stdout.strip() == "4 [{'id': 'noisy', 'error': 'ValueError'}]", (out.stdout, out.stderr[-500:])


# ---- N10: cell styles ----

def test_n10_dashes_and_nil_are_empty_cells():
    ps = read((P + HB + "03/03/2025,A,50.00,-,950.00\n13/03/2025,B,NIL,60.00,1010.00\n14/03/2025,C,NA,—,1010.00\n").encode())
    assert rows(ps) == [(3, D("50.00"), "out"), (13, D("60.00"), "in")] and ps.unread == [] and any("zero" in w for w in ps.warnings)


# ---- N11: the child process ----

def test_n11_the_child_stops_when_its_parent_is_killed(tmp_path):
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    worker = os.path.join(os.path.dirname(__file__), "_worker.py")
    (tmp_path / "slow.py").write_text(
        "import os, sys, time\nsys.stdin.buffer.read()\nopen(%r, 'w').write(str(os.getpid()))\n"
        "exec(open(%r).read().replace('if __name__ == \"__main__\":', 'if False:'))\n_watch_parent()\ntime.sleep(60)\n"
        % (str(tmp_path / "pid"), worker))
    (tmp_path / "parent.py").write_text(
        "import sys\nsys.path.insert(0, %r)\nimport api.services.statements as S\nS._WORKER = %r\nS.read_statement(b'x')\n"
        % (root, str(tmp_path / "slow.py")))
    p = subprocess.Popen([sys.executable, "-B", str(tmp_path / "parent.py")], stderr=subprocess.DEVNULL)
    for _ in range(100):
        if (tmp_path / "pid").exists() and (tmp_path / "pid").read_text():
            break
        time.sleep(0.1)
    pid = int((tmp_path / "pid").read_text())
    p.kill()
    p.wait()
    for _ in range(60):
        try:
            os.kill(pid, 0)
            with open(f"/proc/{pid}/stat") as f:
                if f.read().split(")")[1].split()[0] == "Z":
                    return
        except (ProcessLookupError, FileNotFoundError):
            return
        time.sleep(0.2)
    os.kill(pid, signal.SIGKILL)  # the child this test started
    pytest.fail("the child kept running after its parent was killed")


def test_n11_at_most_two_files_are_read_at_once_and_the_others_wait():
    from . import read_statement
    import api.services.statements as S
    seen, peak, lock = [0], [0], threading.Lock()
    real = subprocess.Popen

    class Spy:
        def __init__(self, *a, **k):
            self.p = real(*a, **k)
            with lock:
                seen[0] += 1
                peak[0] = max(peak[0], seen[0])

        def communicate(self, *a, **k):
            try:
                return self.p.communicate(*a, **k)
            finally:
                with lock:
                    seen[0] -= 1

        def __getattr__(self, n):
            return getattr(self.p, n)
    results = []
    orig = subprocess.Popen
    subprocess.Popen = Spy
    try:
        ts = [threading.Thread(target=lambda: results.append(len(read_statement(testkit.csv_bytes()).rows))) for _ in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
    finally:
        subprocess.Popen = orig
    assert results == [4] * 6 and peak[0] <= 2


def test_n11_a_file_that_waits_too_long_for_its_turn_gets_a_plain_error(monkeypatch):
    import api.services.statements as S
    monkeypatch.setattr(S, "PARALLEL_WAIT", 0.05)
    held = [S._turns.acquire() for _ in range(2)]
    try:
        with pytest.raises(StatementError) as e:
            S.read_statement(testkit.csv_bytes())
        assert e.value.code == "too_complex" and "busy" in e.value.message
    finally:
        for _ in held:
            S._turns.release()


def test_n11_the_cpu_limit_is_set_in_the_child():
    src = open(os.path.join(os.path.dirname(__file__), "_worker.py")).read()
    assert "RLIMIT_CPU" in src and "RLIMIT_AS" in src and "getppid" in src


def test_n11_plugin_failures_come_back_as_id_and_error_type(tmp_path, caplog):
    from . import read_statement, registry, parsers
    d = tmp_path / "boomy"
    d.mkdir()
    # the child process loads plugins from the real package, so the failure is checked on the direct path
    parsers.__path__.append(str(tmp_path))
    try:
        (d / "__init__.py").write_text('ID, LABEL, VERSION, KINDS = "boomy_csv", "Boomy", "1", ("csv",)\n'
                                       'def matches(doc): return 0.9\ndef parse(doc): raise KeyError("SECRET-CONTENT")\n')
        registry.discover(refresh=True)
        ps = read(testkit.csv_bytes(), parser=None)
        assert ps.plugin_failures == [{"id": "boomy_csv", "error": "KeyError"}] and "SECRET" not in str(ps.as_dict())
    finally:
        parsers.__path__.remove(str(tmp_path))
        sys.modules.pop(f"{parsers.__name__}.boomy", None)
        registry.discover(refresh=True)


def test_n11_the_answer_is_limited(monkeypatch):
    import api.services.statements as S
    monkeypatch.setattr(S, "MAX_ANSWER", 100)
    with pytest.raises(StatementError) as e:
        S.read_statement(testkit.csv_bytes())
    assert e.value.code == "too_complex"


# ---- finding 11 again ----

def test_footer_close_below_the_last_row_is_not_joined_when_it_starts_in_the_date_column():
    p = tab(60, C, H) + tab(80, C, ("01/03/2025", "Shop", "50.00", "", "950.00")) + [(40, 89, "Contact us at 1800 000 111 for help")]
    ps = read(draw([p], 9))
    assert ps.rows[0].raw == "Shop"


# ---- N12 / N13 / other ----

def test_n13_zero_rows_and_transaction_total_lines_are_skipped_with_a_warning():
    ps = read((P + HB + "01/03/2025,Opening Balance,,,1000.00\n03/03/2025,A,50.00,,950.00\n13/03/2025,Mandate check,0.00,0.00,950.00\n"
               "TRANSACTION TOTAL,,50.00,0.00,\n").encode())
    assert len(ps.rows) == 1 and ps.unread == []
    assert any("zero" in w for w in ps.warnings) and any("total" in w for w in ps.warnings)


def test_three_decimals_are_reported_when_the_rest_of_the_file_does_not_settle_them():
    ps = read((P + HEAD + "13/03/2025,Rent,1.500,\n14/03/2025,Pay,,25.000\n").encode())
    assert any("three decimals" in w for w in ps.warnings) and len(ps.rows) == 2
    ps = read((P + HEAD + "13/03/2025,Rent,1.500,\n14/03/2025,Pay,,25.00\n").encode())
    assert len(ps.rows) == 1 and "three decimals" in ps.unread[0].reason


def test_an_empty_result_has_a_warning():
    from .contract import ParsedStatement
    from .finish import finish
    assert "No transactions" in finish(ParsedStatement()).warnings[0]


def test_running_out_of_memory_is_too_complex(monkeypatch):
    def boom(*a, **k):
        raise MemoryError
    monkeypatch.setattr(reader, "_extract", boom)
    with pytest.raises(StatementError) as e:
        reader.read(testkit.pdf_bytes())
    assert e.value.code == "too_complex"


# ---- the final round: faults 1 to 5 ----

HDR2 = ("Date", "Narration", "Credit", "Debit", "Balance")  # the second table lists credit first


def test_fault1_a_later_table_with_other_columns_uses_its_own():
    p = (tab(60, C, H) + tab(80, C, ("01/03/2025", "Shop", "50.00", "", "950.00"))
         + [(40, 120, "Second account")] + tab(140, C, HDR2)
         + tab(160, C, ("02/03/2025", "Salary", "300.00", "", "1,300.00")) + tab(176, C, ("03/03/2025", "Rent", "", "200.00", "1,100.00")))
    ps = read(draw([p], 9))
    assert [(r.raw, r.amount, r.direction) for r in ps.rows] == [("Shop", D("50.00"), "out"), ("Salary", D("300.00"), "in"),
                                                                 ("Rent", D("200.00"), "out")]


def test_fault2_total_lines_and_wrapped_references_never_become_payments():
    p = tab(60, C, H) + tab(80, C, ("01/03/2025", "Shop", "50.00", "", "950.00")) + [(40, 96, ""), (110, 96, "Total Amount Due"), (470, 96, "1,349.00", "r")]
    ps = read(draw([p], 9))
    assert [r.raw for r in ps.rows] == ["Shop"] and len(ps.unread) == 1
    ps = read((P + HB + "01/03/2025,Shop,50.00,,950.00\n,Total Amount Due,1349.00,,\n,Late fee,5.00,,945.00\n").encode())
    # the line above was not read, so "Late fee" cannot borrow a date either: both are reported
    assert [r.raw for r in ps.rows] == ["Shop"] and len(ps.unread) == 2


def test_fault3_payees_starting_with_summary_or_legend_are_rows():
    ps = read((P + HB + "01/03/2025,Summary Stores,50.00,,950.00\n02/03/2025,Legend Cafe,10.00,,940.00\n"
               "03/03/2025,Account Summary Ltd,5.00,,935.00\n").encode())
    assert [r.raw for r in ps.rows] == ["Summary Stores", "Legend Cafe", "Account Summary Ltd"] and ps.unread == []
    ps = read((P + HB + "01/03/2025,A,50.00,,950.00\n03/03/2025,Account Summary Ltd,5.00,,945.00\n,Legend Tea,4.00,,941.00\n02/03/2025,B,1.00,,940.00\n").encode())
    assert [r.raw for r in ps.rows] == ["A", "Account Summary Ltd", "B"] and len(ps.unread) == 1  # never given a date: reported
    ps = read((P + HB + "01/03/2025,A,50.00,,950.00\nSummary,,,,\n,Late fee,9.00,,\n02/03/2025,B,10.00,,940.00\n").encode())
    assert [r.raw for r in ps.rows] == ["A", "B"] and len(ps.unread) == 1 and "after the end" in ps.unread[0].reason


def test_fault5_brought_forward_does_not_replace_the_opening_balance():
    ps = read((P + HB + "Opening Balance,,,,1000.00\n01/03/2025,A,50.00,,950.00\nBrought Forward,,,,950.00\n02/03/2025,B,10.00,,940.00\n").encode())
    assert ps.opening == D("1000.00") and ps.balance.status == "ok"


# ---- the last round: what was left of faults 1, 3 and 5 ----

def _shift(d):
    return [(x - d, a) if a == "r" else (x, a) for x, a in C]


def test_fault1_same_header_words_in_other_places_are_a_new_table():
    c = _shift(70)
    p1 = tab(60, C[:4], H[:4]) + tab(80, C[:4], ("12/03/2025", "A", "50.00", "")) + tab(94, C[:4], ("13/03/2025", "B", "", "10.00"))
    p2 = tab(60, c[:4], H[:4]) + tab(80, c[:4], ("14/03/2025", "Salary", "", "25,000.00")) + tab(94, c[:4], ("15/03/2025", "Refund", "", "300.00"))
    ps = read(draw([p1, p2], 9))
    assert [(r.raw, r.direction) for r in ps.rows] == [("A", "out"), ("B", "in"), ("Salary", "in"), ("Refund", "in")]
    for d in (5, 10, 40, -40, 70):  # with balances too: every row of the second table is read
        c = _shift(d)
        p2 = tab(60, c, H) + tab(80, c, ("14/03/2025", "C", "", "25.00", "985.00")) + tab(94, c, ("15/03/2025", "D", "5.00", "", "980.00"))
        p1 = tab(60, C, H) + tab(80, C, ("12/03/2025", "A", "50.00", "", "950.00")) + tab(94, C, ("13/03/2025", "B", "", "10.00", "960.00"))
        ps = read(draw([p1, p2], 9))
        assert [r.direction for r in ps.rows] == ["out", "in", "in", "out"] and ps.unread == [], d


def test_fault1_a_header_repeated_in_the_same_place_is_only_a_repeat():
    p1 = tab(60, C, H) + tab(80, C, ("12/03/2025", "A", "50.00", "", "950.00"))
    p2 = tab(60, C, H) + tab(80, C, ("13/03/2025", "B", "", "10.00", "960.00"))
    ps = read(draw([p1, p2], 9))
    assert [r.raw for r in ps.rows] == ["A", "B"] and ps.unread == []


def test_fault3_every_undated_line_with_an_amount_after_a_marker_is_reported_or_counted():
    h = P + "Date,Narration,Ref No,Debit,Credit\n12/03/2025,Tea,,10.00,\nSummary,,,,\n"
    for line in (",12345,,77.00,", ",,UPI/Shop,77.00,", ",Shop,,-77.00,", ",Cafe,,77.00 Cr,", ",Taxi,,7x7.00,", ",Paid Shop 77.00,,,",
                 ",\u0422\u0410\u041a\u0421\u0418,,78.00,", "14/03/2025 Shop,,,77.00,", ",Shop,,77.00,88.00"):
        ps = read((h + line + "\n").encode())
        assert [r.raw for r in ps.rows] == ["Tea"] and len(ps.unread) == 1, line
    ps = read((h + ",,,77.00,\n,,,,88.00\n").encode())  # no description at all: counted in one warning
    assert ps.unread == [] and any("2 lines with figures but no date, amount or description" in w for w in ps.warnings)


def test_fault3_a_legend_on_page_one_does_not_keep_the_table_closed_on_the_next_page():
    p1 = tab(60, C, H) + tab(80, C, ("12/03/2025", "A", "50.00", "", "950.00")) + [(40, 110, "Legends: UPI = Unified Payments")]
    p2 = tab(60, C, H) + tab(80, C, ("13/03/2025", "B", "", "10.00", "960.00")) + tab(94, C, ("", "Late fee", "5.00", "", "955.00"))
    ps = read(draw([p1, p2], 9))
    assert [r.raw for r in ps.rows] == ["A", "B", "Late fee"] and ps.unread == []


def test_fault5_a_brought_forward_line_on_a_later_page_is_not_the_opening_balance():
    csv = P + HB + "12/03/2025,A,50.00,,950.00\nBrought Forward,,,,950.00\n13/03/2025,B,10.00,,940.00\n"
    ps = read(csv.encode())
    assert ps.opening == D("1000.00")  # worked out from the first row, not taken from the page carry (950.00)
    assert ps.balance.status != "broken" and any("not used as the opening or closing balance" in w for w in ps.warnings)


def test_fault5_the_opening_line_comes_last_in_a_newest_first_file():
    csv = P + HB + "14/03/2025,B,10.00,,940.00\n12/03/2025,A,50.00,,950.00\nOpening Balance,,,,1000.00\n"
    ps = read(csv.encode())
    assert ps.opening == D("1000.00") and ps.balance.status == "ok" and ps.balance.order == "newest_first"


# ---- the accounting inside the reader: the five findings, and Row.account ----

def test_final1_dated_lines_with_whole_rupees_or_rs_are_never_dropped_as_headings():
    h = P + HEAD + "13/03/2025,Tea,10.00,\n"
    for line in ("14/03/2025,Shop,Rs.250.00,", "14/03/2025,Shop,777,", "14/03/2025,Shop,\"1,777\",", "14/03/2025,Shop,77.5,"):
        ps = read((h + line + "\n").encode())
        assert len(ps.rows) + len(ps.unread) == 2, line


def test_final2_wrapped_narration_with_a_date_a_time_or_a_tax_amount_is_joined_by_position():
    from .test_layouts import draw, tab
    for w in ("VALUE DATE 12.03.2025", "TXN AT 10.30 HRS", "IGST 18.00", "UPI/412345678901/PAYMENT", "Rs.250.00"):
        p = tab(60, C, H)
        y = 80
        for k in range(3):
            p += tab(y, C, (f"{12 + k}/03/2025", f"SHOP{k}", "10.00", "", f"{990 - 10 * k}.00")) + [(110, y + 10, w)]
            y += 28
        ps = read(draw([p], 9))
        assert len(ps.rows) == 3 and ps.unread == [] and all(w in r.raw for r in ps.rows), w


def test_final3_a_carried_forward_line_in_the_middle_is_not_the_closing_balance():
    s = P + HB + "Opening Balance,,,,1000.00\n12/03/2025,A,50.00,,950.00\nCarried Forward,,,,950.00\nBrought Forward,,,,950.00\n13/03/2025,B,20.00,,930.00\n"
    ps = read(s.encode())
    assert ps.closing == D("930.00") and ps.balance.status == "ok"
    new = P + HB + "Closing Balance,,,,930.00\n13/03/2025,B,20.00,,930.00\nCarried Forward,,,,950.00\n12/03/2025,A,50.00,,950.00\nOpening Balance,,,,1000.00\n"
    ps = read(new.encode())
    assert ps.closing == D("930.00") and ps.opening == D("1000.00") and ps.balance.status == "ok"


def test_final4_a_summary_line_is_never_given_a_date():
    s = P + HB + "12/03/2025,A,50.00,,950.00\n13/03/2025,B,20.00,,930.00\n,Summary of debits,70.00,,1000.00\n"
    ps = read(s.encode())
    assert [r.raw for r in ps.rows] == ["A", "B"] and len(ps.unread) == 1


def test_account_on_a_row_is_in_the_json_validated_and_stops_the_balance_check():
    from .contract import ParsedStatement, Row
    from .finish import finish
    from . import registry
    import datetime
    def row(a, acct, bal):
        return Row(date=datetime.date(2025, 3, 1), name="x", raw="x", amount=D(a), direction="out", balance=D(bal), account=acct)
    ps = ParsedStatement(rows=[row("10", "A", "990"), row("10", "B", "500")], opening=D("1000"))
    assert Row.from_dict(ps.rows[0].as_dict()).account == "A"
    out = finish(ps)
    assert out.balance.status == "not_checked" and any("different accounts" in w for w in out.warnings)
    one = finish(ParsedStatement(rows=[row("10", "A", "990"), row("10", "A", "980")], opening=D("1000")))
    assert one.balance.status == "ok"
    bad = ParsedStatement(rows=[row("10", "x" * 101, "990")])
    with pytest.raises(TypeError):
        registry.validate(bad)
