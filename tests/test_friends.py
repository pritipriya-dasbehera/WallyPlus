"""Friends and who owes whom: shared costs (only the user's own share counts as spending), one running balance per friend,
repayments linked to expenses in full or in part, and repayments that are never income.

Run with: pytest tests
"""
import re
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from api import database
from api.services import entries
from tests.test_accounts import account, transfer, start_encrypting, digest
from tests.test_api import TODAY, expense, make_client, client, couple  # noqa: F401 (the fixtures)

ROOT = Path(__file__).resolve().parent.parent

def friend(client, name="Sam", **kw):
    r = client.post("/friends", json={"name": name, **kw})
    assert r.status_code == 200, r.text
    return r.json()

def cents(value) -> int:
    return round(float(value) * 100)

def shared(client, paid, friends, **kw):
    """A cost of `paid` where each friend owes the cents given: {friend id: cents}. The own share is what is left."""
    own = cents(paid) - sum(friends.values())
    return expense(client, amount=f"{own / 100:.2f}", friend_shares=friends, **kw)

def lend(client, a, f, amount="10.00", **kw):
    r = client.post("/transfers", json={"date": TODAY, "amount": amount, "from_account": a["id"] if a else None, "to_friend": f["id"], **kw})
    assert r.status_code == 200, r.text
    return r.json()

def repay(client, f, a, amount="10.00", **kw):
    r = client.post("/transfers", json={"date": TODAY, "amount": amount, "from_friend": f["id"], "to_account": a["id"] if a else None, **kw})
    assert r.status_code == 200, r.text
    return r.json()

# ---------- the figures the browser works out, worked out again here from the API's own answers ----------
def friend_balance(client, f) -> int:
    """Positive: they owe the user. opening + their parts - expenses they paid + transfers to them - transfers from them"""
    c = cents(next(x for x in client.get("/friends").json() if x["id"] == f["id"])["opening"])
    for t in client.get("/transactions").json():
        c += (t["friend_shares"] or {}).get(f["id"], 0)
        if t["paid_by_friend"] == f["id"]:
            c -= cents(t["amount"])
    for m in client.get("/transfers").json():
        c += cents(m["amount"]) if m["to_friend"] == f["id"] else -cents(m["amount"]) if m["from_friend"] == f["id"] else 0
    return c

def account_balance(client, a) -> int:
    """What it was told it held, plus income, less what was paid (own share and friends' parts), plus transfers in, less transfers out"""
    c = cents(a["balance"])
    for t in client.get("/transactions").json():
        if t["account_id"] != a["id"] or t["date"] <= a["balance_date"]:
            continue
        paid = cents(t["amount"]) + sum((t["friend_shares"] or {}).values())
        c += paid if t["type"] == "income" else -paid
    for m in client.get("/transfers").json():
        if m["date"] > a["balance_date"]:
            c += cents(m["amount"]) if m["to_account"] == a["id"] else -cents(m["amount"]) if m["from_account"] == a["id"] else 0
    return c

def totals(client):
    months = client.get("/summary/monthly").json()["months"]
    return sum(m["expense"] for m in months), sum(m["income"] for m in months)

def links(client, m, pairs):
    return client.put(f"/transfers/{m['id']}/settlements", json={"links": [{"transaction_id": t["id"], "cents": c} for t, c in pairs]})

def restore_body(t):
    keep = ("id", "recurringID", "name", "category", "tags", "amount", "type", "date", "person_id", "shares", "paid_by", "note", "account_id",
            "friend_shares", "paid_by_friend", "group_id", "created_by", "created_date")
    return {k: t[k] for k in keep}

# ---------- friends ----------
def test_a_friend_is_made_listed_edited_and_named_once(client):
    sam = friend(client, "Sam", match="sam@upi", opening="12.50")
    assert sam["opening"] == "12.50" and sam["match"] == "sam@upi" and sam["archived"] is False and len(sam["id"]) == 32
    assert client.post("/friends", json={"name": " sam "}).status_code == 400
    ria = friend(client, "Ria")
    assert client.put(f"/friends/{ria['id']}", json={"name": "SAM"}).status_code == 400
    assert client.put(f"/friends/{sam['id']}", json={"name": "SAM", "archived": True}).json()["archived"] is True
    assert [x["name"] for x in client.get("/friends").json()] == ["SAM", "Ria"]
    assert client.put(f"/friends/{sam['id']}", json={"name": None}).status_code == 422
    assert client.put("/friends/nobody", json={"name": "x"}).status_code == 404
    for body in ({"name": ""}, {"name": "x" * 61}, {"name": "A", "opening": "1000000000"}, {"name": "A", "color": 13}):
        assert client.post("/friends", json=body).status_code == 422

def test_a_used_friend_is_archived_not_deleted(client):
    a = account(client)
    quiet, busy, lent, owes = friend(client, "Quiet"), friend(client, "Busy"), friend(client, "Lent"), friend(client, "Owes", opening="5.00")
    shared(client, "30.00", {busy["id"]: 1000})
    lend(client, a, lent)
    r = client.delete(f"/friends/{busy['id']}")
    assert r.status_code == 409 and "Archive" in r.json()["detail"]["message"] and r.json()["detail"]["usage"]["transactions"] == 1
    assert client.delete(f"/friends/{lent['id']}").status_code == 409
    assert client.delete(f"/friends/{owes['id']}").status_code == 409   # an opening balance is in use too
    assert client.delete(f"/friends/{quiet['id']}").status_code == 200
    assert client.delete(f"/friends/{quiet['id']}").status_code == 404
    assert len(client.get("/friends").json()) == 3

# ---------- every row of the table in plan.md ----------
def test_groceries_are_spending_from_an_account(client):
    a = account(client)
    expense(client, amount="40.00", account_id=a["id"])
    assert totals(client) == (4000, 0) and account_balance(client, a) == 10000 - 4000

def test_salary_is_income_into_an_account(client):
    a = account(client)
    expense(client, name="Employer", category="Salary", amount="2000.00", type="income", account_id=a["id"])
    assert totals(client) == (0, 200000) and account_balance(client, a) == 10000 + 200000

