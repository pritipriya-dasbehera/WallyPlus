"""Accounts and transfers: the accounts API, account_id on transactions and rules, the encryption guard,
and the upgrade of a 2.5.6 database.

Run with: pytest tests
"""
import hashlib
import shutil
import sqlite3
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from api import database
from api.models.accounts import Account
from api.models.recurring_transactions import RecurringTransaction
from api.models.transactions import Transaction
from tests.test_api import TODAY, expense, rule, make_client, client, couple  # noqa: F401 (the fixtures)

def account(client, name="Bank", **kw):
    r = client.post("/accounts", json={"name": name, "kind": "bank", "balance": "100.00", "balance_date": "2026-10-01", **kw})
    assert r.status_code == 200, r.text
    return r.json()

def transfer(client, a, b, amount="25.00", **kw):
    r = client.post("/transfers", json={"date": TODAY, "amount": amount, "from_account": a["id"], "to_account": b["id"], **kw})
    assert r.status_code == 200, r.text
    return r.json()

def ledger_row(client, tx_id):
    body = client.get("/ledger").json()
    col = body["columns"].index("account_id")
    row = next(r for r in body["rows"] if r[0] == tx_id.replace("-", ""))
    return row[col] if len(row) > col else None

# ---------- accounts ----------
def test_create_lists_by_position_and_defaults(client):
    a = account(client, "Santander", last4="4821", balance="-12.50")
    b = client.post("/accounts", json={"name": "Cash", "kind": "cash"}).json()
    assert a["balance"] == "-12.50" and a["last4"] == "4821" and a["archived"] is False
    # No balance given: nothing, as of today
    assert b["balance"] == "0.00" and b["balance_date"] == TODAY
    assert [x["name"] for x in client.get("/accounts").json()] == ["Santander", "Cash"]

@pytest.mark.parametrize("body", [
    {"name": ""}, {"name": "   "}, {"name": "x" * 61}, {"name": "A", "kind": "crypto"}, {"name": "A", "last4": "12"}, {"name": "A", "last4": "12ab"},
    {"name": "A", "balance": "10000000000.00"}, {"name": "A", "balance": "abc"},
])
def test_an_account_is_validated(client, body):
    assert client.post("/accounts", json=body).status_code == 422

def test_names_are_unique_ignoring_case_and_trimmed(client):
    a = account(client, "Bank")
    r = client.post("/accounts", json={"name": " bank "})
    assert r.status_code == 400
    other = account(client, "Cash")
    assert client.put(f"/accounts/{other['id']}", json={"name": "BANK"}).status_code == 400
    # Its own name, in another case, is fine
    assert client.put(f"/accounts/{a['id']}", json={"name": "BANK"}).json()["name"] == "BANK"
    assert account(client, "x" * 60)["name"] == "x" * 60

def test_same_name_needs_different_last4(client):
    a = account(client, "PNB Card", last4="1111")
    r = client.post("/accounts", json={"name": "pnb card", "last4": "1111"})
    assert r.status_code == 400 and r.json()["detail"] == "You already have an account with this name and last 4 digits."
    b = account(client, "PNB Card", last4="2222")
    # Changing the digits to a taken pair is refused, and nothing changes
    assert client.put(f"/accounts/{b['id']}", json={"last4": "1111"}).status_code == 400
    assert client.put(f"/accounts/{b['id']}", json={"last4": "3333"}).json()["last4"] == "3333"
    assert a["name"] == b["name"]

def test_becoming_cash_cannot_collide(client):
    account(client, "Wallet", kind="cash")
    w = account(client, "Wallet", last4="1234")
    r = client.put(f"/accounts/{w['id']}", json={"kind": "cash"})
    assert r.status_code == 400 and "last 4" in r.json()["detail"]

def test_import_matches_an_account_by_label_or_bare_name(client):
    a = account(client, "PNB Card", last4="1111")
    b = account(client, "PNB Card", last4="2222")
    rows = [{"date": "2026-10-20", "name": f"S{i}", "amount": "-1.00", "account": x} for i, x in enumerate(["pnb card ••2222", "PNB Card ••1111", "PNB Card"])]
    got = [r["account_id"] for r in client.post("/import/preview", json=rows).json()["rows"]]
    assert got == [b["id"], a["id"], a["id"]]

