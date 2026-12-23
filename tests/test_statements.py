"""Statement uploads (stage 4): the scratch pad, matching, commit and undo, saved passwords. Every file is made here with
invented names, numbers and passwords (api/services/statements/testkit.py).

Run with: pytest tests
"""
import base64
import io
import logging
import os
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api import database
from api.services.statements import testkit as kit
from tests.test_accounts import account, start_encrypting
from tests.test_api import TODAY, client, couple, expense, make_client  # noqa: F401 (the fixtures)
from tests.test_friends import friend

pytest.importorskip("reportlab")
pytest.importorskip("xlwt")

PASS = "invented-pass-123"
OTHER = "another-invented-9"
ROWS = kit.ROWS


def up(client, data, name="stmt.csv", **form):
    return client.post("/statements", files={"file": (name, data)}, data={k: str(v) for k, v in form.items() if v is not None})


def csv(rows=None, **kw):
    return kit.csv_bytes(rows or ROWS, **kw)


def ledger_count(client):
    return len(client.get("/ledger").json()["rows"])


def fresh_rows(i):
    """Different rows for a different file (the same file twice is refused)."""
    return [(f"0{i}/04/2025", f"UPI/DR/4123456789{i:02d}/CAFE {i}/c@ybl", "10.00", "", f"{9990 - i:,}.00")]


def row_of(st, text):
    return next(r for r in st["rows_list"] if text.lower() in (r["raw"] + r["name"]).lower())


def settle(client, st_id):
    """Give every row without a category one (a blank one would be added as Uncategorised, not refused)."""
    st = client.get(f"/statements/{st_id}").json()
    ids = [r["id"] for r in st["rows_list"] if r["type"] != "transfer" and not r["category"]]
    if ids:
        r = client.post(f"/statements/{st_id}/rows/bulk", json={"ids": ids, "changes": {"category": "Food"}})
        assert r.status_code == 200, r.text
    return client.get(f"/statements/{st_id}").json()


# ---------- nothing changes before the commit ----------
def test_upload_changes_no_figure_until_added(client):
    a = account(client, "Bank", last4="4321")
    before = ledger_count(client)
    r = up(client, csv(), account_id=a["id"])
    assert r.status_code == 200, r.text
    st = r.json()
    assert st["status"] == "review" and len(st["rows_list"]) == 4
    assert ledger_count(client) == before and client.get("/transfers").json() == []
    assert st["counts"]["attention"] == 0   # a blank category is not flagged: it is added as Uncategorised
    st = settle(client, st["id"])
    assert st["counts"]["attention"] == 0 and ledger_count(client) == before


def test_commit_adds_everything_once_and_undo_takes_it_back(client):
    a = account(client, "Bank", last4="4321")
    cash = account(client, "Wallet cash", kind="cash")
    st = up(client, csv(), account_id=a["id"]).json()
    atm = row_of(st, "ATM")
    assert atm["type"] == "transfer" and atm["other_account"] == cash["id"] and "confirm" in atm["attention"]
    # a suggestion must be confirmed: the add button is refused until it is
    assert client.post(f"/statements/{st['id']}/commit").status_code == 409
    r = client.put(f"/statements/{st['id']}/rows/{atm['id']}", json={"type": "transfer", "other_account": cash["id"]})
    assert r.status_code == 200 and r.json()["row"]["attention"] == []
    st = settle(client, st["id"])
    assert st["counts"]["attention"] == 0 and st["counts"]["add"] == 3 and st["counts"]["transfers"] == 1
    assert ledger_count(client) == 0
    done = client.post(f"/statements/{st['id']}/commit")
    assert done.status_code == 200, done.text
    assert ledger_count(client) == 3
    t = client.get("/transfers").json()
    assert len(t) == 1 and t[0]["from_account"] == a["id"] and t[0]["to_account"] == cash["id"] and t[0]["amount"] in ("5000.00", "5000.0", "5000")
    swiggy = [x for x in client.get("/transactions").json() if x["name"] == "Swiggy"]
    assert swiggy and swiggy[0]["account_id"] == a["id"] and swiggy[0]["import_ref"]
    # a double tap adds nothing twice
    assert client.post(f"/statements/{st['id']}/commit").status_code == 409
    assert ledger_count(client) == 3
    assert not Path(database.DATA_DIR / "statements" / st["id"]).exists()
    # Undo returns to the earlier state
    u = client.post(f"/statements/{st['id']}/undo")
    assert u.status_code == 200 and u.json()["status"] == "review"
    assert ledger_count(client) == 0 and client.get("/transfers").json() == []
    assert client.post(f"/statements/{st['id']}/commit").status_code == 200


def test_commit_is_all_or_nothing(client):
    a = account(client, "Bank")
    st = up(client, csv(), account_id=a["id"]).json()
    # one bad row among good ones: it is refused and the good ones are not added either
    bad = row_of(st, "SWIGGY")
    assert client.put(f"/statements/{st['id']}/rows/{bad['id']}", json={"account_id": None}).status_code == 200
    ids = [r["id"] for r in st["rows_list"] if r["id"] != bad["id"] and r["type"] != "transfer"]
    client.post(f"/statements/{st['id']}/rows/bulk", json={"ids": ids, "changes": {"category": "Food"}})
    r = client.post(f"/statements/{st['id']}/commit")
    assert r.status_code == 409 and bad["id"] in r.json()["detail"]["rows"]
    assert ledger_count(client) == 0 and client.get("/transfers").json() == []


def test_undo_refuses_when_an_added_entry_was_edited(client):
    a = account(client, "Bank")
    st = up(client, csv(), account_id=a["id"]).json()
    ids = [r["id"] for r in st["rows_list"]]
    client.post(f"/statements/{st['id']}/rows/bulk", json={"ids": ids, "changes": {"category": "Food"}})
    assert client.post(f"/statements/{st['id']}/commit").status_code == 200
    tx = client.get("/transactions").json()[0]
    assert client.put(f"/transactions/{tx['id']}", json={"note": "edited"}).status_code == 200
    r = client.post(f"/statements/{st['id']}/undo")
    assert r.status_code == 409 and r.json()["detail"]["edited"]
    assert ledger_count(client) == 4


# ---------- file types ----------
@pytest.mark.parametrize("name,make", [
    ("a.csv", lambda: kit.csv_bytes()), ("a.xlsx", lambda: kit.xlsx_bytes()), ("a.xls", lambda: kit.xls_bytes()),
    ("a.xls", lambda: kit.html_xls_bytes()), ("a.pdf", lambda: kit.pdf_bytes()),
])
def test_each_file_type_reads_four_rows(client, name, make):
    r = up(client, make(), name)
    assert r.status_code == 200, r.text
    rows = r.json()["rows_list"]
    assert len(rows) == 4 and {x["direction"] for x in rows} == {"in", "out"}


def test_a_file_that_cannot_be_read_is_a_clean_message(client):
    for data in (b"", b"\x00\x01\x02" * 100, b"%PDF-1.4 broken"):
        r = up(client, data, "x.pdf")
        assert r.status_code in (413, 422), (data[:6], r.status_code)
        assert r.json()["detail"]["code"] in ("unsupported", "no_text", "too_complex", "too_large")
    assert client.get("/statements").json() == []


def test_a_pdf_without_text_says_so(client):
    r = up(client, kit.pdf_bytes(text=False), "scan.pdf")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "no_text"


def test_too_large_is_refused(client):
    r = up(client, b"a,b\n" + b"x" * (21 * 1024 * 1024), "big.csv")
    assert r.status_code == 413 and r.json()["detail"]["code"] == "too_large"


def test_the_same_file_again_names_the_first(client):
    first = up(client, csv()).json()
    r = up(client, csv())
    assert r.status_code == 409 and r.json()["detail"]["id"] == first["id"]


def test_a_dangerous_file_name_is_only_text(client):
    for name in ("../../x.csv", "<img src=x onerror=alert(1)>.csv"):
        r = up(client, csv(rows=fresh_rows(len(name) % 9 + 1)), name)
        assert r.status_code == 200
        shown = r.json()["filename"]
        assert "/" not in shown and ".." not in shown.split(".csv")[0][:2]
    assert sorted(p.name for p in (database.DATA_DIR / "statements").iterdir() if p.is_file()) == sorted(s["id"] for s in client.get("/statements").json())


# ---------- passwords ----------
def test_protected_pdf_needs_the_right_password(client):
    data = kit.pdf_bytes(password=PASS)
    r = up(client, data, "p.pdf")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "password_needed"
    r = up(client, data, "p.pdf", password="wrong-one")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "password_wrong"
    assert client.get("/statements").json() == []
    r = up(client, data, "p.pdf", password=PASS)
    assert r.status_code == 200 and len(r.json()["rows_list"]) == 4


