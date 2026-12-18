"""read_statement runs in a child process with limits. These tests start real children (about 0.3 s each)."""
import json
import os
import subprocess
import sys

import pytest

from . import NeedsMapping, ParsedStatement, StatementError, read_statement, testkit, _WORKER
from .contract import WORKER_MEMORY, WORKER_SECONDS


def test_the_limits_are_set_in_one_place():
    assert WORKER_SECONDS == 60 and WORKER_MEMORY == 1 << 30


def test_a_file_is_read_in_a_child_process_with_the_same_result():
    from . import read_statement_direct
    for data in (testkit.csv_bytes(), testkit.pdf_bytes(), testkit.xlsx_bytes()):
        assert read_statement(data).as_dict() == read_statement_direct(data).as_dict()


def test_needs_mapping_and_options_cross_the_pipe():
    csv = b"When,What,How much\n13/03/2025,Coffee,120.00\n"
    nm = read_statement(csv)
    assert isinstance(nm, NeedsMapping) and nm.reason
    ps = read_statement(csv, mapping={"header_row": 0, "date": 0, "description": 1, "amount": 2}, unmarked="out",
                        date_order="dmy")
    assert isinstance(ps, ParsedStatement) and ps.rows[0].direction == "out"


def test_errors_cross_the_pipe_with_their_codes():
    pdf = testkit.pdf_bytes(password="s3cret")
    with pytest.raises(StatementError) as e:
        read_statement(pdf)
    assert e.value.code == "password_needed"
    with pytest.raises(StatementError) as e:
        read_statement(pdf, "wrong")
    assert e.value.code == "password_wrong" and "wrong" not in e.value.message
    assert read_statement(pdf, "s3cret").rows


def test_a_limit_of_time_stops_the_child_with_too_complex():
    with pytest.raises(StatementError) as e:
        read_statement(testkit.csv_bytes(), seconds=0.01)  # not even enough to start Python
    assert e.value.code == "too_complex"


def test_a_limit_of_memory_stops_the_child_with_too_complex():
    with pytest.raises(StatementError) as e:
        read_statement(testkit.pdf_bytes(), memory=40 * 1024 * 1024)
    assert e.value.code == "too_complex"


def test_a_crashing_child_gives_a_plain_error(monkeypatch):
    import api.services.statements as pkg
    monkeypatch.setattr(pkg, "_WORKER", _WORKER.with_name("does_not_exist.py"))
    with pytest.raises(StatementError) as e:
        read_statement(testkit.csv_bytes())
    assert e.value.code == "too_complex"


def test_the_child_gets_neither_the_environment_nor_arguments_with_the_file(monkeypatch):
    seen = {}
    real = subprocess.Popen

    def spy(args, **kw):
        seen["args"], seen["env"] = list(args), kw.get("env")
        return real(args, **kw)

    monkeypatch.setenv("WALLY_SECRET_KEY", "super-secret-value")
    monkeypatch.setattr(subprocess, "Popen", spy)
    read_statement(testkit.pdf_bytes(password="s3cret"), password="s3cret")
    assert seen["env"] == {}  # nothing of Wally's environment is passed on
    assert all("s3cret" not in a and "super-secret-value" not in a for a in seen["args"])
    assert seen["args"][:2] == [sys.executable, "-I"]


def test_the_worker_prints_nothing_but_its_answer():
    head = json.dumps({"password": None, "parser": None, "mapping": None, "unmarked": None, "date_order": None,
                       "memory": WORKER_MEMORY}).encode()
    data = testkit.csv_bytes()
    out = subprocess.run([sys.executable, "-I", str(_WORKER)], input=len(head).to_bytes(4, "big") + head +
                         len(data).to_bytes(8, "big") + data, capture_output=True, env={}, timeout=60)
    assert out.returncode == 0 and out.stderr == b"" and json.loads(out.stdout)["ok"] is True


def test_arguments_are_checked_before_a_child_starts():
    for kw in ({"unmarked": "x"}, {"date_order": "x"}, {"mapping": [1]}, {"password": 5}, {"parser": 5}):
        with pytest.raises(StatementError) as e:
            read_statement(testkit.csv_bytes(), **kw)
        assert e.value.code == "unsupported"