def test_a_card_payment_or_withdrawal_is_neither(client):
    a, b = account(client, "A"), account(client, "B")
    transfer(client, a, b, "30.00")
    assert totals(client) == (0, 0) and (account_balance(client, a), account_balance(client, b)) == (7000, 13000)

def test_a_group_dinner_is_the_own_share_of_spending_and_the_rest_is_owed(client):
    # 3,000 paid, own share 750: 750 spending, the account falls by 3,000, friends owe 2,250
    a = account(client, balance="5000.00")
    p, q, r = friend(client, "P"), friend(client, "Q"), friend(client, "R")
    t = expense(client, name="Dinner", amount="750.00", account_id=a["id"], friend_shares={p["id"]: 75000, q["id"]: 75000, r["id"]: 75000})
    assert t["amount"] == "750.00" and t["friend_shares"] == {p["id"]: 75000, q["id"]: 75000, r["id"]: 75000}
    assert totals(client) == (75000, 0)
    assert account_balance(client, a) == 500000 - 300000
    assert [friend_balance(client, x) for x in (p, q, r)] == [75000] * 3 and sum(friend_balance(client, x) for x in (p, q, r)) == 225000
    # The ledger carries both new columns, after the ones before them
    body = client.get("/ledger").json()
    row = body["rows"][0]
    assert body["columns"][-2:] == ["friend_shares", "paid_by_friend"] and row[body["columns"].index("friend_shares")] == t["friend_shares"] and len(row) == len(body["columns"]) - 1
    assert client.get("/summary/monthly").json()["months"][0]["categories"]["Groceries"]["total"] == 75000

def test_a_friend_paying_back_is_neither_income_nor_spending(client):
    a = account(client, balance="0.00")
    f = friend(client)
    shared(client, "300.00", {f["id"]: 20000}, account_id=a["id"])
    spent, earned = totals(client)
    m = repay(client, f, a, "200.00")
    assert totals(client) == (spent, earned) == (10000, 0)
    assert friend_balance(client, f) == 0 and account_balance(client, a) == -30000 + 20000
    assert client.get("/transactions").json()[0]["type"] == "expense" and len(client.get("/transactions").json()) == 1
    assert m["from_friend"] == f["id"] and m["to_account"] == a["id"] and m["from_account"] is None

def test_lending_to_a_friend_is_neither_and_makes_them_owe(client):
    a = account(client)
    f = friend(client)
    lend(client, a, f, "50.00")
    assert totals(client) == (0, 0) and friend_balance(client, f) == 5000 and account_balance(client, a) == 5000

def test_a_friend_paying_for_the_user_is_their_share_of_spending_and_owed_to_them(client):
    a = account(client)
    f = friend(client)
    t = expense(client, name="Taxi", amount="12.50", paid_by_friend=f["id"])
    assert t["paid_by_friend"] == f["id"] and t["account_id"] is None
    assert totals(client) == (1250, 0) and friend_balance(client, f) == -1250
    assert account_balance(client, a) == 10000
    # Paying them back: the balance returns to zero, and it is no spending
    lend(client, a, f, "12.50")
    assert friend_balance(client, f) == 0 and totals(client) == (1250, 0) and account_balance(client, a) == 10000 - 1250

def test_an_own_share_of_zero_is_a_cost_entirely_for_others(client):
    a = account(client)
    f = friend(client)
    t = client.post("/transactions", json={"name": "Gift", "category": "Gifts", "amount": "0", "date": TODAY, "account_id": a["id"], "friend_shares": {f["id"]: 4500}})
    assert t.status_code == 200 and t.json()["amount"] == "0.00"
    assert totals(client) == (0, 0) and friend_balance(client, f) == 4500 and account_balance(client, a) == 10000 - 4500
    # Zero with nothing for friends is still refused, on create and on update
    for body in ({"amount": "0"}, {"amount": "0", "friend_shares": {}}, {"amount": "-1", "friend_shares": {f["id"]: 100}}):
        assert client.post("/transactions", json={"name": "x", "category": "Food", "date": TODAY, **body}).status_code in (400, 422), body
    other = expense(client)
    assert client.put(f"/transactions/{other['id']}", json={"amount": "0"}).status_code == 400
    # Taking the friends off an entry whose share is zero is refused too
    assert client.put(f"/transactions/{t.json()['id']}", json={"friend_shares": None}).status_code == 400
    assert client.put(f"/transactions/{t.json()['id']}", json={"amount": "3.00"}).json()["amount"] == "3.00"

def test_uneven_cents_add_up_exactly(client):
    # 100.00 among the user and three friends: 25.00 each; 100.01 gives the spare cent to the user
    a = account(client, balance="0.00")
    f = [friend(client, n) for n in "ABC"]
    t = shared(client, "100.01", {x["id"]: 2500 for x in f}, account_id=a["id"])
    assert t["amount"] == "25.01" and totals(client) == (2501, 0)
    assert sum(friend_balance(client, x) for x in f) == 7500 and account_balance(client, a) == -10001
    assert cents(t["amount"]) + sum(t["friend_shares"].values()) == 10001
    # Cent-fractions: three parts of 33.34 / 33.33 / 33.33
    u = shared(client, "100.00", {f[0]["id"]: 3333, f[1]["id"]: 3333})
    assert u["amount"] == "33.34"

def test_a_household_of_several_splits_only_the_own_share(couple):
    client, alex, ana = couple
    f = friend(client)
    # 90.00 paid by Alex, 30.00 owed by the friend: the household's 60.00 is split between the two of them
    t = shared(client, "90.00", {f["id"]: 3000}, paid_by=alex)
    assert t["amount"] == "60.00" and t["shares"] == {str(alex): 3000, str(ana): 3000}
    odd = shared(client, "100.00", {f["id"]: 3333}, paid_by=alex)
    assert odd["amount"] == "66.67" and odd["shares"] == {str(alex): 3334, str(ana): 3333}
    months = client.get("/summary/monthly").json()["months"][0]
    assert months["expense"] == 6000 + 6667 and months["people"][str(alex)]["expense"] == 3000 + 3334 and months["people"][str(ana)]["expense"] == 3000 + 3333
    assert friend_balance(client, f) == 3000 + 3333
    # An own share of zero among several people: nothing to split
    z = client.post("/transactions", json={"name": "Gift", "category": "Gifts", "amount": "0", "date": TODAY, "friend_shares": {f["id"]: 500}}).json()
    assert z["amount"] == "0.00" and sum((z["shares"] or {}).values()) == 0

