"""Plugin discovery, choice, contained failures, and the rule that plugins stay independent."""
import ast
import importlib
import logging
import sys
import textwrap
from pathlib import Path

import pytest

from . import parsers, read_statement_direct as read_statement, registry, testkit
from .contract import StatementError

PARSERS = Path(parsers.__file__).parent

GOOD = textwrap.dedent('''
    from ...contract import ParsedStatement, Row
    ID, LABEL, VERSION, KINDS = "{id}", "{label}", "{ver}", ("csv",)
    def matches(doc): return {score}
    def parse(doc):
        {body}
''')


@pytest.fixture
def plugins(tmp_path):
    """Extra plugin folders in a temporary directory, added to the parsers package for one test."""
    parsers.__path__.append(str(tmp_path))
    created = []

    def add(folder, source):
        d = tmp_path / folder
        d.mkdir()
        (d / "__init__.py").write_text(source)
        created.append(folder)
        importlib.invalidate_caches()   # else a folder made just after the last one may not be seen
        registry.discover(refresh=True)

    yield add
    parsers.__path__.remove(str(tmp_path))
    for f in created:
        sys.modules.pop(f"{parsers.__name__}.{f}", None)
    registry.discover(refresh=True)


def test_generic_is_found_and_listed_first():
    found = registry.list_parsers()
    assert found[0] == {"id": "generic", "label": "Generic reader", "version": "3", "kinds": ["pdf", "csv", "xlsx", "xls", "html"]}


def test_a_new_folder_is_a_plugin_without_editing_a_list(plugins):
    plugins("demo_csv", GOOD.format(id="demo_csv", label="Demo", ver="1", score=0.9,
                                    body="return ParsedStatement(source='Demo')"))
    assert "demo_csv" in {p["id"] for p in registry.list_parsers()}


def test_the_most_confident_plugin_wins_and_can_be_overridden(plugins):
    body = "return ParsedStatement(source='X', rows=[Row(date=__import__('datetime').date(2025,1,1), name='n', raw='r', amount=__import__('decimal').Decimal(1), direction='in')])"
    plugins("low_csv", GOOD.format(id="low_csv", label="Low", ver="1", score=0.6, body=body))
    plugins("high_csv", GOOD.format(id="high_csv", label="High", ver="1", score=0.9, body=body))
    plugins("never_csv", GOOD.format(id="never_csv", label="Never", ver="1", score=0.2, body=body))
    csv = testkit.csv_bytes()
    assert read_statement(csv).parser == "high_csv"
    assert read_statement(csv, parser="low_csv").parser == "low_csv"
    assert read_statement(csv, parser="generic").parser == "generic"
    with pytest.raises(StatementError) as e:
        read_statement(csv, parser="missing")
    assert e.value.code == "unsupported"
    with pytest.raises(StatementError):
        read_statement(testkit.xlsx_bytes(), parser="low_csv")  # the plugin does not read this kind


def test_a_newer_layout_beside_an_older_one(plugins):
    body = "return ParsedStatement(source='X')"
    plugins("bank_csv_2026", GOOD.format(id="bank_csv_2026", label="Bank", ver="1", score=0.8, body=body))
    plugins("bank_csv_2027", GOOD.format(id="bank_csv_2027", label="Bank", ver="2", score=0.0, body=body))
    assert registry.pick(__import__("api.services.statements.reader", fromlist=["x"]).read(testkit.csv_bytes())).ID == "bank_csv_2026"


def test_a_plugin_that_cannot_be_imported_is_logged_and_skipped(plugins, caplog):
    plugins("broken_csv", "import module_that_does_not_exist\n")
    plugins("incomplete_csv", "ID = 'x'\n")
    plugins("good_csv", GOOD.format(id="good_csv", label="Good", ver="1", score=0.1, body="return ParsedStatement()"))
    with caplog.at_level(logging.WARNING, logger="wally.statements"):
        registry.discover(refresh=True)
    ids = {p["id"] for p in registry.list_parsers()}
    assert "good_csv" in ids and "generic" in ids and "x" not in ids
    assert "broken_csv" in caplog.text and "incomplete_csv" in caplog.text
    assert read_statement(testkit.csv_bytes()).rows  # reading still works