def test_update_is_partial_and_can_archive(client):
    a = account(client, "Bank", last4="1234")
    r = client.put(f"/accounts/{a['id']}", json={"archived": True})
    assert r.json()["archived"] is True and r.json()["name"] == "Bank" and r.json()["last4"] == "1234"
    r = client.put(f"/accounts/{a['id']}", json={"balance": "55.55", "balance_date": "2026-09-30", "kind": "wallet", "last4": ""})
    assert (r.json()["balance"], r.json()["balance_date"], r.json()["kind"], r.json()["last4"]) == ("55.55", "2026-09-30", "wallet", "")
    assert client.put(f"/accounts/{a['id']}", json={"balance_date": None}).status_code == 422
    assert client.put(f"/accounts/{a['id']}", json={"name": ""}).status_code == 422
    assert client.put("/accounts/nothing", json={"name": "x"}).status_code == 404
    # Archived accounts are still listed
    assert [x["archived"] for x in client.get("/accounts").json()] == [True]

def test_order(client):
    a, b, c = account(client, "A"), account(client, "B"), account(client, "C")
    r = client.put("/accounts/order", json=[c["id"], a["id"], b["id"], "unknown"])
    assert r.status_code == 200
    assert [x["name"] for x in r.json()] == ["C", "A", "B"]
    assert [x["name"] for x in client.get("/accounts").json()] == ["C", "A", "B"]
    # "order" is not taken for an id
    assert client.put("/accounts/order", json=[]).status_code == 200

def test_usage_counts_entries_rules_and_transfers(client):
    a, b = account(client, "A"), account(client, "B")
    assert client.get(f"/accounts/{a['id']}/usage").json() == {"transactions": 0, "rules": 0, "transfers": 0}
    expense(client, account_id=a["id"])
    expense(client, account_id=a["id"])
    expense(client, account_id=b["id"])
    rule(client, account_id=a["id"], startDate="2026-10-30")
    transfer(client, a, b)
    assert client.get(f"/accounts/{a['id']}/usage").json() == {"transactions": 2, "rules": 1, "transfers": 1}
    assert client.get(f"/accounts/{b['id']}/usage").json() == {"transactions": 1, "rules": 0, "transfers": 1}
    assert client.get("/accounts/nothing/usage").status_code == 404

def test_deleting_an_unused_account_just_deletes_it(client):
    a = account(client)
    assert client.delete(f"/accounts/{a['id']}").json() == {"ok": True}
    assert client.get("/accounts").json() == []
    assert client.delete(f"/accounts/{a['id']}").status_code == 404

def test_deleting_a_used_account_needs_somewhere_to_move_its_entries(client):
    a, b = account(client, "A"), account(client, "B")
    t = expense(client, account_id=a["id"])
    r = client.delete(f"/accounts/{a['id']}")
    assert r.status_code == 409 and r.json()["detail"]["usage"]["transactions"] == 1
    assert len(client.get("/accounts").json()) == 2
    # Moved to another account
    assert client.delete(f"/accounts/{a['id']}?move_to={b['id']}").status_code == 200
    assert ledger_row(client, t["id"]) == b["id"]
    # Moved to none: allowed without transfers
    t2 = expense(client, account_id=b["id"])
    assert client.delete(f"/accounts/{b['id']}?move_to=none").status_code == 200
    assert ledger_row(client, t["id"]) is None and ledger_row(client, t2["id"]) is None

def test_deleting_moves_rules_and_their_next_charges_too(client):
    a, b = account(client, "A"), account(client, "B")
    r = rule(client, account_id=a["id"], startDate="2026-10-30")
    assert client.delete(f"/accounts/{a['id']}?move_to={b['id']}").status_code == 200
    assert client.get("/recurring").json()[0]["account_id"] == b["id"]
    assert r["account_id"] == a["id"]

def test_deleting_an_account_with_transfers(client):
    a, b, c = account(client, "A"), account(client, "B"), account(client, "C")
    t1, t2 = transfer(client, a, b), transfer(client, c, a)
    # Not to none, and not onto the other side of a transfer
    assert client.delete(f"/accounts/{a['id']}?move_to=none").status_code == 409
    assert client.delete(f"/accounts/{a['id']}?move_to={b['id']}").status_code == 409
    assert client.delete(f"/accounts/{a['id']}?move_to={c['id']}").status_code == 409
    assert client.delete(f"/accounts/{a['id']}?move_to={a['id']}").status_code == 400
    assert client.delete(f"/accounts/{a['id']}?move_to=missing").status_code == 404
    assert len(client.get("/accounts").json()) == 3 and len(client.get("/transfers").json()) == 2
    # Another account takes them over
    d = account(client, "D")
    assert client.delete(f"/accounts/{a['id']}?move_to={d['id']}").status_code == 200
    got = {t["id"]: t for t in client.get("/transfers").json()}
    assert (got[t1["id"]]["from_account"], got[t1["id"]]["to_account"]) == (d["id"], b["id"])
    assert (got[t2["id"]]["from_account"], got[t2["id"]]["to_account"]) == (c["id"], d["id"])