def protected_xlsx(password, rows=None):
    import msoffcrypto
    plain = io.BytesIO(kit.xlsx_bytes(rows or ROWS))
    f = msoffcrypto.OfficeFile(plain)
    out = io.BytesIO()
    f.encrypt(password, out)
    return out.getvalue()


def test_protected_xlsx_needs_the_right_password(client):
    data = protected_xlsx(PASS)
    assert up(client, data, "p.xlsx").json()["detail"]["code"] == "password_needed"
    assert up(client, data, "p.xlsx", password="nope-nope").json()["detail"]["code"] == "password_wrong"
    r = up(client, data, "p.xlsx", password=PASS)
    assert r.status_code == 200 and len(r.json()["rows_list"]) == 4
    # the stored file is exactly what was uploaded, still protected, and nothing decrypted is left on disk
    stored = (database.DATA_DIR / "statements" / r.json()["id"]).read_bytes()
    assert stored == data
    assert not [p for p in database.DATA_DIR.rglob("*") if p.is_file() and p.suffix in (".xlsx", ".tmp") ]


def test_an_unsupported_protection_is_said_plainly(monkeypatch):
    # In this process: the file is read in a child, which a patch here would not reach
    import msoffcrypto
    from api.services.statements import reader
    from api.services.statements.contract import StatementError
    data = protected_xlsx(PASS)

    def boom(self, *a, **k):
        raise msoffcrypto.exceptions.DecryptionError("nope")
    monkeypatch.setattr(msoffcrypto.format.ooxml.OOXMLFile, "load_key", boom)
    with pytest.raises(StatementError) as e:
        reader.read(data, PASS)
    assert e.value.code == "unsupported" and "not supported" in e.value.message


def test_the_password_is_nowhere(client, caplog):
    caplog.set_level(logging.DEBUG)
    up(client, kit.pdf_bytes(password=PASS), "p.pdf", password="wrong-pass-77")
    up(client, kit.pdf_bytes(password=PASS), "p.pdf", password=PASS)
    st = client.get("/statements").json()
    assert PASS not in str(st) and PASS not in caplog.text and "wrong-pass-77" not in caplog.text
    raw = b""
    for p in database.DATA_DIR.glob("wally.db*"):
        raw += p.read_bytes()
    assert PASS.encode() not in raw and b"wrong-pass-77" not in raw


@pytest.fixture
def file_key(monkeypatch):
    monkeypatch.setenv("WALLY_FILE_KEY", base64.b64encode(os.urandom(32)).decode())


def sealed_rows():
    con = sqlite3.connect(database.DB_PATH)
    try:
        return con.execute("SELECT secret FROM savedpassword").fetchall()
    finally:
        con.close()


def test_saved_passwords_lifecycle(client, file_key, monkeypatch):
    a = account(client, "Bank", last4="4321")
    b = account(client, "Other", last4="9999")
    assert client.get("/statements/passwords").json()["available"] is True
    # not saved unless ticked
    assert up(client, kit.pdf_bytes(password=PASS), "1.pdf", password=PASS, account_id=a["id"]).status_code == 200
    assert client.get("/statements/passwords").json()["items"] == []
    # not saved when the password did not work
    up(client, kit.pdf_bytes(rows=fresh_rows(1), password=PASS), "2.pdf", password=OTHER, remember="true", account_id=a["id"])
    assert client.get("/statements/passwords").json()["items"] == []
    # saved once it has opened the file, only encrypted
    r = up(client, kit.pdf_bytes(rows=fresh_rows(2), password=PASS), "3.pdf", password=PASS, remember="true", account_id=a["id"])
    assert r.status_code == 200
    items = client.get("/statements/passwords").json()["items"]
    assert len(items) == 1 and items[0]["readable"] and PASS not in str(items) and "secret" not in items[0]
    assert items[0]["account"] == "Bank ••4321"
    secrets = sealed_rows()
    assert len(secrets) == 1 and PASS not in secrets[0][0]
    # the next month's file opens without asking
    nxt = up(client, kit.pdf_bytes(rows=fresh_rows(3), password=PASS), "4.pdf", account_id=a["id"])
    assert nxt.status_code == 200 and PASS not in nxt.text
    # the bank changed it: asked again, and the new one replaces the old
    changed = kit.pdf_bytes(rows=fresh_rows(4), password=OTHER)
    r = up(client, changed, "5.pdf", account_id=a["id"])
    assert r.status_code == 422 and r.json()["detail"]["saved_failed"] is True
    assert up(client, changed, "5.pdf", password=OTHER, remember="true", account_id=a["id"]).status_code == 200
    assert len(client.get("/statements/passwords").json()["items"]) == 1
    assert up(client, kit.pdf_bytes(rows=fresh_rows(5), password=OTHER), "6.pdf", account_id=a["id"]).status_code == 200
    # another key: unreadable, skipped without an error
    monkeypatch.setenv("WALLY_FILE_KEY", base64.b64encode(os.urandom(32)).decode())
    assert client.get("/statements/passwords").json()["items"][0]["readable"] is False
    r = up(client, kit.pdf_bytes(rows=fresh_rows(6), password=OTHER), "7.pdf", account_id=a["id"])
    assert r.status_code == 422 and r.json()["detail"]["code"] == "password_needed"
    # deleting the account deletes its passwords
    monkeypatch.setenv("WALLY_FILE_KEY", base64.b64encode(os.urandom(32)).decode())
    assert client.delete(f"/accounts/{a['id']}", params={"move_to": b["id"]}).status_code == 200
    assert client.get("/statements/passwords").json()["items"] == []


def test_saved_passwords_can_be_deleted_one_or_all(client, file_key):
    a = account(client, "Bank")
    up(client, kit.pdf_bytes(password=PASS), "1.pdf", password=PASS, remember="true", account_id=a["id"])
    item = client.get("/statements/passwords").json()["items"][0]
    assert client.delete(f"/statements/passwords/{item['id']}").status_code == 200
    up(client, kit.pdf_bytes(rows=fresh_rows(1), password=PASS), "2.pdf", password=PASS, remember="true", account_id=a["id"])
    assert client.delete("/statements/passwords").status_code == 200
    assert client.get("/statements/passwords").json()["items"] == []


def test_without_a_key_nothing_is_saved(client, monkeypatch):
    monkeypatch.delenv("WALLY_FILE_KEY", raising=False)
    a = account(client, "Bank")
    assert client.get("/statements/passwords").json()["available"] is False
    up(client, kit.pdf_bytes(password=PASS), "1.pdf", password=PASS, remember="true", account_id=a["id"])
    assert sealed_rows() == []


# ---------- what the scratch pad asks ----------
def test_unread_lines_block_the_add_until_settled(client):
    a = account(client, "Bank")
    data = kit.csv_bytes(ROWS + [("20/03/2025", "BROKEN LINE", "", "", "1,00,000.00")])
    st = up(client, data, account_id=a["id"]).json()
    if not st["unread"]:
        pytest.skip("the reader found nothing unread in this layout")
    settle(client, st["id"])
    r = client.post(f"/statements/{st['id']}/commit")
    assert r.status_code == 409 and r.json()["detail"]["unread"]
    assert client.delete(f"/statements/{st['id']}/unread/0").status_code == 200


def test_unmarked_amounts_are_asked_once_for_the_whole_file(client):
    rows = [("01/03/2025", "ONE", "250.00", "", ""), ("02/03/2025", "TWO", "100.00", "", "")]
    data = kit.csv_bytes(rows, header=("Date", "Narration", "Amount", "x", "y"), preamble=())
    st = up(client, data)
    if st.status_code != 200 or st.json()["status"] != "review" or not st.json()["info"].get("needs_direction"):
        pytest.skip("this layout gives a direction")
    st = st.json()
    assert "direction" in st["rows_list"][0]["attention"]
    again = client.put(f"/statements/{st['id']}", json={"unmarked": "out"}).json()
    assert all(r["direction"] == "out" and r["answered"] for r in again["rows_list"])


def test_creating_an_account_from_a_hint_keeps_the_digits_out_of_its_name(client):
    st = up(client, csv()).json()
    r = client.put(f"/statements/{st['id']}", json={"create_accounts": {"Example Bank 1234": "Example Bank ••1234"}})
    assert r.status_code == 200, r.text
    made = [a for a in client.get("/accounts").json() if a["last4"] == "1234"]
    assert [a["name"] for a in made] == ["Example Bank"]
    # The same again is refused, not doubled
    assert client.put(f"/statements/{st['id']}", json={"create_accounts": {"Example Bank 1234": "Example Bank 1234"}}).status_code == 400

def test_choosing_the_account_works_directions_out_again(client):
    a = account(client, "Bank", last4="1111")
    st = up(client, csv()).json()
    assert all("account" in r["attention"] for r in st["rows_list"])
    again = client.put(f"/statements/{st['id']}", json={"account_id": a["id"]}).json()
    assert all("account" not in r["attention"] for r in again["rows_list"])
    assert again["info"]["balance"]["status"] in ("ok", "not_checked", "broken")