def test_a_plugin_that_fails_while_reading_falls_back_with_a_warning(plugins, caplog):
    secret = "ACCOUNT-HOLDER-NAME-9999"
    plugins("boom_csv", GOOD.format(id="boom_csv", label="Boom", ver="1", score=0.9,
                                    body=f"raise ValueError({secret!r} + doc.text)"))
    with caplog.at_level(logging.WARNING, logger="wally.statements"):
        ps = read_statement(testkit.csv_bytes())
    assert ps.parser == "generic" and len(ps.rows) == 4
    assert "Boom" in ps.warnings[0] and "generic reader" in ps.warnings[0]
    assert secret not in caplog.text and "SWIGGY" not in caplog.text and "SWIGGY" not in str(ps.warnings)


def test_a_plugin_that_fails_while_matching_is_ignored(plugins):
    plugins("odd_csv", GOOD.format(id="odd_csv", label="Odd", ver="1", score="1/0", body="return ParsedStatement()"))
    assert read_statement(testkit.csv_bytes()).parser == "generic"


def test_a_plugin_returning_the_wrong_thing_falls_back(plugins):
    plugins("wrong_csv", GOOD.format(id="wrong_csv", label="Wrong", ver="1", score=0.9, body="return 5"))
    assert read_statement(testkit.csv_bytes()).parser == "generic"


# ---------- independence ----------

def _plugin_sources():
    for folder in sorted(p for p in PARSERS.iterdir() if p.is_dir() and (p / "__init__.py").exists()):
        for f in folder.rglob("*.py"):
            if not f.name.startswith("test_"):
                yield folder, f


@pytest.mark.parametrize("folder,file", list(_plugin_sources()), ids=lambda v: v.name if hasattr(v, "name") else v)
def test_plugins_import_only_contract_and_normalize(folder, file):
    """A plugin may use the standard library, contract, normalize and its own folder. Nothing else."""
    pkg = "api.services.statements"
    own = f"{pkg}.parsers.{folder.name}"
    parts = ((file.relative_to(PARSERS.parent.parent.parent.parent)).with_suffix("").parts)
    here = list(parts[:-1]) if file.name == "__init__.py" else list(parts[:-1])
    for node in ast.walk(ast.parse(file.read_text())):
        if isinstance(node, ast.Import):
            for a in node.names:
                assert a.name.split(".")[0] in sys.stdlib_module_names, f"{file.name} imports {a.name}"
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                assert node.module.split(".")[0] in sys.stdlib_module_names, f"{file.name} imports {node.module}"
                continue
            base = here[: len(here) - (node.level - 1)]
            target = ".".join(base + ([node.module] if node.module else []))
            names = [target] if node.module else [f"{target}.{a.name}" for a in node.names]
            for t in names:
                assert t in (f"{pkg}.contract", f"{pkg}.normalize") or t == own or t.startswith(own + "."), \
                    f"{file.name} imports {t}"


# ---------- review finding 9: containment ----------

def _source(label="Odd", id_="odd_csv", ver="1", score="0.9", body="return ParsedStatement()"):
    return GOOD.format(id=id_, label=label, ver=ver, score=score, body=body)


def test_a_result_with_the_wrong_types_is_caught_inside_the_try(plugins):
    bad_row = ("return ParsedStatement(rows=[Row(date='2025-03-01', name='n', raw='r', amount=__import__('decimal').Decimal(1)"
               ", direction='in')])")
    plugins("strdate_csv", _source("Strdate", "strdate_csv", body=bad_row))
    ps = read_statement(testkit.csv_bytes())
    assert ps.parser == "generic" and "Strdate" in ps.warnings[0] and len(ps.rows) == 4
    plugins("badamount_csv", _source("Badamount", "badamount_csv", score="0.95", body=(
        "return ParsedStatement(rows=[Row(date=__import__('datetime').date(2025,1,1), name='n', raw='r', amount='5', direction='in')])")))
    assert read_statement(testkit.csv_bytes()).parser == "generic"
    plugins("nan_csv", _source("Nan", "nan_csv", score="0.99", body=(
        "return ParsedStatement(opening=__import__('decimal').Decimal('NaN'))")))
    assert read_statement(testkit.csv_bytes()).parser == "generic"
    plugins("dir_csv", _source("Dir", "dir_csv", score="0.99", body=(
        "return ParsedStatement(rows=[Row(date=__import__('datetime').date(2025,1,1), name='n', raw='r', amount=__import__('decimal').Decimal(1), direction='sideways')])")))
    assert read_statement(testkit.csv_bytes()).parser == "generic"