# ---------- what a transaction may hold ----------
@pytest.mark.parametrize("body", [
    {"friend_shares": {"nobody": 100}}, {"friend_shares": {"F": 0}}, {"friend_shares": {"F": -5}}, {"friend_shares": {"F": 1.5}},
    {"friend_shares": {"F": 100}, "type": "income"}, {"paid_by_friend": "nobody"}, {"paid_by_friend": "F", "type": "income"},
    {"paid_by_friend": "F", "friend_shares": {"F": 100}}, {"paid_by_friend": "F", "account_id": "A"}, {"paid_by_friend": "F", "amount": "0"},
    {"friend_shares": {"F": 10 ** 10}},
])
def test_friend_fields_are_checked(client, body):
    a, f = account(client), friend(client)
    swap = lambda v: f["id"] if v == "F" else a["id"] if v == "A" else v
    body = {k: ({swap(x): y for x, y in v.items()} if isinstance(v, dict) else swap(v)) for k, v in body.items()}
    r = client.post("/transactions", json={"name": "x", "category": "Food", "amount": "10", "date": TODAY, **body})
    assert r.status_code in (400, 422), r.text

def test_friends_are_not_for_split_receipts_or_a_third_type(client):
    f = friend(client)
    part = {"name": "x", "category": "Food", "amount": "5", "date": TODAY}
    assert client.post("/transactions/group", json=[part, {**part, "friend_shares": {f["id"]: 100}}]).status_code == 400
    assert client.post("/transactions/group", json=[part, {**part, "paid_by_friend": f["id"]}]).status_code == 400
    group = client.post("/transactions/group", json=[part, part]).json()
    assert client.put(f"/transactions/{group[0]['id']}", json={"friend_shares": {f["id"]: 100}}).status_code == 400

def test_update_keeps_and_changes_the_friend_fields(client):
    f, g = friend(client, "F"), friend(client, "G")
    t = shared(client, "30.00", {f["id"]: 1000})
    renamed = client.put(f"/transactions/{t['id']}", json={"name": "New"}).json()
    assert renamed["friend_shares"] == {f["id"]: 1000} and renamed["amount"] == "20.00"
    moved = client.put(f"/transactions/{t['id']}", json={"friend_shares": {g["id"]: 500}, "amount": "25.00"}).json()
    assert moved["friend_shares"] == {g["id"]: 500}
    assert (friend_balance(client, f), friend_balance(client, g)) == (0, 500)
    cleared = client.put(f"/transactions/{t['id']}", json={"friend_shares": None}).json()
    assert cleared["friend_shares"] is None and friend_balance(client, g) == 0
    # Paid by a friend, then by nobody
    paid = client.put(f"/transactions/{t['id']}", json={"paid_by_friend": f["id"]}).json()
    assert paid["paid_by_friend"] == f["id"] and friend_balance(client, f) == -2500
    assert client.put(f"/transactions/{t['id']}", json={"paid_by_friend": None}).json()["paid_by_friend"] is None
    # Income can't take them on
    assert client.put(f"/transactions/{t['id']}", json={"type": "income", "friend_shares": {f["id"]: 5}}).status_code == 400

def test_bulk_changes_keep_the_friend_fields_and_a_friend_paid_cost_cannot_go_to_an_account(client):
    a, f = account(client), friend(client)
    t = shared(client, "30.00", {f["id"]: 1000})
    paid = expense(client, name="Taxi", paid_by_friend=f["id"])
    r = client.post("/transactions/bulk", json={"ids": [t["id"], paid["id"]], "action": "update", "category": "Travel"})
    assert r.status_code == 200
    rows = {x["id"]: x for x in client.get("/transactions").json()}
    assert rows[t["id"]]["friend_shares"] == {f["id"]: 1000} and rows[paid["id"]]["paid_by_friend"] == f["id"] and rows[t["id"]]["category"] == "Travel"
    r = client.post("/transactions/bulk", json={"ids": [paid["id"]], "action": "update", "account_id": a["id"], "set_account": True})
    assert r.status_code == 400
    assert client.get(f"/transactions/id/{paid['id']}").json()[0]["account_id"] is None
    # A shared cost can move to an account: its parts stay
    assert client.post("/transactions/bulk", json={"ids": [t["id"]], "action": "update", "account_id": a["id"], "set_account": True}).status_code == 200
    assert account_balance(client, a) == 10000 - 3000

def test_an_unknown_friend_is_refused_everywhere_and_a_restore_does_not_lose_the_debt(client):
    f = friend(client)
    t = shared(client, "30.00", {f["id"]: 1000})
    body = restore_body(t)
    client.delete(f"/transactions/{t['id']}")
    # The friend is archived, not gone: Undo works. With a friend who does not exist it is refused, not restored without them
    gone = {**body, "friend_shares": {"0" * 32: 1000}}
    assert client.post("/transactions/restore", json=[gone]).status_code == 400
    assert client.get(f"/transactions/id/{t['id']}").json() == []
    assert client.post("/transactions/restore", json=[body]).status_code == 200
    assert friend_balance(client, f) == 1000
    assert client.post("/transfers", json={"date": TODAY, "amount": "1", "from_friend": "nope", "to_account": None}).status_code == 400
    assert client.post("/transfers", json={"date": TODAY, "amount": "1", "from_friend": "nope", "to_account": account(client)["id"]}).status_code == 400