# ---------- transfers ----------
def test_transfers_are_created_edited_and_deleted(couple):
    client, alex, ana = couple
    a, b = account(client, "A"), account(client, "B")
    t = transfer(client, a, b, "40.50", note=" cash ")
    assert t["amount"] == "40.50" and t["note"] == "cash" and t["created_by"] == alex
    assert t["from_friend"] is None and t["to_friend"] is None
    r = client.put(f"/transfers/{t['id']}", json={"amount": "41", "from_account": b["id"], "to_account": a["id"], "date": "2026-10-20", "note": ""})
    assert (r.json()["amount"], r.json()["from_account"], r.json()["date"], r.json()["note"]) == ("41.00", b["id"], "2026-10-20", "")
    # Newest first
    newer = transfer(client, a, b)
    assert [x["id"] for x in client.get("/transfers").json()] == [newer["id"], t["id"]]
    assert client.delete(f"/transfers/{t['id']}").json() == {"ok": True}
    assert client.delete(f"/transfers/{t['id']}").status_code == 404
    assert client.put(f"/transfers/{t['id']}", json={"note": "x"}).status_code == 404

@pytest.mark.parametrize("change", [
    {"amount": "0"}, {"amount": "-5"}, {"amount": "100000000"}, {"amount": None}, {"date": None}, {"to_account": None},
])
def test_a_transfer_is_validated(client, change):
    a, b = account(client, "A"), account(client, "B")
    body = {"date": TODAY, "amount": "5", "from_account": a["id"], "to_account": b["id"], **change}
    assert client.post("/transfers", json=body).status_code == 422
    t = transfer(client, a, b)
    assert client.put(f"/transfers/{t['id']}", json=change).status_code == 422

def test_a_transfer_goes_between_two_known_accounts(client):
    a, b = account(client, "A"), account(client, "B")
    base = {"date": TODAY, "amount": "5"}
    assert client.post("/transfers", json={**base, "from_account": a["id"], "to_account": a["id"]}).status_code == 400
    assert client.post("/transfers", json={**base, "from_account": a["id"], "to_account": "nope"}).status_code == 400
    assert client.post("/transfers", json={**base, "from_account": "nope", "to_account": b["id"]}).status_code == 400
    # Friends arrived in stage 3: a friend that does not exist is refused like an unknown account
    assert client.post("/transfers", json={**base, "from_friend": "x", "to_account": b["id"]}).status_code == 400
    t = transfer(client, a, b)
    assert client.put(f"/transfers/{t['id']}", json={"to_account": a["id"]}).status_code == 400
    assert client.get("/transfers").json()[0]["from_account"] == a["id"]

def test_undoing_a_deleted_transfer_brings_it_back_with_its_id(client):
    a, b = account(client, "A"), account(client, "B")
    t = transfer(client, a, b)
    client.delete(f"/transfers/{t['id']}")
    body = {k: t[k] for k in ("id", "date", "amount", "from_account", "to_account", "note", "created_by", "created_date")}
    r = client.post("/transfers/restore", json=[body])
    assert r.status_code == 200 and r.json()[0]["id"] == t["id"] and r.json()[0]["created_date"][:19] == t["created_date"][:19]
    # Twice: nothing doubles
    assert client.post("/transfers/restore", json=[body]).json() == []
    assert len(client.get("/transfers").json()) == 1
    # An account deleted meanwhile cannot be restored into
    client.delete(f"/transfers/{t['id']}")
    client.delete(f"/accounts/{b['id']}")
    assert client.post("/transfers/restore", json=[body]).status_code == 400

def test_a_transfer_is_neither_spending_nor_income(client):
    a, b = account(client, "A"), account(client, "B")
    expense(client, amount="12.00", account_id=a["id"])
    before = (client.get("/summary/monthly").json(), client.get("/ledger").json(), client.get("/transactions").json())
    transfer(client, a, b, "500.00")
    transfer(client, b, a, "20.00")
    after = (client.get("/summary/monthly").json(), client.get("/ledger").json(), client.get("/transactions").json())
    assert before == after
    assert len(after[1]["rows"]) == 1
    assert after[0]["months"][0]["expense"] == 1200 and after[0]["months"][0]["income"] == 0