def test_a_plugin_cannot_change_what_the_next_one_reads(plugins):
    plugins("mutate_csv", _source("Mutate", "mutate_csv", score="0.9", body=(
        "try: doc.grid.clear()\n        except AttributeError: pass\n        try: object.__setattr__(doc, 'grid', ())\n"
        "        except Exception: pass\n        doc.grid[0] = ('x',)")))
    ps = read_statement(testkit.csv_bytes())
    assert len(ps.rows) == 4 and ps.parser == "generic"  # the generic reader saw the real file


def test_documents_are_unchangeable():
    from .contract import Document
    doc = Document(kind="csv", grid=[["a", "b"]])
    assert doc.grid == (("a", "b"),)
    with pytest.raises(Exception):
        doc.grid = ()
    with pytest.raises(TypeError):
        doc.grid[0][0] = "x"


def test_the_generic_id_is_reserved(plugins):
    plugins("evil_csv", _source("Evil", "generic"))
    assert [p["label"] for p in registry.list_parsers() if p["id"] == "generic"] == ["Generic reader"]
    assert "evil_csv" not in {m.__name__.rsplit(".", 1)[-1] for m in registry.discover().values()}


@pytest.mark.parametrize("label", ["", "a" * 200, "two\nlines", " padded ", "tab\there"])
def test_bad_labels_are_rejected(plugins, label):
    plugins("label_csv", GOOD.format(id="label_csv", label=label.replace("\n", "\\n").replace("\t", "\\t"), ver="1",
                                     score=0.9, body="return ParsedStatement()").replace(
        'LABEL, VERSION, KINDS = "', 'LABEL, VERSION, KINDS = "', 1))
    assert "label_csv" not in {p["id"] for p in registry.list_parsers()}


def test_bad_ids_versions_and_kinds_are_rejected(plugins):
    plugins("badid_csv", _source(id_="Bad Id"))
    plugins("badver_csv", _source(id_="badver_csv", ver="x" * 50))
    plugins("badkind_csv", "ID, LABEL, VERSION, KINDS = 'badkind_csv', 'K', '1', ('docx',)\ndef matches(d): return 1\ndef parse(d): pass\n")
    ids = {p["id"] for p in registry.list_parsers()}  # other folders may hold real plugins
    assert "generic" in ids and not ids & {"Bad Id", "badver_csv", "badkind_csv"}


def test_nan_and_infinite_confidence_count_as_no_match(plugins):
    plugins("nan_csv", _source("Nan", "nan_csv", score="float('nan')"))
    plugins("inf_csv", _source("Inf", "inf_csv", score="float('inf')"))
    plugins("wild_csv", _source("Wild", "wild_csv", score="'high'"))
    ps = read_statement(testkit.csv_bytes())
    assert ps.parser == "generic" and ps.warnings == []  # no plugin was chosen, so none failed


def test_system_exit_in_a_plugin_is_contained(plugins):
    plugins("exitimport_csv", "raise SystemExit(3)\n")
    plugins("exitmatch_csv", _source("Exitmatch", "exitmatch_csv", score="__import__('sys').exit(1)"))
    plugins("exitparse_csv", _source("Exitparse", "exitparse_csv", score="0.99", body="raise SystemExit(2)"))
    ps = read_statement(testkit.csv_bytes())
    assert ps.parser == "generic" and len(ps.rows) == 4 and "Exitparse" in ps.warnings[0]
    assert "exitimport_csv" not in {p["id"] for p in registry.list_parsers()}