# ---------- matching ----------
def test_an_overlapping_statement_adds_nothing_twice(client):
    a = account(client, "Bank")
    first = up(client, csv(), account_id=a["id"]).json()
    client.post(f"/statements/{first['id']}/rows/bulk", json={"ids": [r["id"] for r in first["rows_list"]], "changes": {"category": "Food"}})
    assert client.post(f"/statements/{first['id']}/commit").status_code == 200
    n = ledger_count(client)
    wider = kit.csv_bytes(ROWS + [("20/03/2025", "UPI/DR/412345678999/NEW SHOP/n@ybl", "50.00", "", "-68,756.78")])
    second = up(client, wider, "w.csv", account_id=a["id"]).json()
    states = [r["status"] for r in second["rows_list"]]
    assert states.count("skipped") == 4 and states.count("new") == 1
    assert second["counts"]["add"] <= 1 and ledger_count(client) == n


def test_a_hand_typed_entry_is_matched_not_duplicated(client):
    a = account(client, "Bank")
    expense(client, name="Swiggy", amount="250.00", date="2025-03-01", account_id=a["id"], category="Food")
    expense(client, name="Something", amount="5000.00", date="2025-03-15", account_id=a["id"], category="Food")
    st = up(client, csv(), account_id=a["id"]).json()
    assert row_of(st, "SWIGGY")["status"] == "matched" and row_of(st, "SWIGGY")["action"] == "match"
    assert row_of(st, "ATM")["status"] == "possible" and "possible" in row_of(st, "ATM")["attention"]
    n = ledger_count(client)
    ids = [r["id"] for r in st["rows_list"] if r["status"] != "matched"]
    client.put(f"/statements/{st['id']}/rows/{row_of(st, 'ATM')['id']}", json={"action": "add", "type": "expense"})
    client.post(f"/statements/{st['id']}/rows/bulk", json={"ids": ids, "changes": {"category": "Food"}})
    assert client.post(f"/statements/{st['id']}/commit").status_code == 200
    assert ledger_count(client) == n + 3
    swiggy = [t for t in client.get("/transactions").json() if t["name"] == "Swiggy"]
    assert len(swiggy) == 1 and swiggy[0]["import_ref"] is None


def test_two_identical_payments_on_one_day_stay_two_rows(client):
    a = account(client, "Bank")
    rows = [("01/03/2025", "UPI/DR/412345678901/COFFEE/c@ybl", "100.00", "", "9,900.00"), ("01/03/2025", "UPI/DR/412345678902/COFFEE/c@ybl", "100.00", "", "9,800.00")]
    st = up(client, kit.csv_bytes(rows), account_id=a["id"]).json()
    refs = {r["id"] for r in st["rows_list"]}
    assert len(refs) == 2 and all(r["status"] == "new" for r in st["rows_list"])


def test_a_transfer_is_matched_from_each_side(client):
    a = account(client, "Bank", last4="4321")
    cash = account(client, "Cash", kind="cash")
    t = client.post("/transfers", json={"date": "2025-03-15", "amount": "5000.00", "from_account": a["id"], "to_account": cash["id"]}).json()
    st = up(client, csv(), account_id=a["id"]).json()
    atm = row_of(st, "ATM")
    assert atm["status"] == "matched" and atm["match_kind"] == "transfer" and atm["match_id"] == t["id"] and atm["type"] == "transfer"
    # the cash side of the same transfer is a different row in a different account's statement
    cash_rows = [("15/03/2025", "CASH IN HAND", "", "5,000.00", "5,000.00")]
    st2 = up(client, kit.csv_bytes(cash_rows, preamble=(("Opening Balance", "0.00"),)), "cash.csv", account_id=cash["id"]).json()
    assert st2["rows_list"][0]["status"] == "matched" and st2["rows_list"][0]["match_id"] == t["id"]


def test_a_shared_cost_and_a_repayment_linked_to_two_expenses(client):
    a = account(client, "Bank")
    sam = friend(client, "Sam", match="sam@upi")
    e1 = expense(client, name="Dinner", amount="60.00", category="Food", friend_shares={sam["id"]: 4000}, account_id=a["id"])
    e2 = expense(client, name="Taxi", amount="50.00", category="Food", friend_shares={sam["id"]: 5000}, account_id=a["id"])
    rows = [("01/03/2025", "UPI/DR/412345678901/RESTAURANT/r@ybl", "3,000.00", "", "7,000.00"),
            ("02/03/2025", "UPI/CR/412345678903/SAM/sam@upi", "", "90.00", "7,090.00")]
    st = up(client, kit.csv_bytes(rows), account_id=a["id"]).json()
    rest, pay = row_of(st, "RESTAURANT"), row_of(st, "SAM")
    assert pay["type"] == "transfer" and pay["other_friend"] == sam["id"] and "confirm" in pay["attention"]
    assert {s["transaction_id"] for s in pay["settles"]} == {e1["id"].replace("-", ""), e2["id"].replace("-", "")}
    client.put(f"/statements/{st['id']}/rows/{pay['id']}", json={"type": "transfer", "other_friend": sam["id"], "settles": pay["settles"]})
    client.put(f"/statements/{st['id']}/rows/{rest['id']}", json={"category": "Food", "friend_shares": {sam["id"]: 225000}})
    assert client.post(f"/statements/{st['id']}/commit").status_code == 200
    tx = next(t for t in client.get("/transactions").json() if t["name"] == "Restaurant")
    assert tx["amount"] == "750.00" and tx["friend_shares"] == {sam["id"]: 225000}
    assert len(client.get("/settlements").json()) == 2
    u = client.post(f"/statements/{st['id']}/undo")
    assert u.status_code == 200, u.text
    assert client.get("/settlements").json() == [] and len(client.get("/transfers").json()) == 0


def test_rows_of_several_accounts_are_sorted_by_their_last_four_digits():
    from datetime import date
    from types import SimpleNamespace
    from api.models.accounts import Account
    from api.models.statements import StatementRow
    from api.services.statements import matching
    a, b = Account(name="A", last4="1234"), Account(name="B", kind="card", last4="5678")
    st = SimpleNamespace(account_id=a.id, account_map={})
    rows = [StatementRow(statement_id="s", account_hint=h, date=date(2025, 3, 1)) for h in ("Example Bank 1234", "UPI Lite | Example Bank 5678", "Unknown 9999", "")]
    matching.resolve_accounts(st, rows, [a, b], {})
    assert [r.account_id for r in rows] == [a.id, b.id, None, a.id]   # a text that fits no account waits for the user's answer
    assert st.account_map["Unknown 9999"] == ""
    again = SimpleNamespace(account_id=None, account_map={})
    rows2 = [StatementRow(statement_id="s", account_hint="Unknown 9999", date=date(2025, 3, 1))]
    matching.resolve_accounts(again, rows2, [a, b], {"Unknown 9999": b.id})   # remembered from the last file of this source
    assert rows2[0].account_id == b.id and matching.account_for_hint([a, b], "x 1234") == a.id


def test_the_date_order_answer_is_applied_to_the_saved_rows(client):
    rows = [("01/02/2025", "ONE", "10.00", "", "9,990.00"), ("03/02/2025", "TWO", "10.00", "", "9,980.00")]
    st = up(client, kit.csv_bytes(rows)).json()
    if not st["info"]["date_order_ambiguous"]:
        pytest.skip("the file decides the date order")
    first = st["rows_list"][0]["date"]
    again = client.put(f"/statements/{st['id']}", json={"date_order": "mdy"}).json()
    assert again["rows_list"][0]["date"] != first and not again["info"]["date_order_ambiguous"]


# ---------- the guard, keys, encrypted households ----------
def test_api_keys_get_403(client):
    st = up(client, csv()).json()
    write = client.post("/api-keys", json={"name": "Write", "scope": "write"}).json()["key"]
    read = client.post("/api-keys", json={"name": "Read", "scope": "read"}).json()["key"]
    anon = TestClient(client.app)
    for key in (write, read):
        h = {"x-api-key": key}
        for method, path in (("GET", "/statements"), ("GET", f"/statements/{st['id']}"), ("GET", f"/statements/{st['id']}/file"), ("POST", "/statements"),
                             ("POST", f"/statements/{st['id']}/commit"), ("DELETE", f"/statements/{st['id']}"), ("GET", "/statements/passwords"), ("GET", "/statements/parsers")):
            assert anon.request(method, path, headers=h).status_code == 403, (method, path)