# ---------- account_id on transactions ----------
def test_account_id_goes_through_create_update_and_the_ledger(client):
    a, b = account(client, "A"), account(client, "B")
    t = expense(client, account_id=a["id"])
    assert t["account_id"] == a["id"] and ledger_row(client, t["id"]) == a["id"]
    assert expense(client)["account_id"] is None
    # An empty string is none; an unknown account is refused
    assert expense(client, account_id="")["account_id"] is None
    r = client.post("/transactions", json={"name": "x", "category": "Food", "amount": "1", "date": TODAY, "account_id": "nope"})
    assert r.status_code == 400
    # Update keeps it unless it is changed, and can clear it
    assert client.put(f"/transactions/{t['id']}", json={"note": "n"}).json()["account_id"] == a["id"]
    assert client.put(f"/transactions/{t['id']}", json={"account_id": b["id"]}).json()["account_id"] == b["id"]
    assert client.put(f"/transactions/{t['id']}", json={"account_id": None}).json()["account_id"] is None
    assert client.put(f"/transactions/{t['id']}", json={"account_id": "nope"}).status_code == 400
    assert client.get(f"/transactions/id/{t['id']}").json()[0]["account_id"] is None

def test_bulk_sets_the_account_of_many_and_leaves_the_rest(couple):
    client, alex, ana = couple
    a = account(client, "A")
    one, two = expense(client, person_id=alex), expense(client, person_id=ana, account_id=a["id"], category="Food")
    r = client.post("/transactions/bulk", json={"ids": [one["id"], two["id"]], "action": "update", "account_id": a["id"], "set_account": True})
    assert r.json()["count"] == 2
    assert ledger_row(client, one["id"]) == ledger_row(client, two["id"]) == a["id"]
    # Nothing else changed, the category included
    assert {t["id"]: t["category"] for t in client.get("/transactions").json()} == {one["id"]: "Groceries", two["id"]: "Food"}
    client.post("/transactions/bulk", json={"ids": [one["id"]], "action": "update", "account_id": None, "set_account": True})
    assert ledger_row(client, one["id"]) is None and ledger_row(client, two["id"]) == a["id"]
    # Not asked for: the account stays when something else is changed
    client.post("/transactions/bulk", json={"ids": [two["id"]], "action": "update", "category": "Fun"})
    assert ledger_row(client, two["id"]) == a["id"]
    assert client.post("/transactions/bulk", json={"ids": [two["id"]], "action": "update", "account_id": "nope", "set_account": True}).status_code == 400

def test_undoing_a_delete_restores_the_account_or_none_when_it_is_gone(client):
    a, b = account(client, "A"), account(client, "B")
    t = expense(client, account_id=a["id"])
    u = expense(client, account_id=b["id"])
    bodies = []
    for x in (t, u):
        body = dict(x)
        for k in ("created_by",):
            body[k] = x[k]
        bodies.append(body)
        client.delete(f"/transactions/{x['id']}")
    client.delete(f"/accounts/{b['id']}")
    r = client.post("/transactions/restore", json=bodies)
    assert r.status_code == 200, r.text
    assert {x["id"]: x["account_id"] for x in r.json()} == {t["id"]: a["id"], u["id"]: None}
    assert ledger_row(client, t["id"]) == a["id"]

def test_a_split_receipt_shares_one_account(client):
    a = account(client)
    parts = [{"name": "Super", "category": c, "amount": "5.00", "date": TODAY, "account_id": a["id"]} for c in ("Groceries", "Home")]
    r = client.post("/transactions/group", json=parts)
    assert r.status_code == 200 and {x["account_id"] for x in r.json()} == {a["id"]}
    assert client.post("/transactions/group", json=[{**parts[0], "account_id": "nope"}, parts[1]]).status_code == 400