# ---------- transfers with friends ----------
@pytest.mark.parametrize("sides", [
    {}, {"to_friend": "F", "from_friend": "F"}, {"from_account": "A", "from_friend": "F", "to_account": "B"},
    {"from_account": "A", "to_account": "B", "to_friend": "F"}, {"from_account": "A"}, {"from_friend": "F", "to_friend": "F2"},
])
def test_the_sides_of_a_transfer_with_a_friend_are_checked(client, sides):
    a, b, f, f2 = account(client, "A"), account(client, "B"), friend(client, "F"), friend(client, "F2")
    ids = {"A": a["id"], "B": b["id"], "F": f["id"], "F2": f2["id"]}
    body = {"date": TODAY, "amount": "5", **{k: ids[v] for k, v in sides.items()}}
    assert client.post("/transfers", json=body).status_code in (400, 422)

def test_a_transfer_may_swap_an_account_for_a_friend_and_back(client):
    a, b, f = account(client, "A"), account(client, "B"), friend(client)
    m = transfer(client, a, b, "5.00")
    r = client.put(f"/transfers/{m['id']}", json={"to_account": None, "to_friend": f["id"]})
    assert r.status_code == 200 and r.json()["to_friend"] == f["id"] and r.json()["to_account"] is None
    assert client.put(f"/transfers/{m['id']}", json={"to_account": b["id"]}).status_code == 422   # both an account and a friend
    assert client.put(f"/transfers/{m['id']}", json={"to_account": b["id"], "to_friend": None}).status_code == 200
    # A household without accounts can still record a repayment
    n = repay(client, f, None, "3.00")
    assert n["to_account"] is None and friend_balance(client, f) == -300

def test_an_account_in_use_by_a_friend_transfer_moves_with_it(client):
    a, b, f = account(client, "A"), account(client, "B"), friend(client)
    m = lend(client, a, f, "7.00")
    assert client.get(f"/accounts/{a['id']}/usage").json()["transfers"] == 1
    assert client.delete(f"/accounts/{a['id']}?move_to={b['id']}").status_code == 200
    assert client.get("/transfers").json()[0]["from_account"] == b["id"] and friend_balance(client, f) == 700

# ---------- settlements ----------
def dinner(client, f, paid="100.00", theirs=5000, **kw):
    return shared(client, paid, {f["id"]: theirs}, **kw)

def test_a_repayment_can_be_linked_in_part_in_full_and_to_several(client):
    a, f = account(client), friend(client)
    d1, d2 = dinner(client, f), dinner(client, f, "60.00", 3000, name="Lunch")
    m = repay(client, f, a, "70.00")
    r = links(client, m, [(d1, 5000), (d2, 2000)])
    assert r.status_code == 200 and [(x["cents"], x["friend_id"], x["transfer_id"]) for x in r.json()] == [(5000, f["id"], m["id"]), (2000, f["id"], m["id"])]
    assert sorted(x["cents"] for x in client.get("/settlements").json()) == [2000, 5000]
    # Another repayment settles the rest of the lunch; the balance never depended on the links
    before = friend_balance(client, f)
    m2 = repay(client, f, a, "10.00")
    assert links(client, m2, [(d2, 1000)]).status_code == 200 and friend_balance(client, f) == before - 1000
    # Replacing is all or nothing: a bad set leaves the old one as it was
    assert links(client, m, [(d1, 5000), (d2, 2000), (d2, 1)]).status_code == 400
    assert sorted(x["cents"] for x in client.get("/settlements").json()) == [1000, 2000, 5000]
    assert links(client, m, []).status_code == 200 and sorted(x["cents"] for x in client.get("/settlements").json()) == [1000]
    # Unlinked, overpaid: it still changes the balance
    repay(client, f, a, "500.00")
    assert friend_balance(client, f) == 5000 + 3000 - 7000 - 1000 - 50000

def test_every_limit_of_a_settlement(client):
    a, f, g = account(client), friend(client, "F"), friend(client, "G")
    d = dinner(client, f)
    m = repay(client, f, a, "40.00")
    # More than the repayment, more than their part, a part for a friend who owes nothing, nothing at all
    assert links(client, m, [(d, 4001)]).status_code == 400
    assert links(client, repay(client, f, a, "90.00"), [(d, 5001)]).status_code == 400
    assert links(client, repay(client, g, a, "90.00"), [(d, 100)]).status_code == 400
    assert links(client, m, [(d, 0)]).status_code == 400 and links(client, m, [(d, -1)]).status_code == 400
    assert links(client, m, [(d, 100), (d, 100)]).status_code == 400
    assert links(client, m, [({"id": "0" * 32}, 100)]).status_code == 404
    assert client.put("/transfers/nope/settlements", json={"links": []}).status_code == 404
    # Together two repayments cannot settle more than the part
    assert links(client, m, [(d, 4000)]).status_code == 200
    m2 = repay(client, f, a, "40.00")
    assert links(client, m2, [(d, 1001)]).status_code == 400 and links(client, m2, [(d, 1000)]).status_code == 200
    # A transfer between accounts has nothing to settle
    plain = transfer(client, a, account(client, "B"))
    assert links(client, plain, []).status_code == 400
    assert client.get("/settlements").json() and len(client.get("/settlements").json()) == 2

def test_the_direction_must_fit(client):
    a, f = account(client), friend(client)
    owed = dinner(client, f)
    paid = expense(client, name="Taxi", amount="20.00", paid_by_friend=f["id"])
    back, out = repay(client, f, a, "50.00"), lend(client, a, f, "20.00")
    # Money from the friend settles what they owe; money to them settles what they paid
    assert links(client, back, [(paid, 100)]).status_code == 400
    assert links(client, out, [(owed, 100)]).status_code == 400
    assert links(client, out, [(paid, 2000)]).status_code == 200 and links(client, back, [(owed, 5000)]).status_code == 200
    assert links(client, out, [(paid, 2000), (expense(client), 1)]).status_code == 400   # an expense that is not theirs
    assert friend_balance(client, f) == 5000 - 2000 + 2000 - 5000