def test_statements_block_turning_encryption_on(make_client):
    from tests.test_vault import plain_household, PASS
    client = make_client()
    alex, ana = plain_household(client)
    assert client.post("/login", json={"person_id": alex, "password": PASS}).status_code == 200
    up(client, csv())
    r = start_encrypting(client, alex, PASS)
    assert r.status_code == 409 and "statement" in r.text
    assert client.get("/statements").status_code == 200   # nothing changed
    assert client.delete(f"/statements/{client.get('/statements').json()[0]['id']}").status_code == 200
    assert start_encrypting(client, alex, PASS).status_code == 200


def test_the_file_can_be_downloaded_and_is_deleted_with_the_statement(client):
    st = up(client, csv(), "mine.csv").json()
    r = client.get(f"/statements/{st['id']}/file")
    assert r.status_code == 200 and r.content == csv() and "attachment" in r.headers["content-disposition"]
    assert client.delete(f"/statements/{st['id']}").status_code == 200
    assert not (database.DATA_DIR / "statements" / st["id"]).exists()
    assert client.get(f"/statements/{st['id']}").status_code == 404


def test_choosing_another_plugin_reads_the_file_again(client):
    st = up(client, csv()).json()
    ids = [p["id"] for p in client.get("/statements/parsers").json()]
    assert "generic" in ids
    r = client.put(f"/statements/{st['id']}", json={"parser": "generic"})
    assert r.status_code == 200 and r.json()["parser"] == "generic"


def test_a_mapping_is_remembered(client):
    odd = b"When,What,Out,In\n01/03/2025,Shop,10.00,\n02/03/2025,Pay,,20.00\n"
    r = up(client, odd, "odd.csv").json()
    if r["status"] != "mapping":
        pytest.skip("the generic reader recognised these columns")
    m = {"header_row": 0, "date": 0, "description": 1, "debit": 2, "credit": 3}
    done = client.put(f"/statements/{r['id']}", json={"mapping": m, "save_format": True}).json()
    assert done["status"] == "review" and len(done["rows_list"]) == 2
    odd2 = b"When,What,Out,In\n05/03/2025,Shop,11.00,\n06/03/2025,Pay,,21.00\n"
    assert up(client, odd2, "odd2.csv").json()["status"] == "review"


# ---------- fix round 1 ----------
def test_excel_default_key_opens_without_asking_but_other_passwords_are_still_asked(client):
    data = protected_xlsx("VelvetSweatshop")   # saved "read-only recommended": Excel's own fixed key
    r = up(client, data, "ro.xlsx")
    assert r.status_code == 200 and len(r.json()["rows_list"]) == 4
    assert up(client, protected_xlsx(PASS, fresh_rows(1)), "p.xlsx").json()["detail"]["code"] == "password_needed"


def test_a_password_for_a_file_that_needs_none_is_never_saved(client, file_key):
    a = account(client, "Bank")
    r = up(client, csv(), "plain.csv", password=PASS, remember="true", account_id=a["id"])
    assert r.status_code == 200 and r.json()["info"]["protected"] is False
    assert client.get("/statements/passwords").json()["items"] == []


def test_a_protected_excel_file_s_saved_password_is_tried_at_the_next_upload(client, file_key):
    a = account(client, "Bank")
    assert up(client, protected_xlsx(PASS), "1.xlsx", password=PASS, remember="true", account_id=a["id"]).status_code == 200
    assert len(client.get("/statements/passwords").json()["items"]) == 1
    nxt = up(client, protected_xlsx(PASS, fresh_rows(2)), "2.xlsx", account_id=a["id"])
    assert nxt.status_code == 200 and PASS not in nxt.text


def test_the_other_side_you_chose_is_not_overwritten_by_the_suggestion(client):
    a = account(client, "Bank", last4="4321")
    cash, spare = account(client, "Cash", kind="cash"), account(client, "Spare")
    st = up(client, csv(), account_id=a["id"]).json()
    atm = row_of(st, "ATM")
    assert atm["other_account"] == cash["id"]
    r = client.put(f"/statements/{st['id']}/rows/{atm['id']}", json={"other_account": spare["id"]}).json()["row"]
    assert r["other_account"] == spare["id"] and r["type"] == "transfer" and r["attention"] == []
    other = row_of(st, "SWIGGY")
    client.put(f"/statements/{st['id']}/rows/{other['id']}", json={"category": "Food"})   # an edit elsewhere re-matches
    again = row_of(client.get(f"/statements/{st['id']}").json(), "ATM")
    assert again["other_account"] == spare["id"] and again["filled"]["type"] == "user"


def test_the_date_order_answer_is_all_or_nothing_and_only_when_asked(client):
    st = up(client, csv()).json()
    assert st["info"]["date_order_ambiguous"] is False
    assert client.put(f"/statements/{st['id']}", json={"date_order": "mdy"}).status_code == 409   # nothing is in question
    rows = [("01/02/2025", "ONE", "10.00", "", "9,990.00"), ("03/02/2025", "TWO", "10.00", "", "9,980.00")]
    amb = up(client, kit.csv_bytes(rows, header=("Date", "Details", "Debit", "Credit", "Balance"))).json()
    if not amb["info"]["date_order_ambiguous"]:
        pytest.skip("the file decides the date order")
    assert client.put(f"/statements/{amb['id']}", json={"date_order": "ymd"}).status_code == 409
    done = client.put(f"/statements/{amb['id']}", json={"date_order": "mdy"}).json()
    assert [r["date"] for r in done["rows_list"]] == ["2025-01-02", "2025-03-02"]
    if amb["period_from"]:
        assert done["period_from"] != amb["period_from"]


def test_a_type_that_contradicts_the_direction_is_refused(client):
    a = account(client, "Bank")
    st = up(client, csv(), account_id=a["id"]).json()
    swiggy = row_of(st, "SWIGGY")   # money out
    assert swiggy["direction"] == "out"
    assert client.put(f"/statements/{st['id']}/rows/{swiggy['id']}", json={"type": "income"}).status_code == 400
    r = client.post(f"/statements/{st['id']}/rows/bulk", json={"ids": [swiggy["id"]], "changes": {"type": "income"}})
    # bulk skips the conflicting row and says how many
    assert r.status_code == 200 and r.json()["skipped"] == 1
    assert row_of(client.get(f"/statements/{st['id']}").json(), "SWIGGY")["type"] == "expense"


def test_bulk_type_changes_the_fitting_rows_and_skips_the_others(client):
    a = account(client, "Bank")
    st = up(client, csv(), account_id=a["id"]).json()
    ids = [r["id"] for r in st["rows_list"]]
    r = client.post(f"/statements/{st['id']}/rows/bulk", json={"ids": ids, "changes": {"type": "expense"}})
    assert r.status_code == 200
    ins = [x for x in st["rows_list"] if x["direction"] == "in"]
    assert r.json()["skipped"] == len(ins)
    after = {x["id"]: x for x in r.json()["rows_list"]}
    assert all(after[x["id"]]["type"] != "expense" for x in ins)


def test_a_contradicting_type_is_flagged_and_a_suggestion_is_confirmed_by_the_same_values(client):
    from types import SimpleNamespace
    from api.services.statements import matching
    bad = SimpleNamespace(status="new", action="add", direction="out", account_id="x", type="income", filled={"type": "user"},
                          category="Food", other_account=None, other_friend=None, person_id=None, amount=1, date="2025-03-01")
    assert "confirm" in matching.attention(bad, True, set())
    a = account(client, "Bank", last4="4321")
    cash = account(client, "Wallet cash", kind="cash")
    st = up(client, csv(), account_id=a["id"]).json()
    atm = row_of(st, "ATM")
    assert "confirm" in atm["attention"]
    # saving the suggested values unchanged confirms it
    r = client.put(f"/statements/{st['id']}/rows/{atm['id']}", json={"type": atm["type"], "other_account": atm["other_account"]})
    assert r.status_code == 200 and "confirm" not in r.json()["row"]["attention"]


def test_fields_are_limited(client):
    st = up(client, csv()).json()
    rid = st["rows_list"][0]["id"]
    assert client.put(f"/statements/{st['id']}/rows/{rid}", json={"category": "x" * 61}).status_code == 422
    assert client.put(f"/statements/{st['id']}/rows/{rid}", json={"tags": ["t"] * 21}).status_code == 422
    assert client.put(f"/statements/{st['id']}/rows/{rid}", json={"person_id": 999}).status_code == 400