def test_a_recurring_rule_gives_its_account_to_every_charge(client, monkeypatch):
    from api.services.engine import run_all
    a, b = account(client, "A"), account(client, "B")
    r = rule(client, account_id=a["id"], startDate="2026-08-27")
    assert r["account_id"] == a["id"]
    made = [t for t in client.get("/transactions").json() if t["recurringID"] == r["id"]]
    assert len(made) == 2 and {t["account_id"] for t in made} == {a["id"]}
    assert client.post("/recurring", json={"name": "x", "category": "Food", "amount": "1", "startDate": TODAY, "account_id": "nope"}).status_code == 400

    # "From the next charge" ends this rule and starts another, which keeps the account unless one is chosen
    r2 = client.put(f"/recurring/{r['id']}", json={"amount": "20", "applyTo": "later"}).json()
    assert r2["id"] != r["id"] and r2["account_id"] == a["id"] and r2["startDate"] == "2026-10-27"
    r3 = client.put(f"/recurring/{r['id']}", json={"account_id": b["id"], "applyTo": "later"})
    assert r3.status_code == 400  # it ended before the next charge: the new rule is the one to change
    r3 = client.put(f"/recurring/{r2['id']}", json={"account_id": b["id"], "applyTo": "later"}).json()
    assert r3["account_id"] == b["id"]
    # The charge it adds on its day
    monkeypatch.setenv("WALLY_TODAY", "2026-10-27")
    with Session(database.engine) as db:
        run_all(db)
    charge = next(t for t in client.get("/transactions").json() if t["recurringID"] == r3["id"] and t["date"] == "2026-10-27")
    assert charge["account_id"] == b["id"]
    # A rule that already made charges, changed "from the next charge": the new rule has the new account
    r4 = client.put(f"/recurring/{r3['id']}", json={"account_id": a["id"], "applyTo": "later"}).json()
    assert r4["id"] != r3["id"] and r4["account_id"] == a["id"]
    assert client.get(f"/recurring/{r3['id']}").json()[0]["account_id"] == b["id"]
    # "All": the past charges are rewritten too
    client.put(f"/recurring/{r['id']}", json={"account_id": None, "applyTo": "all"})
    assert {t["account_id"] for t in client.get("/transactions").json() if t["recurringID"] == r["id"]} == {None}

def test_import_matches_an_account_by_name(client):
    a = account(client, "Santander")
    rows = [
        {"date": "2026-10-20", "name": "SHOP ONE", "amount": "-15.20", "account": "santander"},
        {"date": "2026-10-21", "name": "SHOP TWO", "amount": "-9.00", "account": "Nowhere"},
        {"date": "2026-10-22", "name": "SHOP THREE", "amount": "-3.00"},
    ]
    prev = client.post("/import/preview", json=rows).json()["rows"]
    assert [(r["account_id"], r["account_unknown"]) for r in prev] == [(a["id"], False), (None, True), (None, False)]
    commit = [{**rows[i], "import_ref": f"ref-{i}", "action": "add", "category": "Shopping", "account_id": prev[i]["account_id"]} for i in range(3)]
    assert client.post("/import/commit", json={"rows": commit}).json()["added"] == 3
    got = {t["name"]: t["account_id"] for t in client.get("/transactions").json()}
    assert got == {"SHOP ONE": a["id"], "SHOP TWO": None, "SHOP THREE": None}
    bad = [{**rows[0], "import_ref": "ref-x", "action": "add", "category": "Shopping", "account_id": "nope"}]
    assert client.post("/import/commit", json={"rows": bad}).status_code == 400
    # Older files, without the column, work as before
    assert client.post("/import/preview", json=[{"date": "2026-10-20", "name": "X", "amount": "-1"}]).status_code == 200

# ---------- API keys ----------
def test_api_keys_read_accounts_and_transfers_but_cannot_change_them(client):
    a, b = account(client, "A"), account(client, "B")
    t = transfer(client, a, b)
    read = client.post("/api-keys", json={"name": "Read", "scope": "read"}).json()["key"]
    write = client.post("/api-keys", json={"name": "Write", "scope": "write"}).json()["key"]
    anon = TestClient(client.app)
    for key in (read, write):
        h = {"x-api-key": key}
        assert [x["id"] for x in anon.get("/accounts", headers=h).json()] == [a["id"], b["id"]]
        assert anon.get("/transfers", headers=h).json()[0]["id"] == t["id"]
        assert anon.get(f"/accounts/{a['id']}/usage", headers=h).status_code == 200
        assert anon.post("/accounts", json={"name": "New"}, headers=h).status_code == 403
        assert anon.put(f"/accounts/{a['id']}", json={"name": "New"}, headers=h).status_code == 403
        assert anon.put("/accounts/order", json=[a["id"]], headers=h).status_code == 403
        assert anon.delete(f"/accounts/{a['id']}", headers=h).status_code == 403
        assert anon.post("/transfers", json={"date": TODAY, "amount": "1", "from_account": a["id"], "to_account": b["id"]}, headers=h).status_code == 403
        assert anon.put(f"/transfers/{t['id']}", json={"note": "x"}, headers=h).status_code == 403
        assert anon.delete(f"/transfers/{t['id']}", headers=h).status_code == 403
        assert anon.post("/transfers/restore", json=[], headers=h).status_code == 403
    assert len(client.get("/accounts").json()) == 2 and len(client.get("/transfers").json()) == 1
    # A write key can still put an account on a transaction
    r = anon.post("/transactions", json={"name": "x", "category": "Food", "amount": "1", "date": TODAY, "account_id": a["id"]}, headers={"x-api-key": write})
    assert r.status_code == 200 and r.json()["account_id"] == a["id"]