def test_a_change_that_breaks_a_link_is_refused_and_says_which(client):
    a, f = account(client), friend(client)
    d = dinner(client, f)
    m = repay(client, f, a, "50.00")
    links(client, m, [(d, 4000)])
    for change in ({"friend_shares": {f["id"]: 3999}, "amount": "51.00"}, {"friend_shares": None}, {"paid_by_friend": f["id"], "friend_shares": None, "account_id": None}):
        r = client.put(f"/transactions/{d['id']}", json=change)
        assert r.status_code == 409, (change, r.text)
        assert "Change those links first" in r.json()["detail"]["message"] and r.json()["detail"]["links"], r.text
    # Nothing was saved
    assert client.get(f"/transactions/id/{d['id']}").json()[0]["friend_shares"] == {f["id"]: 5000}
    # A change that still fits goes through, and so does an own-share edit
    assert client.put(f"/transactions/{d['id']}", json={"friend_shares": {f["id"]: 4000}, "amount": "60.00"}).status_code == 200
    assert client.put(f"/transactions/{d['id']}", json={"name": "Renamed"}).status_code == 200
    # The repayment: smaller than what it covers, another friend, the other direction
    for change in ({"amount": "39.99"}, {"from_friend": friend(client, "Z")["id"]}, {"from_friend": None, "to_friend": f["id"], "to_account": None, "from_account": a["id"]}):
        r = client.put(f"/transfers/{m['id']}", json=change)
        assert r.status_code == 409, (change, r.text)
        assert "Change those links first" in r.json()["detail"]["message"]
    assert client.get("/transfers").json()[0]["amount"] == "50.00"
    assert client.put(f"/transfers/{m['id']}", json={"amount": "40.00", "note": "ok"}).status_code == 200
    # With the links cleared, the same change is allowed
    links(client, m, [])
    assert client.put(f"/transfers/{m['id']}", json={"amount": "1.00"}).status_code == 200
    assert client.put(f"/transactions/{d['id']}", json={"friend_shares": None}).status_code == 200

def test_only_settlements_whose_both_sides_exist_count(client):
    a, f = account(client), friend(client)
    d = dinner(client, f)
    m = repay(client, f, a, "50.00")
    links(client, m, [(d, 5000)])
    # Deleted expense: the link is out of force, so the repayment can shrink and the list is empty
    client.delete(f"/transactions/{d['id']}")
    assert client.get("/settlements").json() == []
    assert client.put(f"/transfers/{m['id']}", json={"amount": "1.00"}).status_code == 200
    # It is back after Undo, but no longer fits: the link is dropped, the balance is not touched
    assert client.post("/transactions/restore", json=[restore_body(d)]).status_code == 200
    assert client.get("/settlements").json() == [] and friend_balance(client, f) == 5000 - 100

def test_delete_and_undo_of_an_expense_and_a_repayment_keep_the_links(client):
    a, f = account(client), friend(client)
    d = dinner(client, f, account_id=a["id"])
    m = repay(client, f, a, "50.00")
    links(client, m, [(d, 3000)])
    before = (friend_balance(client, f), account_balance(client, a), totals(client))
    # The expense: links out of force while it is gone, in force again with Undo
    client.delete(f"/transactions/{d['id']}")
    assert client.get("/settlements").json() == [] and friend_balance(client, f) == -5000
    assert client.post("/transactions/restore", json=[restore_body(d)]).json()[0]["id"] == d["id"]
    assert [x["cents"] for x in client.get("/settlements").json()] == [3000]
    assert (friend_balance(client, f), account_balance(client, a), totals(client)) == before
    # The repayment too, with its own id
    gone = client.delete(f"/transfers/{m['id']}")
    assert gone.status_code == 200 and client.get("/settlements").json() == []
    back = client.post("/transfers/restore", json=[{k: m[k] for k in ("id", "date", "amount", "from_account", "to_account", "from_friend", "to_friend", "note", "created_by", "created_date")}])
    assert back.status_code == 200 and back.json()[0]["from_friend"] == f["id"]
    assert [x["cents"] for x in client.get("/settlements").json()] == [3000] and (friend_balance(client, f), account_balance(client, a), totals(client)) == before

def test_links_of_missing_entries_are_removed_30_days_later_and_not_before(client):
    from api.models.friends import Settlement
    a, f = account(client), friend(client)
    d = dinner(client, f)
    m = repay(client, f, a, "50.00")
    links(client, m, [(d, 3000)])
    today = date.fromisoformat(TODAY)
    def sweep(day):
        with Session(database.engine) as db:
            entries.sweep(db, day)
            return len(db.exec(select(Settlement)).all())
    client.delete(f"/transactions/{d['id']}")
    assert sweep(today) == 1 and sweep(today + timedelta(days=29)) == 1
    # Back in time: the clock is forgotten
    client.post("/transactions/restore", json=[restore_body(d)])
    assert sweep(today + timedelta(days=30)) == 1
    client.delete(f"/transactions/{d['id']}")
    assert sweep(today + timedelta(days=40)) == 1 and sweep(today + timedelta(days=69)) == 1 and sweep(today + timedelta(days=70)) == 0