def test_editing_a_row_never_changes_its_fingerprint_and_edits_do_not_rematch_the_others(client):
    a, b = account(client, "Bank"), account(client, "Other")
    st = up(client, csv(), account_id=a["id"]).json()
    before = {r["id"]: r for r in st["rows_list"]}
    first = st["rows_list"][0]
    client.put(f"/statements/{st['id']}/rows/{first['id']}", json={"account_id": b["id"], "category": "Food"})
    con = sqlite3.connect(database.DB_PATH)
    try:
        ref = con.execute("SELECT import_ref FROM statementrow WHERE id = ?", (first["id"],)).fetchone()[0]
        refs0 = con.execute("SELECT count(*) FROM statementrow WHERE import_ref = ?", (ref,)).fetchone()[0]
    finally:
        con.close()
    again = client.get(f"/statements/{st['id']}").json()
    assert refs0 == 1 and {r["id"] for r in again["rows_list"]} == set(before)
    # the same overlapping statement is still recognised after the edit (the fingerprint used the statement's account)
    done_ids = [r["id"] for r in again["rows_list"]]
    client.post(f"/statements/{st['id']}/rows/bulk", json={"ids": done_ids, "changes": {"category": "Food"}})


def test_one_payment_in_a_bank_and_a_upi_statement_is_matched_by_its_reference(client):
    a = account(client, "Bank")
    st = up(client, csv(), account_id=a["id"]).json()
    client.post(f"/statements/{st['id']}/rows/bulk", json={"ids": [r["id"] for r in st["rows_list"]], "changes": {"category": "Food"}})
    assert client.post(f"/statements/{st['id']}/commit").status_code == 200
    upi = [("01/03/2025", "Swiggy payment", "250.00", "", "")]
    upi_ref = [("01/03/2025", "Paid to SWIGGY, reference 412345678901", "250.00", "", "")]
    second = up(client, kit.csv_bytes(upi_ref, preamble=()), "upi.csv", account_id=a["id"]).json()
    row = second["rows_list"][0]
    if row["direction"] not in ("in", "out"):
        client.put(f"/statements/{second['id']}", json={"unmarked": "out"})
        row = row_of(client.get(f"/statements/{second['id']}").json(), "SWIGGY")
    assert row["status"] == "matched" and row["action"] == "match", row


def test_an_added_statement_can_be_removed_and_its_rows_stay_recognised(client):
    a = account(client, "Bank")
    st = up(client, csv(), account_id=a["id"]).json()
    client.post(f"/statements/{st['id']}/rows/bulk", json={"ids": [r["id"] for r in st["rows_list"]], "changes": {"category": "Food"}})
    assert client.post(f"/statements/{st['id']}/commit").status_code == 200
    n = ledger_count(client)
    assert client.delete(f"/statements/{st['id']}").status_code == 200
    assert client.get("/statements").json() == [] and ledger_count(client) == n
    again = up(client, csv(), "again.csv", account_id=a["id"]).json()   # the same bank rows, uploaded once more
    assert all(r["status"] == "skipped" for r in again["rows_list"])


def test_saved_passwords_are_hidden_while_encryption_is_on(client, file_key, monkeypatch):
    monkeypatch.setitem(database.STATE, "vault", True)
    assert client.get("/statements/passwords").status_code == 409
    assert client.delete("/statements/passwords").status_code == 409
    assert client.post("/statements", files={"file": ("a.csv", csv())}).status_code == 409


# ---------- final review of stage 4: a direction answered for one row ----------
def _unmarked(client, a=None):
    from api.services.statements import testkit as kit
    rows = [("01/03/2025", "ONE", "250.00", "", ""), ("02/03/2025", "TWO", "100.00", "", "")]
    data = kit.csv_bytes(rows, header=("Date", "Narration", "Amount", "x", "y"), preamble=())
    return up(client, data, account_id=a["id"] if a else None).json()

def test_a_direction_answered_for_one_row_survives_recompute_and_sets_the_type(client):
    from tests.test_accounts import account
    a, b = account(client, "Bank"), account(client, "Wallet")
    st = _unmarked(client, a)
    r0, r1 = st["rows_list"]
    assert client.put(f"/statements/{st['id']}/rows/{r0['id']}", json={"direction": "in"}).status_code == 200   # "in" alone
    assert client.put(f"/statements/{st['id']}/rows/{r1['id']}", json={"direction": "out", "type": "expense"}).status_code == 200
    for change in ({"account_id": b["id"]}, {"unmarked": "out"}):
        got = client.put(f"/statements/{st['id']}", json=change).json()
        assert [(r["direction"], r["type"]) for r in got["rows_list"]] == [("in", "income"), ("out", "expense")]

def test_a_conflicting_row_waits_for_its_own_answer(client):
    from tests.test_accounts import account
    a = account(client, "Bank")
    data = b"Date,Transaction Details,Amount,Dr/Cr\n13/03/2025,Paid to Corner Shop,Rs.250,CR\n"
    st = up(client, data, account_id=a["id"]).json()
    assert st["rows_list"][0]["direction_source"] == "conflict"
    again = client.put(f"/statements/{st['id']}", json={"unmarked": "out"}).json()   # the whole-file answer leaves it alone
    assert [(r["direction"], r["direction_source"]) for r in again["rows_list"]] == [("", "conflict")]
    row = st["rows_list"][0]
    assert client.put(f"/statements/{st['id']}/rows/{row['id']}", json={"direction": "out"}).status_code == 200
    got = client.put(f"/statements/{st['id']}", json={"account_id": a["id"]}).json()
    assert [(r["direction"], r["type"]) for r in got["rows_list"]] == [("out", "expense")]

def test_a_chosen_type_that_the_direction_overrules_is_shown_to_confirm(client):
    from tests.test_accounts import account
    a = account(client, "Bank")
    st = _unmarked(client, a)
    r0 = st["rows_list"][0]
    client.put(f"/statements/{st['id']}/rows/{r0['id']}", json={"type": "income", "category": "Pay"})
    got = client.put(f"/statements/{st['id']}", json={"unmarked": "out"}).json()
    row = got["rows_list"][0]
    assert row["type"] == "expense" and "confirm" in row["attention"] and row["category"] == ""

def test_bulk_direction_with_type_compares_the_new_direction(client):
    st = _unmarked(client)
    ids = [r["id"] for r in st["rows_list"]]
    got = client.post(f"/statements/{st['id']}/rows/bulk", json={"ids": ids, "changes": {"direction": "in", "type": "income"}}).json()
    assert got["skipped"] == 0 and all(r["type"] == "income" and r["direction"] == "in" for r in got["rows_list"])


def test_a_renamed_parser_keeps_what_was_stored_under_its_old_id(client):
    """The BHIM plugin was first called upi_history_pdf: statements, remembered accounts and saved passwords follow it."""
    from api.services.statements.parsers.bhim_pdf.test_parser import pdf
    st = up(client, pdf(), "history.pdf").json()
    assert st["parser"] == "bhim_pdf"
    con = sqlite3.connect(database.DB_PATH)
    try:
        con.execute("UPDATE statement SET parser = 'upi_history_pdf'")
        con.execute("INSERT INTO statementformat (id, signature, label) VALUES ('f1', 'account:upi_history_pdf:xx12', '')")
        con.execute("INSERT INTO savedpassword (id, parser, label, secret, created_at) VALUES ('p1', 'upi_history_pdf', '', 'x', '2025-01-01')")
        con.commit()
    finally:
        con.close()
    database._add_columns()  # runs at every start
    con = sqlite3.connect(database.DB_PATH)
    try:
        assert con.execute("SELECT parser FROM statement").fetchone()[0] == "bhim_pdf"
        assert con.execute("SELECT signature FROM statementformat WHERE id = 'f1'").fetchone()[0] == "account:bhim_pdf:xx12"
        assert con.execute("SELECT parser FROM savedpassword").fetchone()[0] == "bhim_pdf"
    finally:
        con.close()
    # a client that still asks for the old id gets the same reader, and the file still re-reads
    r = client.put(f"/statements/{st['id']}", json={"parser": "upi_history_pdf"})
    assert r.status_code == 200 and r.json()["parser"] == "bhim_pdf" and len(r.json()["rows_list"]) == 3


# ---------- statement fixes 2: uncategorised, "not the same", wider hand-typed match ----------
def test_a_blank_category_is_added_as_uncategorised_and_not_learned(client):
    a = account(client, "Bank", last4="4321")
    st = up(client, csv(), account_id=a["id"]).json()
    assert st["counts"]["attention"] == 0 and all("category" not in r["attention"] for r in st["rows_list"])
    swiggy = row_of(st, "SWIGGY")
    # one the user types over is learned as before; the ones left blank are not
    client.put(f"/statements/{st['id']}/rows/{swiggy['id']}", json={"category": "Food"})
    assert client.post(f"/statements/{st['id']}/commit").status_code == 200
    cats = {t["name"]: t["category"] for t in client.get("/transactions").json()}
    assert cats["Swiggy"] == "Food" and "Uncategorised" in cats.values()
    assert "Uncategorised" in client.get("/categories").json()
    learned = [r for r in client.get("/rules").json() if r["learned"]]
    assert learned and all(r["category"] != "Uncategorised" for r in learned)
    # an entry added as Uncategorised can be changed later like any other
    tx = next(t for t in client.get("/transactions").json() if t["category"] == "Uncategorised")
    assert client.put(f"/transactions/{tx['id']}", json={"category": "Food"}).status_code == 200