# ---------- encryption ----------
def start_encrypting(client, person_id, password):
    """What the browser sends to turn encryption on (see tests/test_vault.py turn_on)."""
    import os
    from tests import vault_crypto as vc
    kdf = client.get("/vault/kdf").json()
    current = vc.from_password(password, kdf["salt"])[0] if kdf["salt"] else password
    salt = vc.new_salt()
    login, unlock_key = vc.from_password(password, salt)
    secret, vault_id = os.urandom(32), os.urandom(16).hex()
    rlogin, runlock = vc.from_recovery_key(vc.parse_recovery_key(vc.new_recovery_key()))
    return client.post("/vault/convert/start", json={
        "direction": "on", "current": current, "vault_id": vault_id, "salt": salt, "login_key": login, "wrap": vc.lock(unlock_key, secret, vault_id),
        "recovery_login": rlogin, "recovery_wrap": vc.lock(runlock, secret, vault_id),
    })

def digest():
    database.engine.dispose()
    return hashlib.sha256(database.DB_PATH.read_bytes()).hexdigest()

@pytest.mark.parametrize("what", ["account", "transfer", "transaction", "rule"])
def test_encryption_is_refused_while_accounts_are_in_use(make_client, tmp_path, what):
    pytest.importorskip("argon2")
    pytest.importorskip("cryptography")
    from tests.test_vault import plain_household, PASS, turn_on
    client = make_client()
    alex, ana = plain_household(client)
    a, b = account(client, "A"), account(client, "B")
    if what == "transfer":
        transfer(client, a, b)
    if what == "transaction":
        expense(client, account_id=a["id"])
    if what == "rule":
        rule(client, account_id=a["id"], startDate="2026-10-30")
    if what in ("transaction", "rule"):
        # Only the entries are in use: the accounts themselves are gone
        client.delete(f"/accounts/{b['id']}")
    assert client.post("/login", json={"person_id": alex, "password": PASS}).status_code == 200
    before = digest()
    r = start_encrypting(client, alex, PASS)
    assert r.status_code == 409, r.text
    assert "can’t be turned on" in r.json()["detail"]
    # Nothing paused, written or left over
    assert digest() == before
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == ["wally.db"]
    assert client.get("/auth/status").json()["vault"]["paused"] is None
    assert client.post("/transactions", json={"name": "still works", "category": "Food", "amount": "1", "date": TODAY}).status_code == 200

def test_encryption_still_turns_on_once_nothing_is_left(make_client):
    pytest.importorskip("argon2")
    pytest.importorskip("cryptography")
    from tests.test_vault import plain_household, PASS, turn_on, export
    client = make_client()
    alex, ana = plain_household(client)
    a = account(client, "A")
    t = expense(client, account_id=a["id"])
    assert client.post("/login", json={"person_id": alex, "password": PASS}).status_code == 200
    assert start_encrypting(client, alex, PASS).status_code == 409
    assert client.delete(f"/accounts/{a['id']}?move_to=none").status_code == 200
    before = export()
    assert turn_on(client, alex, PASS)["count"] == len(before)

def test_the_new_paths_are_refused_once_encrypted_and_open_to_no_key(make_client):
    pytest.importorskip("argon2")
    pytest.importorskip("cryptography")
    from tests.test_vault import plain_household, PASS, turn_on
    client = make_client()
    alex, ana = plain_household(client)
    assert client.post("/login", json={"person_id": alex, "password": PASS}).status_code == 200
    turn_on(client, alex, PASS)
    for method, path in (("GET", "/accounts"), ("GET", "/transfers"), ("POST", "/accounts"), ("POST", "/transfers/restore"), ("GET", "/accounts/x/usage")):
        r = client.request(method, path, json={} if method != "GET" else None)
        assert r.status_code == 409 and "encrypted" in r.json()["detail"], (method, path, r.status_code)
    # A key gets the same answer: nothing of accounts is kept for it either
    assert client.get("/accounts", headers={"x-api-key": "wly_whatever"}).status_code == 409