# ---------- an income that was a repayment ----------
def test_income_becomes_a_repayment_in_one_commit_and_undo_brings_it_back(client):
    a, f = account(client), friend(client)
    t = dinner(client, f, account_id=a["id"])
    inc = expense(client, name="Sam paid me", category="Salary", amount="50.00", type="income", account_id=a["id"], note="UPI")
    ref = client.post("/references", json={"target_kind": "transaction", "target_id": inc["id"], "value": "UPI 8841"}).json()
    other = expense(client, name="Other")
    link = client.post("/links", json={"a_kind": "transaction", "a_id": inc["id"], "b_kind": "transaction", "b_id": other["id"]}).json()
    before = (totals(client), account_balance(client, a))
    assert before[0][1] == 5000
    r = client.post(f"/transactions/{inc['id']}/repayment", json={"friend_id": f["id"]})
    assert r.status_code == 200, r.text
    made, moved = r.json()["transfer"], r.json()["moved"]
    assert (made["from_friend"], made["to_account"], made["amount"], made["date"]) == (f["id"], a["id"], "50.00", TODAY) and "Sam paid me" in made["note"]
    # No longer income, and the account holds the same
    assert totals(client)[1] == 0 and account_balance(client, a) == before[1] and friend_balance(client, f) == 5000 - 5000
    assert client.get(f"/transactions/id/{inc['id']}").json() == []
    # Its details moved with it
    extras = client.get("/entries/extras").json()
    assert [(x[1], x[2]) for x in extras["refs"]] == [("transfer", made["id"])] and extras["refs"][0][0] == ref["id"]
    assert [x[:5] for x in extras["links"]] == [[link["id"], "transfer", made["id"], "transaction", other["id"].replace("-", "")]]
    assert extras["links"][0][0] == link["id"]
    # Undo: one call, the same id, details back, no repayment left
    u = client.post(f"/transfers/{made['id']}/to-income", json={"transaction": restore_body(inc), "moved": moved})
    assert u.status_code == 200 and u.json()[0]["id"] == inc["id"] and u.json()[0]["type"] == "income"
    assert client.get("/transfers").json() == [] and totals(client)[1] == 5000 and account_balance(client, a) == before[1]
    extras = client.get("/entries/extras").json()
    assert (extras["refs"][0][1], extras["refs"][0][2]) == ("transaction", inc["id"].replace("-", "")) and extras["links"][0][1:3] == ["transaction", inc["id"].replace("-", "")]
    assert client.post(f"/transfers/{made['id']}/to-income", json={"transaction": restore_body(inc)}).status_code == 404

def test_income_to_repayment_rules(client):
    f = friend(client)
    inc = expense(client, type="income", category="Salary")
    assert client.post(f"/transactions/{inc['id']}/repayment", json={"friend_id": "nope"}).status_code == 404
    assert client.post(f"/transactions/{expense(client)['id']}/repayment", json={"friend_id": f["id"]}).status_code == 400
    assert client.post(f"/transactions/{inc['id']}/repayment", json={"friend_id": f["id"], "account_id": "nope"}).status_code == 400
    assert client.post(f"/transactions/{'0' * 32}/repayment", json={"friend_id": f["id"]}).status_code == 404
    # No account on it: none on the repayment
    r = client.post(f"/transactions/{inc['id']}/repayment", json={"friend_id": f["id"]})
    assert r.status_code == 200 and r.json()["transfer"]["to_account"] is None and friend_balance(client, f) == -1000

# ---------- the encryption guard, keys, and the audit ----------
def test_the_new_paths_are_closed_to_keys_and_keys_cannot_set_the_new_fields(client):
    a, f = account(client), friend(client)
    t = shared(client, "30.00", {f["id"]: 1000})
    write = client.post("/api-keys", json={"name": "Write", "scope": "write"}).json()["key"]
    anon, h = TestClient(client.app), {"x-api-key": write}
    for method, path in (("GET", "/friends"), ("POST", "/friends"), ("PUT", f"/friends/{f['id']}"), ("DELETE", f"/friends/{f['id']}"), ("GET", "/settlements"),
                         ("PUT", f"/transfers/{'0' * 32}/settlements"), ("POST", f"/transactions/{t['id']}/repayment"), ("POST", f"/transfers/{'0' * 32}/to-income")):
        assert anon.request(method, path, json={}, headers=h).status_code == 403, (method, path)
    body = {"name": "x", "category": "Food", "amount": "1", "date": TODAY}
    assert anon.post("/transactions", json={**body, "friend_shares": {f["id"]: 100}}, headers=h).status_code == 403
    assert anon.post("/transactions", json={**body, "paid_by_friend": f["id"]}, headers=h).status_code == 403
    assert anon.put(f"/transactions/{t['id']}", json={"friend_shares": {f["id"]: 5}}, headers=h).status_code == 403
    assert anon.put(f"/transactions/{t['id']}", json={"friend_shares": None}, headers=h).status_code == 200   # an echo of nothing is not a change request
    # What a key does as before still works, on a shared cost too, and it reads the ledger
    assert anon.post("/transactions", json=body, headers=h).status_code == 200
    assert anon.put(f"/transactions/{t['id']}", json={"name": "Renamed"}, headers=h).json()["friend_shares"] == {f["id"]: 1000}
    assert anon.get("/ledger", headers=h).status_code == 200

@pytest.mark.parametrize("what", ["friend", "shared", "paid", "loan", "repayment-link"])
def test_encryption_is_refused_while_friends_are_in_use(make_client, tmp_path, what):
    pytest.importorskip("argon2")
    pytest.importorskip("cryptography")
    from tests.test_vault import plain_household, PASS
    client = make_client()
    alex, ana = plain_household(client)
    f = friend(client)
    if what == "shared":
        shared(client, "30.00", {f["id"]: 1000})
    if what == "paid":
        expense(client, paid_by_friend=f["id"])
    if what in ("loan", "repayment-link"):
        a = account(client)
        m = repay(client, f, a)
    if what == "repayment-link":
        d = dinner(client, f)
        links(client, m, [(d, 1000)])
    if what != "friend":
        client.delete(f"/friends/{f['id']}")   # refused while in use: the friend stays, and so does the reason
    assert client.post("/login", json={"person_id": alex, "password": PASS}).status_code == 200
    before = digest()
    r = start_encrypting(client, alex, PASS)
    assert r.status_code == 409 and "can’t be turned on" in r.json()["detail"] and "friend" in r.json()["detail"], r.text
    assert digest() == before and sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == ["wally.db"]