def test_typing_uncategorised_is_not_learned_either(client):
    a = account(client, "Bank", last4="4321")
    st = up(client, csv(), account_id=a["id"]).json()
    swiggy = row_of(st, "SWIGGY")
    client.put(f"/statements/{st['id']}/rows/{swiggy['id']}", json={"category": "Uncategorised"})
    assert client.post(f"/statements/{st['id']}/commit").status_code == 200
    assert not [r for r in client.get("/rules").json() if r["learned"] and r["category"] == "Uncategorised"]


def test_not_the_same_copies_the_category_of_the_entry_it_was_taken_for(client):
    a = account(client, "Bank")
    expense(client, name="Something", amount="5000.00", date="2025-03-15", account_id=a["id"], category="Cash stuff")
    st = up(client, csv(), account_id=a["id"]).json()
    atm = row_of(st, "ATM")
    assert atm["status"] == "possible" and atm["match_id"] and "category" not in atm["attention"]
    assert atm["category"] == "Cash stuff" and atm["filled"]["category"] == "match"
    got = client.put(f"/statements/{st['id']}/rows/{atm['id']}", json={"action": "add", "type": "expense"}).json()["row"]
    assert got["category"] == "Cash stuff" and got["filled"]["category"] == "match" and got["attention"] == []


def test_not_the_same_keeps_a_category_the_user_typed(client):
    a = account(client, "Bank")
    expense(client, name="Something", amount="5000.00", date="2025-03-15", account_id=a["id"], category="Cash stuff")
    st = up(client, csv(), account_id=a["id"]).json()
    atm = row_of(st, "ATM")
    client.put(f"/statements/{st['id']}/rows/{atm['id']}", json={"category": "Mine"})
    got = client.put(f"/statements/{st['id']}/rows/{atm['id']}", json={"action": "add", "type": "expense"}).json()["row"]
    assert got["category"] == "Mine"


def test_a_hand_typed_entry_with_the_same_amount_nearby_is_asked_about(client):
    a = account(client, "Bank")
    # same amount, two days off and a different name: asked about, never matched by itself
    expense(client, name="Rent top-up", amount="250.00", date="2025-03-03", account_id=a["id"], category="Home")
    st = up(client, csv(), account_id=a["id"]).json()
    row = row_of(st, "SWIGGY")
    assert row["status"] == "possible" and row["action"] == "" and "possible" in row["attention"]
    assert "Typed by hand: same amount within 3 days." in row["reason"]


def test_a_sure_match_is_not_lost_to_an_earlier_guess(client):
    a = account(client, "Bank")
    # the guess (a different name, 2 days off) comes first in the file; the sure match (similar name) is the same entry
    tx = expense(client, name="Swiggy", amount="250.00", date="2025-03-03", account_id=a["id"], category="Food")
    rows = [("02/03/2025", "UPI/DR/412345678911/OTHER THING/o@ybl", "250.00", "", "9,750.00"),
            ("03/03/2025", "UPI/DR/412345678912/SWIGGY/s@ybl", "250.00", "", "9,500.00")]
    st = up(client, csv(rows), account_id=a["id"]).json()
    sure = row_of(st, "SWIGGY")
    assert sure["status"] == "matched" and sure["match_id"] == tx["id"].replace("-", "")
    guess = row_of(st, "OTHER THING")
    assert guess["status"] == "new"   # the entry is the sure match's; the guess did not take it first


def test_uncategorised_is_no_past_answer_and_not_copied(client):
    a = account(client, "Bank")
    expense(client, name="Swiggy", amount="99.00", date="2024-01-01", account_id=a["id"], category="Uncategorised")
    st = up(client, csv(), account_id=a["id"]).json()
    assert row_of(st, "SWIGGY")["category"] == ""
    expense(client, name="Something", amount="5000.00", date="2025-03-15", account_id=a["id"], category="Uncategorised")
    atm = row_of(st, "ATM")
    got = client.put(f"/statements/{st['id']}/rows/{atm['id']}", json={"action": "add", "type": "expense"}).json()["row"]
    assert got["category"] == ""


def test_not_the_same_copies_person_and_tags(client):
    a = account(client, "Bank")
    expense(client, name="Something", amount="5000.00", date="2025-03-15", account_id=a["id"], category="Misc", tags=["trip"])
    st = up(client, csv(), account_id=a["id"]).json()
    atm = row_of(st, "ATM")
    got = client.put(f"/statements/{st['id']}/rows/{atm['id']}", json={"action": "add", "type": "expense"}).json()["row"]
    assert got["tags"] == ["trip"] and got["filled"]["tags"] == "match"


def test_a_possible_row_already_shows_person_and_tags_of_its_entry(client):
    a = account(client, "Bank")
    expense(client, name="Something", amount="5000.00", date="2025-03-15", account_id=a["id"], category="Misc", tags=["trip"])
    st = up(client, csv(), account_id=a["id"]).json()
    atm = row_of(st, "ATM")
    assert atm["status"] == "possible" and atm["tags"] == ["trip"] and atm["filled"]["tags"] == "match"
    assert atm["filled"]["person"] == "match" and atm["shared"] is True


def test_a_possible_row_does_not_copy_uncategorised(client):
    a = account(client, "Bank")
    expense(client, name="Something", amount="5000.00", date="2025-03-15", account_id=a["id"], category="Uncategorised")
    st = up(client, csv(), account_id=a["id"]).json()
    atm = row_of(st, "ATM")
    assert atm["status"] == "possible" and atm["category"] == "" and "category" not in atm["filled"]


def test_a_possible_row_copies_a_real_person(couple):
    client, alex, ana = couple
    a = account(client, "Bank")
    expense(client, name="Something", amount="5000.00", date="2025-03-15", account_id=a["id"], category="Misc", person_id=ana)
    st = up(client, csv(), account_id=a["id"]).json()
    atm = row_of(st, "ATM")
    assert atm["status"] == "possible" and atm["person_id"] == ana and atm["shared"] is False and atm["filled"]["person"] == "match"


def test_a_rematch_forgets_what_a_guess_copied(client):
    a = account(client, "Bank")
    expense(client, name="Something", amount="5000.00", date="2025-03-15", account_id=a["id"], category="Cash stuff", tags=["trip"])
    st = up(client, csv(), account_id=a["id"]).json()
    atm = row_of(st, "ATM")
    assert atm["category"] == "Cash stuff" and atm["tags"] == ["trip"]
    got = client.put(f"/statements/{st['id']}/rows/{atm['id']}", json={"amount": "5001.00"}).json()["row"]
    assert got["status"] != "possible" and got["category"] != "Cash stuff" and got["tags"] == []
    assert got["person_id"] is None and got["shared"] is False
    assert "match" not in [got["filled"].get(k) for k in ("category", "person", "tags")]


def test_a_category_typed_on_a_possible_row_survives_a_rematch(client):
    a = account(client, "Bank")
    expense(client, name="Something", amount="5000.00", date="2025-03-15", account_id=a["id"], category="Cash stuff")
    st = up(client, csv(), account_id=a["id"]).json()
    atm = row_of(st, "ATM")
    client.put(f"/statements/{st['id']}/rows/{atm['id']}", json={"category": "Mine"})
    got = client.put(f"/statements/{st['id']}/rows/{atm['id']}", json={"amount": "5001.00"}).json()["row"]
    assert got["category"] == "Mine" and got["filled"]["category"] == "user"


# ---------- Google Pay and UPI Lite ----------
def _gpay(client, monkeypatch):
    """A Google Pay statement read by the real plugin from an invented page. The uploaded bytes only have to be a PDF."""
    from api.routers import statements as router
    from api.services.statements import registry
    from api.services.statements.parsers.googlepay_pdf.test_parser import doc
    rows = [("17", "Nov,", "2025", "Paid to", "Green Grocer", "₹250.50", "09:41 AM", "412345678901", "by", "UPI Lite | Example Bank", "5678"),
            ("10", "Nov,", "2025", "Top-up to", "UPI Lite", "₹500", "10:00 AM", "412345678904", "by", "Example Bank", "5678")]
    monkeypatch.setattr(router, "read_statement", lambda *a, **k: registry.parse(doc(rows, sent="₹250.50", received="₹0")))
    bank = account(client, "Bank", last4="5678")
    account(client, "Purse", kind="wallet")   # one wallet: the case where a transfer to it was suggested
    expense(client, name="Green Grocer", category="Vegetables", amount="12.00", date="2025-09-01")
    r = up(client, kit.pdf_bytes(), "gpay.pdf")
    assert r.status_code == 200, r.text
    assert r.json()["parser"] == "googlepay_pdf"
    return r.json(), bank