def test_accounts_make_a_backup_a_plain_one(client, tmp_path):
    from api.services import backups
    database.engine.dispose()
    before = backups.plain_rows(database.DB_PATH)   # the starting categories
    account(client)
    database.engine.dispose()
    assert backups.plain_rows(database.DB_PATH) == before + 1
    assert "account" in backups.PLAIN_TABLES and "transfer" in backups.PLAIN_TABLES

# ---------- upgrading a 2.5.6 database ----------
def make_256(path):
    """A database as 2.5.6 left it: today's tables without the account columns, and with rows to keep."""
    database.configure(path.parent)
    database.create_db_and_tables()
    with Session(database.engine) as db:
        db.add(Transaction(name="Mercadona", category="Groceries", amount=Decimal("23.45"), date=date(2026, 10, 20), note="pan"))
        db.add(Transaction(name="Salary", category="Income", amount=Decimal("2000"), type="income", date=date(2026, 10, 1)))
        db.add(RecurringTransaction(name="Netflix", category="Fun", amount=Decimal("13.99"), startDate=date(2026, 8, 27), last_run=date(2026, 10, 24)))
        db.commit()
    database.engine.dispose()
    conn = sqlite3.connect(path)
    conn.execute("DROP INDEX ix_transaction_account_id")
    conn.execute('ALTER TABLE "transaction" DROP COLUMN account_id')
    conn.execute("ALTER TABLE recurringtransaction DROP COLUMN account_id")
    conn.execute("DROP TABLE account")
    conn.execute("DROP TABLE transfer")
    conn.commit()
    conn.close()

def table_rows(path, table, skip="account_id"):
    conn = sqlite3.connect(path)
    cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")') if r[1] != skip]
    rows = conn.execute(f'SELECT {", ".join(cols)} FROM "{table}" ORDER BY id').fetchall()
    conn.close()
    return rows