def test_hidden_rows_do_not_block_encryption_and_the_paths_answer_409_once_encrypted(make_client):
    pytest.importorskip("argon2")
    pytest.importorskip("cryptography")
    from tests.test_vault import plain_household, PASS, turn_on
    from api.services import conversion
    client = make_client()
    alex, ana = plain_household(client)
    f = friend(client)
    d = dinner(client, f)
    m = repay(client, f, account(client))
    links(client, m, [(d, 1000)])
    client.delete(f"/transactions/{d['id']}")
    client.delete(f"/transfers/{m['id']}")
    # Only what is visible counts; the friend itself is still there
    assert [r for r in conversion.encryption_blockers() if "link" in r or "repayment" in r or "shared" in r] == []
    assert [r for r in conversion.encryption_blockers() if "friend" in r] == ["1 friend would be lost"]
    assert client.put(f"/friends/{f['id']}", json={"archived": True}).status_code == 200
    assert client.post("/login", json={"person_id": alex, "password": PASS}).status_code == 200
    # Gone and with no row left: it turns on, and the new paths are then answered by the browser
    from sqlmodel import delete
    from api.models.accounts import Account
    from api.models.friends import Friend, Settlement
    with Session(database.engine) as db:
        db.exec(delete(Friend)); db.exec(delete(Account)); db.exec(delete(Settlement)); db.commit()
    turn_on(client, alex, PASS)
    for method, path in (("GET", "/friends"), ("POST", "/friends"), ("GET", "/settlements"), ("PUT", "/transfers/x/settlements"), ("POST", "/transactions/x/repayment")):
        r = client.request(method, path, json={} if method != "GET" else None)
        assert r.status_code == 409 and "encrypted" in r.json()["detail"], (method, path, r.status_code)

def test_friends_make_a_backup_a_plain_one():
    from api.services import backups
    assert "friend" in backups.PLAIN_TABLES and "settlement" in backups.PLAIN_TABLES

def test_a_stage_two_database_opens_with_every_row_and_the_new_columns_are_empty(make_client, tmp_path):
    import sqlite3
    c = make_client()
    a, f = account(c), friend(c)
    t = expense(c, account_id=a["id"])
    c.__exit__(None, None, None)
    database.engine.dispose()
    # Take the new columns and tables away, as a stage 2 database has them
    con = sqlite3.connect(database.DB_PATH)
    con.execute('DROP INDEX IF EXISTS ix_transaction_paid_by_friend')
    con.execute('ALTER TABLE "transaction" DROP COLUMN friend_shares')
    con.execute('ALTER TABLE "transaction" DROP COLUMN paid_by_friend')
    con.execute("DROP TABLE friend")
    con.execute("DROP TABLE settlement")
    con.commit()
    count = con.execute('SELECT COUNT(*) FROM "transaction"').fetchone()[0]
    con.close()
    database.configure(tmp_path)
    from api.main import app
    with TestClient(app) as again:
        rows = again.get("/transactions").json()
        assert len(rows) == count == 1 and rows[0]["id"] == t["id"] and rows[0]["friend_shares"] is None and rows[0]["paid_by_friend"] is None
        assert again.get("/friends").json() == [] and again.get("/accounts").json()[0]["id"] == a["id"]
        assert again.get("/ledger").json()["rows"][0][-1] == a["id"]

# ---------- the audit ----------
def test_audit_of_every_use_of_the_transaction_amount():
    """Every file in api/ and web/js/ that reads a transaction's amount, and what it must mean there. A file not on this list
    that starts reading the amount fails here, so a new place is decided on rather than forgotten.

    OWN SHARE (what the household spent: right as it is)
      api/routers/money.py (summary/monthly), api/routers/transactions.py (search min/max, ledger, update checks),
      api/services/ledger.py (shares of the household), api/routers/data.py (import matching: a bank row is what was paid, see PAID)
      web: core.js totals/amt/byCat/byTag/daily/rankAll, budget.js, limit.js, pages/budget.js, pages/review.js, pages/review/pdf.js,
      pages/dashboard/*, pages/recurring.js, cmd.js, pages/transactions/query.js (sorting and the min and max filters)
    PAID (what left an account, and what the app says was paid)
      api/routers/statements.py (a statement row is what the account paid; the commit stores the own share = row amount less friends' parts)
      api/services/friends.py paid_cents (payee suggestions in api/routers/transactions.py use it)
      web: accounts.js balance, history, moveEffect; friends.js (balances); add.js (the amount field is the amount paid; the duplicate
      check compares it); pages/transactions/list.js and panel.js ("of X paid"); details.js (link search shows what was paid); settings/import.js (CSV paid column);
      pages/transactions/actions.js (CSV)
    """
    # statements/ and ai/ belong to other stages: a parser reads a bank's amounts, not Wally's transactions
    other = ("services/statements/", "services/ai/")
    allowed_api = {"routers/money.py", "routers/transactions.py", "routers/data.py", "routers/recurring_transactions.py", "routers/people.py", "routers/friends.py",
                   "routers/accounts.py", "services/ledger.py", "services/friends.py", "services/engine.py", "services/entries.py", "services/sealed_view.py", "demo.py",
                   "models/transactions.py", "models/recurring_transactions.py", "models/friends.py", "models/accounts.py", "routers/vault.py", "services/vault.py", "routers/budgets.py", "routers/statements.py", "routers/mcp.py"}
    found = set()
    for path in (ROOT / "api").rglob("*.py"):
        name = path.relative_to(ROOT / "api").as_posix()
        if not name.startswith(other) and re.search(r"\.amount\b|\[\"amount\"\]|Transaction\.amount", path.read_text(encoding="utf-8")):
            found.add(name)
    assert found <= allowed_api, sorted(found - allowed_api)
    # What must use paid, and does
    assert "paid_cents" in (ROOT / "api/routers/transactions.py").read_text(encoding="utf-8")
    web = (ROOT / "web/js/accounts.js").read_text(encoding="utf-8")
    assert "paidc" in web and not re.search(r"x\.ac\b", web), "an account's balance must read what was paid, not x.ac"
    assert "paidc" in (ROOT / "web/js/pages/transactions/panel.js").read_text(encoding="utf-8")

# ---------- review round 1 ----------
def test_undo_drops_only_the_links_that_no_longer_fit(client):
    a, f = account(client), friend(client)
    d1, d2 = dinner(client, f, name="One"), dinner(client, f, name="Two")
    m = repay(client, f, a, "50.00")
    assert links(client, m, [(d1, 3000), (d2, 2000)]).status_code == 200
    client.delete(f"/transactions/{d1['id']}")
    # While d1 is gone its link is out of force, so the repayment can be made smaller
    assert client.put(f"/transfers/{m['id']}", json={"amount": "30.00"}).status_code == 200
    client.post("/transactions/restore", json=[restore_body(d1)])
    kept = client.get("/settlements").json()
    # d2's link of 20.00 stays (it was never gone); d1's 30.00 no longer fits and is the only one dropped
    assert [(x["transaction_id"], x["cents"]) for x in kept] == [(d2["id"].replace("-", ""), 2000)]