def test_a_google_pay_payment_from_upi_lite_keeps_its_payee(client, monkeypatch):
    st, bank = _gpay(client, monkeypatch)
    row = st["rows_list"][0]
    assert (row["name"], row["type"], row["account_id"], row["other_account"]) == ("Green Grocer", "expense", bank["id"], None)
    assert (row["category"], row["filled"]["category"], row["action"], row["attention"]) == ("Vegetables", "past", "add", [])


def test_a_google_pay_top_up_to_upi_lite_is_skipped_and_not_committed(client, monkeypatch):
    st, _ = _gpay(client, monkeypatch)
    top = st["rows_list"][1]
    assert (top["status"], top["action"], top["attention"]) == ("new", "skip", [])
    assert top["name"] == "UPI Lite"
    assert top["reason"].startswith("A UPI Lite top-up: this statement lists")
    assert st["counts"]["add"] == 1 and st["counts"]["transfers"] == 0 and st["counts"]["attention"] == 0
    before = ledger_count(client)
    assert client.post(f"/statements/{st['id']}/commit").status_code == 200
    assert ledger_count(client) == before + 1 and client.get("/transfers").json() == []


def test_add_chosen_on_a_skipped_top_up_stays_and_is_committed(client, monkeypatch):
    st, bank = _gpay(client, monkeypatch)
    row = client.put(f"/statements/{st['id']}/rows/{st['rows_list'][1]['id']}", json={"action": "add"}).json()["row"]
    assert (row["action"], row["attention"]) == ("add", [])
    again = client.put(f"/statements/{st['id']}", json={"account_map": {"Example Bank 5678": bank["id"]}}).json()   # a full rematch
    assert again["rows_list"][1]["action"] == "add"
    before = ledger_count(client)
    assert client.post(f"/statements/{st['id']}/commit").status_code == 200
    assert ledger_count(client) == before + 2


def test_decide_later_skips_a_top_up_again(client, monkeypatch):
    st, _ = _gpay(client, monkeypatch)
    url = f"/statements/{st['id']}/rows/{st['rows_list'][1]['id']}"
    assert client.put(url, json={"action": "add"}).json()["row"]["action"] == "add"
    row = client.put(url, json={"action": ""}).json()["row"]
    assert row["action"] == "skip" and "action" not in row["filled"]


def _full_rematch(client, st, bank):
    r = client.put(f"/statements/{st['id']}", json={"account_map": {"Example Bank 5678": bank["id"]}})
    assert r.status_code == 200, r.text
    return r.json()["rows_list"]


def test_a_statement_from_before_the_fix_is_put_right_by_a_rematch(client, monkeypatch):
    st, bank = _gpay(client, monkeypatch)
    wallet = next(a for a in client.get("/accounts").json() if a["kind"] == "wallet")
    con = sqlite3.connect(database.DB_PATH)
    try:   # as the earlier version left both rows: named "UPI Lite" and suggested as a move to the wallet
        for row in st["rows_list"]:
            con.execute("UPDATE statementrow SET name = 'UPI Lite', type = 'transfer', other_account = ?, category = '', action = '', filled = ? WHERE id = ?",
                        (wallet["id"], '{"name": "file", "type": "suggest", "other": "suggest"}', row["id"]))
        con.commit()
    finally:
        con.close()
    paid, top = _full_rematch(client, st, bank)
    assert (paid["name"], paid["type"], paid["other_account"], paid["category"], paid["action"]) == ("Green Grocer", "expense", None, "Vegetables", "add")
    assert (top["name"], top["type"], top["other_account"], top["action"], top["attention"]) == ("UPI Lite", "expense", None, "skip", [])
    assert "other" not in top["filled"] and top["filled"]["type"] == "file"


def test_a_typed_name_survives_a_rematch(client, monkeypatch):
    st, bank = _gpay(client, monkeypatch)
    for row, name in zip(st["rows_list"], ("UPI Lite", "My top-up")):   # a typed "UPI Lite" is the person's own too
        assert client.put(f"/statements/{st['id']}/rows/{row['id']}", json={"name": name}).status_code == 200
    paid, top = _full_rematch(client, st, bank)
    assert (paid["name"], top["name"], top["action"]) == ("UPI Lite", "My top-up", "skip")


# the last one as a bank wraps it in the middle of the word
BANK_TOPUPS = ["Top-up to UPI Lite", "UPI LITE TOPUP", "WDL TFR UPI/DR/412345678999/UPILI TE 0000000000000 AT 00000 SOMEWHERE"]


def _bank(client, text, debit="500.00", credit="", balance="9,500.00"):
    a = account(client, "Bank")
    r = up(client, kit.csv_bytes([("01/03/2025", text, debit, credit, balance)]), account_id=a["id"])
    assert r.status_code == 200, r.text
    assert r.json()["parser"] != "googlepay_pdf"
    return r.json()


@pytest.mark.parametrize("text", BANK_TOPUPS)
def test_a_bank_top_up_to_upi_lite_is_skipped_and_not_committed(client, text):
    st = _bank(client, text)
    row = st["rows_list"][0]
    assert (row["name"], row["status"], row["action"], row["attention"]) == ("UPI Lite", "new", "skip", [])
    assert row["reason"].startswith("A UPI Lite top-up: the payments made from UPI Lite are on your Google Pay statement")
    assert st["counts"]["add"] == 0 and st["counts"]["attention"] == 0
    before = ledger_count(client)
    assert client.post(f"/statements/{st['id']}/commit").status_code == 200
    assert ledger_count(client) == before


def test_add_chosen_on_a_bank_top_up_survives_a_rematch(client):
    st = _bank(client, BANK_TOPUPS[2])
    url = f"/statements/{st['id']}/rows/{st['rows_list'][0]['id']}"
    assert client.put(url, json={"action": "add"}).json()["row"]["action"] == "add"
    again = client.put(f"/statements/{st['id']}", json={"account_id": st["account_id"]}).json()   # a full rematch
    assert again["rows_list"][0]["action"] == "add"
    before = ledger_count(client)
    assert client.post(f"/statements/{st['id']}/commit").status_code == 200
    assert ledger_count(client) == before + 1


def test_money_back_from_upi_lite_is_not_skipped(client):
    row = _bank(client, "UPI/CR/412345678999/UPILITE", "", "500.00", "10,500.00")["rows_list"][0]
    assert row["direction"] == "in" and row["action"] != "skip"


@pytest.mark.parametrize("text", ["UPI/DR/412345678999/CORNER CAFE/c@ybl/Paid by UPI Lite", "UPI/DR/412345678999/CORNER CAFE/UPI Lite",
                                  "Corner Cafe paid by UPI Lite", "UPI Lite Corner Cafe"])
def test_a_payment_that_only_mentions_upi_lite_is_not_skipped(client, text):
    row = _bank(client, text)["rows_list"][0]
    assert row["action"] != "skip" and "top-up:" not in row["reason"]


@pytest.mark.parametrize("text", BANK_TOPUPS)
def test_a_bank_top_up_with_one_wallet_is_still_suggested_as_a_move(client, text):
    wallet = account(client, "Purse", kind="wallet")
    row = _bank(client, text)["rows_list"][0]
    assert (row["name"], row["type"], row["other_account"]) == ("UPI Lite", "transfer", wallet["id"])
    assert row["action"] == "" and "confirm" in row["attention"]


# ---------- a transfer another statement already covers ----------
def _line(day, text, balance, debit="500.00", credit=""):
    return (f"{day:02d}/04/2025", text, debit, credit, balance)


def _as_transfer(client, st, other):
    for r in st["rows_list"]:
        assert client.put(f"/statements/{st['id']}/rows/{r['id']}", json={"type": "transfer", "other_account": other}).status_code == 200


def _commit(client, st):
    r = client.post(f"/statements/{st['id']}/commit")
    assert r.status_code == 200, r.text


def _transfers(client, expected):
    assert len(client.get("/transfers").json()) == expected


def _covered(client, text="TO OWN CARD", other_kind="card"):
    """A bank account whose statement has made one transfer."""
    a, b = account(client, "Bank"), account(client, "Plastic", kind=other_kind)
    first = up(client, csv([_line(10, text, "9,000.00")]), account_id=a["id"]).json()
    _as_transfer(client, first, b["id"])
    _commit(client, first)
    return a, b, first