def test_a_256_database_gains_the_columns_keeps_every_row_and_is_copied_once(make_client, tmp_path):
    old = tmp_path / "old" / "wally.db"
    old.parent.mkdir()
    make_256(old)
    conn = sqlite3.connect(old)
    assert "account_id" not in [r[1] for r in conn.execute('PRAGMA table_info("transaction")')]
    assert not conn.execute("SELECT name FROM sqlite_master WHERE name IN ('account', 'transfer')").fetchall()
    conn.close()
    before = {t: table_rows(old, t) for t in ("transaction", "recurringtransaction")}
    assert len(before["transaction"]) == 2 and len(before["recurringtransaction"]) == 1

    client = make_client(old)
    live = tmp_path / "wally.db"
    conn = sqlite3.connect(live)
    for table in ("transaction", "recurringtransaction"):
        assert "account_id" in [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]
    assert ("ix_transaction_account_id",) in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
    assert {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")} >= {"account", "transfer"}
    conn.close()
    assert {t: table_rows(live, t) for t in before} == before
    assert client.get("/accounts").json() == [] and client.get("/transfers").json() == []
    assert len(client.get("/ledger").json()["rows"]) == 2
    # One copy, as it was before the columns came
    copies = sorted((tmp_path / "backups").glob("pre-accounts-*.db"))
    assert len(copies) == 1 and copies[0].name == f"pre-accounts-{TODAY}.db"
    assert {t: table_rows(copies[0], t, skip="nothing") for t in before} == {t: table_rows(old, t, skip="nothing") for t in before}
    saved = copies[0].read_bytes()

    # Another start: nothing is copied again, and nothing is lost
    client2 = make_client()
    assert len(list((tmp_path / "backups").glob("pre-accounts-*.db"))) == 1
    assert copies[0].read_bytes() == saved
    assert {t: table_rows(live, t) for t in before} == before
    assert len(client2.get("/ledger").json()["rows"]) == 2

def test_a_new_database_makes_no_copy(client, tmp_path):
    assert not (tmp_path / "backups").exists() or not list((tmp_path / "backups").glob("pre-accounts-*.db"))

# ---------- review round 1 ----------
@pytest.mark.parametrize("field", ["name", "kind", "last4", "balance", "balance_date", "archived"])
def test_a_null_is_refused_on_every_field_and_the_list_stays_readable(client, field):
    a = account(client, "Bank")
    assert client.put(f"/accounts/{a['id']}", json={field: None}).status_code == 422
    # Nothing was stored: the account reads back as it was
    assert client.get("/accounts").json() == [a]

@pytest.mark.parametrize("name", ["Épargne", "straße", "ÅRHUS", "Ωmega"])
def test_names_are_unique_outside_english_letters_too(client, name):
    account(client, name)
    other = {"Épargne": "ÉPARGNE", "straße": "STRASSE", "ÅRHUS": "århus", "Ωmega": "ωMEGA"}[name]
    assert client.post("/accounts", json={"name": other}).status_code == 400

@pytest.mark.parametrize("balance", ["1e1000", "9" * 60, "-" + "9" * 60, "NaN", "Infinity", "-Infinity", "10000000000.00", "1E+20"])
def test_a_very_large_balance_is_a_422_not_a_500(client, balance):
    assert client.post("/accounts", json={"name": "A", "balance": balance}).status_code == 422
    a = account(client, "B")
    assert client.put(f"/accounts/{a['id']}", json={"balance": balance}).status_code == 422
    assert client.get("/accounts").json() == [a]

@pytest.mark.parametrize("amount", ["1e1000", "9" * 60, "NaN", "Infinity", "100000000.00"])
def test_a_very_large_transfer_is_a_422_not_a_500(client, amount):
    a, b = account(client, "A"), account(client, "B")
    r = client.post("/transfers", json={"date": TODAY, "amount": amount, "from_account": a["id"], "to_account": b["id"]})
    assert r.status_code == 422

def test_an_account_made_while_encryption_starts_is_not_lost(make_client, tmp_path, monkeypatch):
    pytest.importorskip("argon2")
    pytest.importorskip("cryptography")
    from api.services import conversion
    from tests.test_vault import plain_household, PASS
    client = make_client()
    alex, ana = plain_household(client)
    assert client.post("/login", json={"person_id": alex, "password": PASS}).status_code == 200
    check = conversion.check_expired
    made = []
    def late():
        # An account created after the first check, before the pause holds writes
        if not made:
            made.append(1)
            with Session(database.engine) as db:
                db.add(Account(name="Late"))
                db.commit()
        check()
    monkeypatch.setattr(conversion, "check_expired", late)
    r = start_encrypting(client, alex, PASS)
    assert r.status_code == 409 and "account" in r.json()["detail"]
    # It aborted cleanly and the account is still there
    assert [x["name"] for x in client.get("/accounts").json()] == ["Late"]
    assert client.get("/auth/status").json()["vault"]["paused"] is None

def prepare_256(make_client, tmp_path):
    old = tmp_path / "old" / "wally.db"
    old.parent.mkdir()
    make_256(old)
    return old

def test_an_empty_backup_from_a_failed_copy_is_not_accepted(make_client, tmp_path):
    old = prepare_256(make_client, tmp_path)
    backups = tmp_path / "backups"
    backups.mkdir()
    bad = backups / f"pre-accounts-{TODAY}.db"
    bad.write_bytes(b"")
    client = make_client(old)
    # The empty file was replaced by a real copy, made before the columns came
    conn = sqlite3.connect(bad)
    assert conn.execute('SELECT count(*) FROM "transaction"').fetchone()[0] == 2
    assert "account_id" not in [r[1] for r in conn.execute('PRAGMA table_info("transaction")')]
    conn.close()
    assert not list(backups.glob("*.part"))
    assert len(client.get("/ledger").json()["rows"]) == 2

def test_a_failed_copy_leaves_no_backup_and_stops_the_upgrade(make_client, tmp_path, monkeypatch):
    old = prepare_256(make_client, tmp_path)
    real = database.copy_database
    def broken(source, target):
        real(source, target)
        target.write_bytes(target.read_bytes()[:100])   # cut short
    monkeypatch.setattr(database, "copy_database", broken)
    with pytest.raises(Exception):
        make_client(old)
    backups = tmp_path / "backups"
    assert not list(backups.glob("pre-accounts-*.db")) and not list(backups.glob("*.part"))
    # Nothing was changed: the columns are not there
    conn = sqlite3.connect(tmp_path / "wally.db")
    assert "account_id" not in [r[1] for r in conn.execute('PRAGMA table_info("transaction")')]
    conn.close()


def test_cash_has_no_last_four_digits(client):
    c = client.post("/accounts", json={"name": "Wallet", "kind": "cash", "last4": "1234"}).json()
    assert c["last4"] == ""
    b = account(client, "Bank2", last4="4321")
    r = client.put(f"/accounts/{b['id']}", json={"kind": "cash"})
    assert r.json()["last4"] == ""
    assert client.put(f"/accounts/{b['id']}", json={"last4": "9999"}).json()["last4"] == ""