def test_undo_keeps_every_link_that_still_fits(client):
    a, f = account(client), friend(client)
    d1, d2 = dinner(client, f, name="One"), dinner(client, f, name="Two")
    m = repay(client, f, a, "50.00")
    links(client, m, [(d1, 3000), (d2, 2000)])
    client.delete(f"/transactions/{d1['id']}")
    client.post("/transactions/restore", json=[restore_body(d1)])
    assert sorted(x["cents"] for x in client.get("/settlements").json()) == [2000, 3000]

def test_a_plain_edit_reads_no_ledger_rows_for_links(client):
    """F3: with no link on the expense, an edit must not load every transaction and transfer"""
    from sqlalchemy import event
    f = friend(client)
    t = dinner(client, f)
    for i in range(30):
        expense(client, name=f"Filler {i}")
    seen = []
    def spy(conn, cursor, statement, *a):
        seen.append(statement)
    event.listen(database.engine, "before_cursor_execute", spy)
    try:
        assert client.put(f"/transactions/{t['id']}", json={"name": "Renamed"}).status_code == 200
    finally:
        event.remove(database.engine, "before_cursor_execute", spy)
    flat = [" ".join(x.split()).upper() for x in seen]
    whole = [x for x in flat if re.search(r'FROM "?(TRANSACTION|TRANSFER)"?( ORDER BY .*)?$', x)]
    assert whole == [], whole

def test_a_key_cannot_restore_friend_fields_and_may_echo_empty_ones(client):
    f = friend(client)
    t = shared(client, "30.00", {f["id"]: 1000})
    write = client.post("/api-keys", json={"name": "Write", "scope": "write"}).json()["key"]
    anon, h = TestClient(client.app), {"x-api-key": write}
    client.delete(f"/transactions/{t['id']}")
    assert anon.post("/transactions/restore", json=[restore_body(t)], headers=h).status_code == 403
    assert client.get(f"/transactions/id/{t['id']}").json() == []
    plain = expense(client, name="Plain")
    echoed = anon.put(f"/transactions/{plain['id']}", json={"name": "Again", "friend_shares": None, "paid_by_friend": None}, headers=h)
    assert echoed.status_code == 200 and echoed.json()["friend_shares"] is None
    # No path lets a key set them: create, import, update and restore
    body = {"name": "x", "category": "Food", "amount": "1", "date": TODAY}
    assert anon.post("/transactions/import", json=[{**body, "friend_shares": {f["id"]: 100}}], headers=h).status_code == 403
    assert anon.put(f"/transactions/{plain['id']}", json={"paid_by_friend": f["id"]}, headers=h).status_code == 403

def test_a_rule_charge_and_income_cannot_carry_friends(client):
    f = friend(client)
    t = expense(client, name="Rule made")
    with Session(database.engine) as db:
        from api.models.transactions import Transaction
        from uuid import UUID
        row = db.get(Transaction, UUID(t["id"]))
        row.recurringID = "r1"
        db.add(row)
        db.commit()
    assert client.put(f"/transactions/{t['id']}", json={"friend_shares": {f["id"]: 100}}).status_code == 400
    plain = expense(client, name="Plain")
    assert client.put(f"/transactions/{plain['id']}", json={"type": "income", "friend_shares": {f["id"]: 100}}).status_code == 400

def test_a_bank_row_matches_what_was_paid_not_the_own_share(client):
    f = friend(client)
    shared(client, "100.00", {f["id"]: 7000}, name="Dinner out")
    row = {"date": TODAY, "name": "Dinner out", "type": "expense"}
    paid = client.post("/import/preview", json=[{**row, "amount": "100.00"}]).json()
    own = client.post("/import/preview", json=[{**row, "amount": "30.00"}]).json()
    assert paid["rows"][0]["status"] == "matched" and paid["rows"][0]["match"]["name"] == "Dinner out"
    # What the app's own CSV holds is the own share: re-importing an export must not double a shared cost
    assert own["rows"][0]["status"] == "matched" and own["rows"][0]["match"]["name"] == "Dinner out"

def test_a_delete_and_a_write_naming_the_friend_never_leave_a_debt_to_a_gone_friend(client):
    """Really concurrent: many rounds of a delete and a write sent at the same moment. Either the write wins (the delete is
    then refused as in use) or the delete wins (the write is refused as unknown): never a share for a friend who is gone."""
    from concurrent.futures import ThreadPoolExecutor
    for _ in range(15):
        f = friend(client, name=f"Race {_}")
        with ThreadPoolExecutor(2) as pool:
            d = pool.submit(lambda: client.delete(f"/friends/{f['id']}").status_code)
            w = pool.submit(lambda: client.post("/transactions", json={"name": "x", "category": "Food", "amount": "1", "date": TODAY, "friend_shares": {f["id"]: 100}}).status_code)
            codes = (d.result(10), w.result(10))
        assert codes in ((200, 400), (409, 200)), codes
    known = {x["id"] for x in client.get("/friends").json()}
    assert all(set(t["friend_shares"] or {}) <= known for t in client.get("/transactions").json())

def test_many_parallel_writes_all_answer_200_quickly(client):
    """The lock must not hold worker threads while it waits (that stalled the server at about 40 simultaneous writes)"""
    import time
    from concurrent.futures import ThreadPoolExecutor
    f = friend(client)
    t = shared(client, "30.00", {f["id"]: 1000})
    t0 = time.perf_counter()
    with ThreadPoolExecutor(45) as pool:
        codes = list(pool.map(lambda i: client.put(f"/transactions/{t['id']}", json={"note": f"n{i}"}).status_code, range(45)))
    took = time.perf_counter() - t0
    assert codes == [200] * 45, codes
    assert took < 10, took
    print(f"45 parallel writes: {took:.2f}s")