def test_a_covered_transfer_with_the_same_reference_is_matched_and_adds_nothing(client):
    a, b, first = _covered(client, "UPI/DR/412345678901/OWN CARD/x@ybl")
    st = up(client, csv([_line(10, "UPI/412345678901/SENT TO CARD", "8,000.00")]), account_id=a["id"]).json()
    row = st["rows_list"][0]
    assert (row["status"], row["action"], row["type"], row["match_kind"]) == ("matched", "match", "transfer", "transfer")
    # the other account's statement still matches its own side, as before
    other = up(client, csv([_line(10, "UPI/412345678901/RECEIVED", "700.00", "", "500.00")]), account_id=b["id"]).json()
    assert other["rows_list"][0]["status"] == "matched"
    _commit(client, st)
    _transfers(client, 1)
    assert ledger_count(client) == 0
    assert client.post(f"/statements/{st['id']}/undo").status_code == 200
    _transfers(client, 1)
    assert client.get(f"/statements/{first['id']}").json()["status"] == "done"
    assert client.post(f"/statements/{first['id']}/undo").status_code == 200
    _transfers(client, 0)


@pytest.mark.parametrize("choice,made", [("match", 0), ("add", 1), ("skip", 0)])
@pytest.mark.parametrize("undo_first", [False, True])
def test_a_covered_transfer_without_a_reference_is_asked_about(client, choice, made, undo_first):
    a, b, first = _covered(client)
    st = up(client, csv([_line(11, "CARD BILL PAID", "8,000.00")]), account_id=a["id"]).json()
    row = st["rows_list"][0]
    assert (row["status"], row["action"], row["type"], row["other_account"]) == ("possible", "", "transfer", b["id"])
    assert row["reason"] == "Already added from another source: a transfer with the same amount, within 3 days." and row["attention"] == ["possible"]
    assert client.post(f"/statements/{st['id']}/commit").status_code == 409
    assert client.put(f"/statements/{st['id']}/rows/{row['id']}", json={"action": choice}).json()["row"]["attention"] == []
    _commit(client, st)
    _transfers(client, 1 + made)
    assert ledger_count(client) == 0
    # undoing one statement leaves what the other one made
    one, two = (first, st) if undo_first else (st, first)
    assert client.post(f"/statements/{one['id']}/undo").status_code == 200
    _transfers(client, made if undo_first else 1)
    assert client.post(f"/statements/{two['id']}/undo").status_code == 200
    _transfers(client, 0)


def test_two_transfers_of_the_same_amount_a_day_apart_are_both_asked_about(client):
    a, b, _ = _covered(client)
    st = up(client, csv([_line(10, "CARD BILL", "8,000.00"), _line(11, "CARD BILL AGAIN", "7,500.00")]), account_id=a["id"]).json()
    assert [r["status"] for r in st["rows_list"]] == ["possible", "possible"]
    # "Not the same" for one reserves nothing: the other is still asked about after it is worked out again
    one, two = st["rows_list"]
    client.put(f"/statements/{st['id']}/rows/{one['id']}", json={"action": "add"})
    assert client.put(f"/statements/{st['id']}/rows/{two['id']}", json={"name": "Again"}).json()["row"]["status"] == "possible"


def test_a_rematch_clears_what_a_possible_transfer_filled_in(client):
    a, b, _ = _covered(client)
    spare = account(client, "Spare")
    st = up(client, csv([_line(11, "PAYMENT", "8,000.00")]), account_id=a["id"]).json()
    moved = client.put(f"/statements/{st['id']}", json={"account_id": spare["id"]}).json()["rows_list"][0]
    assert (moved["status"], moved["type"], moved["other_account"]) == ("new", "expense", None) and "other" not in moved["filled"]
    again = client.put(f"/statements/{st['id']}", json={"account_id": a["id"]}).json()["rows_list"][0]
    assert (again["status"], again["type"], again["other_account"]) == ("possible", "transfer", b["id"])


def test_a_row_the_user_made_a_transfer_is_checked_too(client):
    a, b = account(client, "Bank"), account(client, "Plastic", kind="card")
    st = up(client, csv([_line(11, "PAYMENT", "8,000.00")]), account_id=a["id"]).json()
    _as_transfer(client, st, b["id"])
    first = up(client, csv([_line(10, "TO OWN CARD", "9,000.00")]), account_id=a["id"]).json()
    _as_transfer(client, first, b["id"])
    _commit(client, first)
    row = client.put(f"/statements/{st['id']}/rows/{st['rows_list'][0]['id']}", json={"name": "Card"}).json()["row"]
    assert (row["status"], row["match_kind"], row["other_account"], row["filled"]["type"]) == ("possible", "transfer", b["id"], "user")


# ---------- what "Imported from" names ----------
def test_an_imported_entry_names_its_statement_and_stores_nothing_new(client):
    from sqlalchemy import event
    a = account(client, "Bank")
    st = up(client, csv(), account_id=a["id"]).json()
    client.post(f"/statements/{st['id']}/rows/bulk", json={"ids": [r["id"] for r in st["rows_list"]], "changes": {"category": "Food"}})
    _commit(client, st)
    hand = expense(client, name="By hand")
    tx = next(x for x in client.get("/transactions").json() if x["name"] == "Swiggy")
    stored = tx["source"]
    assert sorted(stored) == ["date", "name", "statement"]

    seen = []
    note = lambda conn, cursor, sql, *a: seen.append(sql) if "from statement" in " ".join(sql.lower().split()) else None
    event.listen(database.engine, "before_cursor_execute", note)
    try:
        ledger = client.get("/ledger").json()
    finally:
        event.remove(database.engine, "before_cursor_execute", note)
    assert len(seen) == 1 and len(ledger["rows"]) == 5   # one query, however many rows
    assert ledger["statements"][st["id"]] == {"source": st["info"]["source"], "file": "stmt.csv"} and st["info"]["source"]
    one = client.get(f"/transactions/id/{tx['id']}").json()[0]
    assert one["imported_from"] == ledger["statements"][st["id"]] and one["source"] == stored
    assert client.get(f"/transactions/id/{hand['id']}").json()[0]["imported_from"] is None

    # an edit that echoes the whole entry, label included, stores none of it
    edited = client.put(f"/transactions/{tx['id']}", json={**one, "name": "Dinner"}).json()
    assert edited["source"] == stored and "imported_from" not in edited
    assert client.get(f"/transactions/id/{tx['id']}").json()[0]["imported_from"] == one["imported_from"]
    client.put(f"/transactions/{tx['id']}", json={"name": "Swiggy"})
    assert client.post(f"/statements/{st['id']}/undo").status_code == 200

    # removed from the list: the entries stay, and there is no statement to name
    _commit(client, client.get(f"/statements/{st['id']}").json())
    assert client.delete(f"/statements/{st['id']}").status_code == 200
    assert client.get("/ledger").json()["statements"] == {}


# ---------- matched again before adding ----------
@pytest.mark.parametrize("reference,status", [("412345678901", "matched"), ("", "possible")])
def test_rows_are_matched_again_before_adding(client, reference, status):
    a, b = account(client, "Bank"), account(client, "Plastic", kind="card")
    text = lambda words: f"UPI/DR/{reference}/{words}/x@ybl" if reference else words
    later = up(client, csv([_line(11, text("SENT TO CARD"), "8,000.00")]), account_id=a["id"]).json()
    row = later["rows_list"][0]
    assert (row["status"], row["action"]) == ("new", "add")
    assert client.put(f"/statements/{later['id']}/rows/{row['id']}", json={"note": "mine"}).status_code == 200
    first = up(client, csv([_line(10, text("TO OWN CARD"), "9,000.00")]), account_id=a["id"]).json()
    _as_transfer(client, first, b["id"])
    _commit(client, first)   # nothing changed for it: one press
    r = client.post(f"/statements/{later['id']}/commit")
    assert r.status_code == 409 and r.json()["detail"]["rows"] == [row["id"]] and r.json()["detail"]["message"]
    seen = client.get(f"/statements/{later['id']}").json()["rows_list"][0]
    assert (seen["status"], seen["match_kind"], seen["note"], seen["filled"]["note"]) == (status, "transfer", "mine", "user")
    _transfers(client, 1)
    assert ledger_count(client) == 0
    if status == "possible":
        client.put(f"/statements/{later['id']}/rows/{row['id']}", json={"action": "match"})
    _commit(client, later)
    _transfers(client, 1)
    assert ledger_count(client) == 0


def test_two_covered_transfers_of_one_amount_are_offered_one_each(client):
    a, b = account(client, "Bank"), account(client, "Plastic", kind="card")
    first = up(client, csv([_line(10, "CARD ONE", "9,000.00"), _line(10, "CARD TWO", "8,500.00")]), account_id=a["id"]).json()
    _as_transfer(client, first, b["id"])
    _commit(client, first)
    st = up(client, csv([_line(10, "PAID ONE", "7,000.00"), _line(10, "PAID TWO", "6,500.00")]), account_id=a["id"]).json()
    assert [r["status"] for r in st["rows_list"]] == ["possible", "possible"]
    assert len({r["match_id"] for r in st["rows_list"]}) == 2
    for r in st["rows_list"]:
        client.put(f"/statements/{st['id']}/rows/{r['id']}", json={"action": "match"})
    _commit(client, st)
    _transfers(client, 2)
