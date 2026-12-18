"""Stage 2, entry details: references, longer notes, attachments, related links, the clean-up of what lost its
entry, the full backup, and the encryption guard.

Run with: pytest tests
"""
import io
import sqlite3
import struct
import zipfile
import zlib
from datetime import date, timedelta

import pytest
from sqlmodel import Session

from api import database
from api.models.details import Attachment
from api.services import entries
from tests.test_api import TODAY, expense, rule, made, make_client, client, couple, turn_on_signin  # noqa: F401 (the fixtures)
from tests.test_accounts import account, transfer, start_encrypting, digest

# ---------- small real files ----------
def png(width=3, height=2):
    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))
    rows = b"".join(b"\x00" + b"\x10\x20\x30" * width for _ in range(height))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")

# A JPEG header with a frame of 5 x 7 pixels: enough for what the server checks
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xc0\x00\x0b\x08\x00\x07\x00\x05\x01\x01\x11\x00\xff\xd9"
WEBP = b"RIFF\x1a\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00\x00\x00\x00\x00\x04\x00\x00\x02\x00\x00"
PDF = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"

def upload(client, entry, data, name="bill.png", kind="transaction", ctype="application/octet-stream", thumb=None):
    files = {"file": (name, data, ctype)}
    if thumb is not None:
        files["thumb"] = ("thumb.jpg", thumb, "image/jpeg")
    return client.post("/attachments", data={"target_kind": kind, "target_id": entry["id"]}, files=files)

def extras(client):
    return client.get("/entries/extras").json()

def two_accounts_and_transfer(client):
    a, b = account(client, "A"), account(client, "B")
    return transfer(client, a, b)

# ---------- references ----------
def test_an_entry_has_several_references_and_they_are_listed_once(client):
    t = expense(client)
    r1 = client.post("/references", json={"target_kind": "transaction", "target_id": t["id"], "value": "txn 8841-b", "label": "Bank"})
    r2 = client.post("/references", json={"target_kind": "transaction", "target_id": t["id"].replace("-", ""), "value": "318204557712", "label": "UPI"})
    assert r1.status_code == 200 and r2.status_code == 200, r1.text + r2.text
    assert r1.json()["value"] == "txn 8841-b" and r1.json()["also"] == []
    refs = extras(client)["refs"]
    assert sorted((r[3], r[4]) for r in refs) == [("318204557712", "UPI"), ("txn 8841-b", "Bank")]
    # Both forms of the id are the same entry
    assert {r[2] for r in refs} == {t["id"].replace("-", "")}
    # Written differently, it is the same reference
    again = client.post("/references", json={"target_kind": "transaction", "target_id": t["id"], "value": "TXN8841B"})
    assert again.status_code == 409
    assert client.delete(f"/references/{r1.json()['id']}").status_code == 200
    assert [r[3] for r in extras(client)["refs"]] == ["318204557712"]
    assert client.delete(f"/references/{r1.json()['id']}").status_code == 404

def test_a_reference_can_be_on_two_entries_and_the_second_says_so(client):
    t = expense(client)
    m = two_accounts_and_transfer(client)
    first = client.post("/references", json={"target_kind": "transaction", "target_id": t["id"], "value": "REF-77"}).json()
    second = client.post("/references", json={"target_kind": "transfer", "target_id": m["id"], "value": "ref 77"})
    assert second.status_code == 200
    assert second.json()["also"] == [["transaction", t["id"].replace("-", "")]] and first["also"] == []
    assert len(extras(client)["refs"]) == 2

@pytest.mark.parametrize("body", [
    {"value": ""}, {"value": "   "}, {"value": "---"}, {"value": "x" * 81}, {"value": "ok", "label": "y" * 31},
])
def test_bad_references_are_refused(client, body):
    t = expense(client)
    assert client.post("/references", json={"target_kind": "transaction", "target_id": t["id"], **body}).status_code == 400

def test_an_unknown_target_answers_404_and_a_wrong_kind_is_refused(client):
    t = expense(client)
    ghost = "00000000-0000-4000-8000-000000000000"
    assert client.post("/references", json={"target_kind": "transaction", "target_id": ghost, "value": "A1"}).status_code == 404
    assert client.post("/references", json={"target_kind": "transaction", "target_id": "not an id", "value": "A1"}).status_code == 404
    assert client.post("/references", json={"target_kind": "transfer", "target_id": t["id"], "value": "A1"}).status_code == 404
    assert client.post("/references", json={"target_kind": "account", "target_id": t["id"], "value": "A1"}).status_code == 422
    assert upload(client, {"id": ghost}, png()).status_code == 404
    assert upload(client, t, png(), kind="transfer").status_code == 404
    assert client.post("/links", json={"a_kind": "transaction", "a_id": t["id"], "b_kind": "transaction", "b_id": ghost}).status_code == 404

def test_search_finds_a_transaction_by_reference_and_by_wally_code(client):
    a, b = expense(client, name="Alpha"), expense(client, name="Beta")
    client.post("/references", json={"target_kind": "transaction", "target_id": a["id"], "value": "UPI/4471-90"})
    found = lambda text: [t["name"] for t in client.get("/transactions/search", params={"text": text}).json()]
    assert found("447190") == ["Alpha"] and found("upi/4471-90") == ["Alpha"]
    code = entries.wally_code(b["id"])
    assert code == "W-" + b["id"].replace("-", "")[:8].upper()
    assert found(code) == ["Beta"] and found(code.lower()) == ["Beta"]
    assert found("nothing like it") == []

# ---------- notes ----------
def test_a_note_keeps_its_line_breaks_and_shows_html_as_text(client):
    note = "First line\nSecond line\n\n<b>bold</b> <script>alert(1)</script>"
    t = expense(client, note=note)
    assert t["note"] == note
    row = client.get("/ledger").json()
    col = row["columns"].index("note")
    assert next(r for r in row["rows"] if r[0] == t["id"].replace("-", ""))[col] == note
    # Searching covers it
    assert [x["id"] for x in client.get("/transactions/search", params={"text": "second line"}).json()] == [t["id"]]

def test_a_note_can_have_5000_characters_and_no_more(client):
    ok = expense(client, note="a" * 5000)
    assert len(ok["note"]) == 5000
    body = {"name": "x", "category": "Food", "amount": "1", "date": TODAY, "note": "b" * 5001}
    assert client.post("/transactions", json=body).status_code == 400
    assert client.put(f"/transactions/{ok['id']}", json={"note": "b" * 5001}).status_code == 400
    assert client.put(f"/transactions/{ok['id']}", json={"note": "b" * 5000}).status_code == 200
    assert client.post("/transactions/restore", json=[{**body, "id": "11111111-1111-4111-8111-111111111111"}]).status_code == 400
    # A transfer, too
    a, b = account(client, "A"), account(client, "B")
    tr = {"date": TODAY, "amount": "5", "from_account": a["id"], "to_account": b["id"]}
    assert client.post("/transfers", json={**tr, "note": "c" * 5001}).status_code == 400
    made = client.post("/transfers", json={**tr, "note": "line\nbreak " + "c" * 4000})
    assert made.status_code == 200 and made.json()["note"].startswith("line\nbreak")
    assert client.put(f"/transfers/{made.json()['id']}", json={"note": "c" * 5001}).status_code == 400

# ---------- attachments ----------
@pytest.mark.parametrize("data,mime,name", [(png(), "image/png", "a.png"), (JPEG, "image/jpeg", "a.jpg"), (WEBP, "image/webp", "a.webp"), (PDF, "application/pdf", "bill.pdf")])
def test_each_allowed_type_is_stored_and_served_as_what_it_is(client, data, mime, name):
    t = expense(client)
    # The type the browser sent and the name are not trusted: a JPEG called .pdf is a JPEG
    r = upload(client, t, data, name="whatever.txt", ctype="text/plain")
    assert r.status_code == 200, r.text
    made = r.json()
    assert made["mime"] == mime and made["size"] == len(data)
    got = client.get(f"/attachments/{made['id']}")
    assert got.status_code == 200 and got.content == data
    assert got.headers["content-type"].split(";")[0] == mime
    assert got.headers["x-content-type-options"] == "nosniff"
    if mime == "application/pdf":
        assert "attachment" in got.headers["content-disposition"]
    # On disk under attachments/<first two characters>/<id>
    path = database.DATA_DIR / "attachments" / made["id"][:2] / made["id"]
    assert path.read_bytes() == data

def test_image_sizes_are_read_from_the_file(client):
    t = expense(client)
    sizes = {name: upload(client, t, data).json() for name, data in (("png", png(30, 20)), ("jpeg", JPEG), ("webp", WEBP), ("pdf", PDF))}
    assert [(sizes[k]["width"], sizes[k]["height"]) for k in ("png", "jpeg", "webp", "pdf")] == [(30, 20), (5, 7), (5, 3), (None, None)]

def test_a_thumbnail_is_kept_beside_a_photo_and_only_for_a_photo(client):
    t = expense(client)
    made = upload(client, t, png(), thumb=JPEG).json()
    assert made["thumb"] is True
    got = client.get(f"/attachments/{made['id']}/thumb")
    assert got.status_code == 200 and got.content == JPEG and got.headers["content-type"] == "image/jpeg"
    assert (database.DATA_DIR / "attachments" / made["id"][:2] / (made["id"] + ".thumb")).exists()
    assert upload(client, t, PDF, thumb=JPEG).status_code == 415
    assert upload(client, t, png(), thumb=b"<html>").status_code == 415
    plain = upload(client, t, png()).json()
    assert client.get(f"/attachments/{plain['id']}/thumb").status_code == 404
    assert [f[6] for f in extras(client)["files"]] == [True, False]

@pytest.mark.parametrize("data,name,ctype", [
    (b"<html><script>alert(1)</script></html>", "bill.png", "image/png"),
    (b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', "bill.svg", "image/svg+xml"),
    (b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>', "photo.jpg", "image/jpeg"),
    (b"", "empty.pdf", "application/pdf"),
    (b"MZ\x90\x00 an executable", "x.pdf", "application/pdf"),
    (b"GIF89a....", "x.png", "image/png"),
])
def test_a_renamed_page_or_svg_is_refused_by_its_content(client, data, name, ctype):
    t = expense(client)
    assert upload(client, t, data, name=name, ctype=ctype).status_code == 415
    assert extras(client)["files"] == []
    assert not (database.DATA_DIR / "attachments").exists() or not any((database.DATA_DIR / "attachments").rglob("*"))

def test_a_file_over_10_mb_is_refused(client):
    t = expense(client)
    assert upload(client, t, PDF + b"0" * (10 * 1024 * 1024)).status_code == 413
    assert upload(client, t, PDF + b"0" * (10 * 1024 * 1024 - len(PDF))).status_code == 200

def test_a_name_with_folders_is_only_text(client):
    t = expense(client)
    for name in ("../../x", "..\\..\\evil.png", "/etc/passwd", "a/b/c.png", "\x00\x1b[31mred.png"):
        made = upload(client, t, png(), name=name)
        assert made.status_code == 200, name
        row = made.json()
        assert "/" not in row["filename"] and "\\" not in row["filename"] and ".." not in row["filename"] and row["filename"].isprintable()
        # Wherever it is stored, it is under attachments/ by id
        stored = [p for p in (database.DATA_DIR).rglob(row["id"])]
        assert [p.relative_to(database.DATA_DIR).parts for p in stored] == [("attachments", row["id"][:2], row["id"])]
    # Nothing was written outside
    assert not (database.DATA_DIR.parent / "x").exists() and not (database.DATA_DIR / "x").exists()

def test_twenty_files_for_an_entry_and_no_more(client):
    t, other = expense(client), expense(client)
    for _ in range(20):
        assert upload(client, t, png()).status_code == 200
    assert upload(client, t, png()).status_code == 409
    assert upload(client, other, png()).status_code == 200
    # A deleted one frees its place
    victim = extras(client)["files"][0][0]
    client.delete(f"/attachments/{victim}")
    assert upload(client, t, png()).status_code == 200

def test_a_missing_file_or_a_bad_id_is_404(client):
    for path in ("/attachments/" + "0" * 32, "/attachments/nothing", "/attachments/..%2F..%2Fwally.db", "/attachments/" + "0" * 32 + "/thumb"):
        assert client.get(path).status_code == 404, path
    t = expense(client)
    made = upload(client, t, png()).json()
    # The row is there but the file was lost from the disk
    (database.DATA_DIR / "attachments" / made["id"][:2] / made["id"]).unlink()
    assert client.get(f"/attachments/{made['id']}").status_code == 404
    assert client.delete("/attachments/" + "0" * 32).status_code == 404
    assert client.post("/attachments/" + "0" * 32 + "/restore").status_code == 404

def test_nothing_is_open_without_signing_in(couple):
    client, alex, ana = couple
    t = expense(client)
    made = upload(client, t, png(), thumb=JPEG).json()
    ref = client.post("/references", json={"target_kind": "transaction", "target_id": t["id"], "value": "A1"}).json()
    turn_on_signin(client, alex, ana)
    for method, path in (("GET", "/entries/extras"), ("GET", f"/attachments/{made['id']}"), ("GET", f"/attachments/{made['id']}/thumb"), ("POST", "/attachments"),
                         ("DELETE", f"/attachments/{made['id']}"), ("POST", f"/attachments/{made['id']}/restore"), ("POST", "/references"),
                         ("DELETE", f"/references/{ref['id']}"), ("POST", "/links"), ("DELETE", "/links/x"), ("GET", "/backups/full")):
        assert client.request(method, path).status_code == 401, (method, path)

def test_an_api_key_reaches_none_of_it(couple):
    client, alex, ana = couple
    t = expense(client)
    made = upload(client, t, png()).json()
    write = client.post("/api-keys", json={"name": "w", "scope": "write"}).json()["key"]
    read = client.post("/api-keys", json={"name": "r", "scope": "read"}).json()["key"]
    turn_on_signin(client, alex, ana)
    for key in (write, read):
        for method, path in (("GET", "/entries/extras"), ("GET", f"/attachments/{made['id']}"), ("POST", "/attachments"), ("POST", "/references"),
                             ("POST", "/links"), ("GET", "/backups/full")):
            assert client.request(method, path, headers={"x-api-key": key}).status_code == 403, (method, path)

# ---------- delete, undo, and the 30 days ----------
def restore_body(t, **kw):
    keys = ("name", "category", "tags", "amount", "type", "date", "person_id", "shares", "paid_by", "note", "account_id", "id")
    return {**{k: t[k] for k in keys}, "recurringID": t["recurringID"], "created_by": t["created_by"], "created_date": t["created_date"], **kw}

def dress(client, t, other):
    """A reference, a bill and a link on t"""
    client.post("/references", json={"target_kind": "transaction", "target_id": t["id"], "value": "REF-1", "label": "Bank"})
    made = upload(client, t, png(), thumb=JPEG).json()
    client.post("/links", json={"a_kind": "transaction", "a_id": t["id"], "b_kind": "transaction", "b_id": other["id"], "note": "same order"})
    return made

def test_deleting_an_entry_hides_its_extras_and_undo_brings_them_back(client):
    t, other = expense(client), expense(client, name="Other")
    made = dress(client, t, other)
    assert {k: len(v) for k, v in extras(client).items()} == {"refs": 1, "links": 1, "files": 1}
    assert client.delete(f"/transactions/{t['id']}").status_code == 200
    # Nothing is deleted, nothing is shown, and the file cannot be fetched
    assert {k: len(v) for k, v in extras(client).items()} == {"refs": 0, "links": 0, "files": 0}
    assert client.get(f"/attachments/{made['id']}").status_code == 404
    with Session(database.engine) as db:
        assert db.get(Attachment, made["id"]) is not None
    assert (database.DATA_DIR / "attachments" / made["id"][:2] / made["id"]).exists()
    # Uploading to it, or linking to it, is not possible while it is gone
    assert upload(client, t, png()).status_code == 404
    assert client.post("/transactions/restore", json=[restore_body(t)]).status_code == 200
    after = extras(client)
    assert {k: len(v) for k, v in after.items()} == {"refs": 1, "links": 1, "files": 1}
    assert after["files"][0][0] == made["id"] and client.get(f"/attachments/{made['id']}").content == png()
    assert after["links"][0][5] == "same order" and after["refs"][0][3] == "REF-1"

def test_deleting_a_transfer_and_undo_do_the_same(client):
    m = two_accounts_and_transfer(client)
    t = expense(client)
    client.post("/references", json={"target_kind": "transfer", "target_id": m["id"], "value": "NEFT 55"})
    made = upload(client, m, PDF, kind="transfer").json()
    client.post("/links", json={"a_kind": "transfer", "a_id": m["id"], "b_kind": "transaction", "b_id": t["id"]})
    assert client.delete(f"/transfers/{m['id']}").status_code == 200
    assert {k: len(v) for k, v in extras(client).items()} == {"refs": 0, "links": 0, "files": 0}
    back = client.post("/transfers/restore", json=[{k: m[k] for k in ("id", "date", "amount", "from_account", "to_account", "note", "created_by", "created_date")}])
    assert back.status_code == 200
    assert {k: len(v) for k, v in extras(client).items()} == {"refs": 1, "links": 1, "files": 1}
    assert client.get(f"/attachments/{made['id']}").content == PDF

def sweep_on(day):
    with Session(database.engine) as db:
        return entries.sweep(db, day)

def test_30_days_after_losing_its_entry_a_row_and_its_file_are_removed(client):
    t, other = expense(client), expense(client, name="Other")
    made = dress(client, t, other)
    folder = database.DATA_DIR / "attachments" / made["id"][:2]
    today = date.fromisoformat(TODAY)
    client.delete(f"/transactions/{t['id']}")
    # The first night only notes the day
    assert sweep_on(today) == {"references": 0, "attachments": 0, "links": 0}
    assert sweep_on(today + timedelta(days=29)) == {"references": 0, "attachments": 0, "links": 0}
    assert (folder / made["id"]).exists() and (folder / (made["id"] + ".thumb")).exists()
    # Back before the end: the clock is forgotten, and starts again if it is deleted again
    client.post("/transactions/restore", json=[restore_body(t)])
    assert sweep_on(today + timedelta(days=30)) == {"references": 0, "attachments": 0, "links": 0}
    assert {k: len(v) for k, v in extras(client).items()} == {"refs": 1, "links": 1, "files": 1}
    client.delete(f"/transactions/{t['id']}")
    sweep_on(today + timedelta(days=31))
    assert sweep_on(today + timedelta(days=60)) == {"references": 0, "attachments": 0, "links": 0}
    assert sweep_on(today + timedelta(days=61)) == {"references": 1, "attachments": 1, "links": 1}
    assert not (folder / made["id"]).exists() and not (folder / (made["id"] + ".thumb")).exists()
    with Session(database.engine) as db:
        assert db.get(Attachment, made["id"]) is None
    # The other entry is untouched
    assert client.get(f"/transactions/id/{other['id']}").json()[0]["name"] == "Other"

def test_a_deleted_attachment_can_be_brought_back_until_the_clean_up(client):
    t = expense(client)
    made = upload(client, t, png()).json()
    assert client.delete(f"/attachments/{made['id']}").status_code == 200
    assert extras(client)["files"] == [] and client.get(f"/attachments/{made['id']}").status_code == 404
    assert client.delete(f"/attachments/{made['id']}").status_code == 404
    today = date.fromisoformat(TODAY)
    assert sweep_on(today + timedelta(days=29))["attachments"] == 0
    assert client.post(f"/attachments/{made['id']}/restore").status_code == 200
    assert [f[0] for f in extras(client)["files"]] == [made["id"]] and client.get(f"/attachments/{made['id']}").status_code == 200
    # A restored one is not taken away later
    assert sweep_on(today + timedelta(days=90))["attachments"] == 0 and client.get(f"/attachments/{made['id']}").status_code == 200
    # Deleted for good: file and row go after 30 days
    client.delete(f"/attachments/{made['id']}")
    assert sweep_on(date.today() + timedelta(days=365))["attachments"] == 1
    assert client.post(f"/attachments/{made['id']}/restore").status_code == 404
    assert not (database.DATA_DIR / "attachments" / made["id"][:2] / made["id"]).exists()

# ---------- links ----------
def test_a_link_shows_on_both_entries_and_one_pair_has_one_link(client):
    a, b, c = expense(client, name="A"), expense(client, name="B"), expense(client, name="C")
    made = client.post("/links", json={"a_kind": "transaction", "a_id": a["id"], "b_kind": "transaction", "b_id": b["id"], "note": "  refund   of A "})
    assert made.status_code == 200 and made.json()["note"] == "refund of A"
    ids = {a["id"].replace("-", ""), b["id"].replace("-", "")}
    link = extras(client)["links"][0]
    assert {link[2], link[4]} == ids
    # Again, in either order, with either form of the ids
    for first, second in ((a, b), (b, a)):
        r = client.post("/links", json={"a_kind": "transaction", "a_id": first["id"].replace("-", ""), "b_kind": "transaction", "b_id": second["id"]})
        assert r.status_code == 409
    assert client.post("/links", json={"a_kind": "transaction", "a_id": a["id"], "b_kind": "transaction", "b_id": c["id"]}).status_code == 200
    assert len(extras(client)["links"]) == 2
    assert client.delete(f"/links/{made.json()['id']}").status_code == 200
    assert client.delete(f"/links/{made.json()['id']}").status_code == 404
    assert len(extras(client)["links"]) == 1

def test_an_entry_cannot_be_linked_to_itself_and_a_transfer_can_link_a_transaction(client):
    a = expense(client)
    m = two_accounts_and_transfer(client)
    assert client.post("/links", json={"a_kind": "transaction", "a_id": a["id"], "b_kind": "transaction", "b_id": a["id"].replace("-", "")}).status_code == 400
    assert client.post("/links", json={"a_kind": "transfer", "a_id": m["id"], "b_kind": "transfer", "b_id": m["id"]}).status_code == 400
    assert client.post("/links", json={"a_kind": "transfer", "a_id": m["id"], "b_kind": "transaction", "b_id": a["id"]}).status_code == 200
    # A transaction and a transfer never clash on a shared id
    assert client.post("/links", json={"a_kind": "transaction", "a_id": a["id"], "b_kind": "transfer", "b_id": m["id"]}).status_code == 409
    assert client.post("/links", json={"a_kind": "transaction", "a_id": a["id"], "b_kind": "transfer", "b_id": m["id"], "note": "x" * 201}).status_code in (400, 409)

def test_links_change_no_figure(client):
    a, b = expense(client, amount="10"), expense(client, amount="5")
    before = client.get("/ledger").content
    client.post("/links", json={"a_kind": "transaction", "a_id": a["id"], "b_kind": "transaction", "b_id": b["id"]})
    assert client.get("/ledger").content == before

# ---------- the full backup ----------
def test_the_full_backup_opens_and_holds_every_attachment(client, tmp_path):
    t = expense(client)
    files = {}
    for data, name in ((png(), "a.png"), (JPEG, "b.jpg"), (PDF, "c.pdf")):
        made = upload(client, t, data, name=name, thumb=JPEG if name != "c.pdf" else None).json()
        files[made["id"]] = data
    client.post("/references", json={"target_kind": "transaction", "target_id": t["id"], "value": "KEEP-ME"})
    r = client.get("/backups/full")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert 'attachment; filename="wally-full-' in r.headers["content-disposition"]
    archive = zipfile.ZipFile(io.BytesIO(r.content))
    assert archive.testzip() is None
    names = set(archive.namelist())
    assert "wally.db" in names
    for attachment_id, data in files.items():
        assert archive.read(f"attachments/{attachment_id[:2]}/{attachment_id}") == data
    assert f"attachments/{list(files)[0][:2]}/{list(files)[0]}.thumb" in names
    # The database inside is a whole one
    out = tmp_path / "restored.db"
    out.write_bytes(archive.read("wally.db"))
    con = sqlite3.connect(out)
    try:
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert con.execute("SELECT COUNT(*) FROM attachment").fetchone()[0] == 3
        assert con.execute("SELECT value FROM reference").fetchone()[0] == "KEEP-ME"
        assert con.execute('SELECT COUNT(*) FROM "transaction"').fetchone()[0] == 1
    finally:
        con.close()
    # Nothing is left behind in the data folder, and it is not taken for a backup by name
    assert not [p for p in database.DATA_DIR.iterdir() if p.name.startswith("full-backup-")]
    assert client.get("/backups/full").status_code == 200 and client.get("/backups/nothing.db").status_code == 404

def test_the_full_backup_works_without_attachments(client):
    expense(client)
    archive = zipfile.ZipFile(io.BytesIO(client.get("/backups/full").content))
    assert archive.testzip() is None and archive.namelist() == ["wally.db"]

# ---------- encryption ----------
@pytest.mark.parametrize("what", ["reference", "attachment", "link"])
def test_encryption_is_refused_while_details_exist(make_client, tmp_path, what):
    pytest.importorskip("argon2")
    pytest.importorskip("cryptography")
    from tests.test_vault import plain_household, PASS
    client = make_client()
    alex, ana = plain_household(client)
    a, b = expense(client), expense(client)
    if what == "reference":
        client.post("/references", json={"target_kind": "transaction", "target_id": a["id"], "value": "R1"})
    if what == "attachment":
        assert upload(client, a, png()).status_code == 200
    if what == "link":
        client.post("/links", json={"a_kind": "transaction", "a_id": a["id"], "b_kind": "transaction", "b_id": b["id"]})
    assert client.post("/login", json={"person_id": alex, "password": PASS}).status_code == 200
    before = digest()
    r = start_encrypting(client, alex, PASS)
    assert r.status_code == 409 and "can’t be turned on" in r.json()["detail"], r.text
    assert digest() == before
    assert client.get("/auth/status").json()["vault"]["paused"] is None

def test_the_new_paths_are_refused_once_encrypted(make_client):
    pytest.importorskip("argon2")
    pytest.importorskip("cryptography")
    from tests.test_vault import plain_household, PASS, turn_on
    client = make_client()
    alex, ana = plain_household(client)
    assert client.post("/login", json={"person_id": alex, "password": PASS}).status_code == 200
    turn_on(client, alex, PASS)
    for method, path in (("GET", "/entries/extras"), ("POST", "/references"), ("POST", "/links"), ("POST", "/attachments"), ("GET", "/attachments/" + "0" * 32), ("DELETE", "/links/x")):
        r = client.request(method, path)
        assert r.status_code == 409 and "encrypted" in r.json()["detail"], (method, path, r.status_code)
    assert client.get("/entries/extras", headers={"x-api-key": "wly_whatever"}).status_code == 409

def test_the_new_tables_make_a_backup_a_plain_one(client):
    from api.services import backups
    t = expense(client)
    database.engine.dispose()
    base = backups.plain_rows(database.DB_PATH)
    client.post("/references", json={"target_kind": "transaction", "target_id": t["id"], "value": "R1"})
    database.engine.dispose()
    assert backups.plain_rows(database.DB_PATH) == base + 1

def test_a_database_without_the_new_tables_gains_them_and_keeps_every_row(client):
    """An older database (stage 1) has none of the new tables: opening it adds them and loses nothing."""
    expense(client)
    expense(client, name="Two")
    database.engine.dispose()
    con = sqlite3.connect(database.DB_PATH)
    for table in ("reference", "attachment", "entrylink"):
        con.execute(f"DROP TABLE {table}")
    con.commit()
    con.close()
    database.create_db_and_tables()
    assert len(client.get("/transactions").json()) == 2
    assert extras(client) == {"refs": [], "links": [], "files": []}

def test_the_demo_has_details(tmp_path, monkeypatch):
    monkeypatch.setenv("DEMO", "true")
    database.configure(tmp_path / "demo")
    from api.demo import generate_demo
    generate_demo()
    with Session(database.engine) as db:
        from sqlmodel import select
        rows = db.exec(select(Attachment)).all()
        assert {r.mime for r in rows} == {"image/png", "application/pdf"}
        for r in rows:
            assert entries.file_path(r.id).read_bytes()[:4] in (b"\x89PNG", b"%PDF")
            assert entries.sniff(entries.file_path(r.id).read_bytes()[:16]) == r.mime


# ---------- review round 1 ----------
def hexid(entry):
    return entry["id"].replace("-", "")

def move(client, old, new, only=None):
    body = {"from_ids": [old], "to": new}
    if only is not None:
        body["only"] = only
    return client.post("/entries/move", json=body)

def test_details_move_to_the_part_that_replaces_an_entry_and_back_with_undo(client):
    t, other = expense(client), expense(client, name="Other")
    made_file = dress(client, t, other)
    first = expense(client, name="Part one")
    r = move(client, t["id"], first["id"])
    assert r.status_code == 200
    moved = r.json()["moved"]
    assert [len(moved[k]) for k in ("references", "attachments", "links")] == [1, 1, 1]
    client.delete(f"/transactions/{t['id']}")
    got = extras(client)
    # Still shown, now on the new entry, and the file is still served
    assert [x[2] for x in got["refs"]] == [hexid(first)] and [x[2] for x in got["files"]] == [hexid(first)]
    assert [(x[2], x[4]) for x in got["links"]] == [(hexid(first), hexid(other))]
    assert client.get(f"/attachments/{made_file['id']}").status_code == 200
    # Undo: the old entry comes back and only what was moved goes back to it
    client.post("/references", json={"target_kind": "transaction", "target_id": first["id"], "value": "OWN-1"})
    client.post("/transactions/restore", json=[{k: t[k] for k in t if k in ("id", "name", "category", "amount", "type", "date", "tags", "note", "person_id", "created_by")}])
    assert move(client, first["id"], t["id"], moved).status_code == 200
    got = extras(client)
    assert sorted((x[2], x[3]) for x in got["refs"]) == sorted([(hexid(t), "REF-1"), (hexid(first), "OWN-1")])
    assert [x[2] for x in got["files"]] == [hexid(t)]

def test_moving_details_skips_what_the_new_entry_has_and_a_link_to_itself(client):
    a, b, c = expense(client, name="A"), expense(client, name="B"), expense(client, name="C")
    for e in (a, c):
        client.post("/references", json={"target_kind": "transaction", "target_id": e["id"], "value": "SAME-9"})
    client.post("/links", json={"a_kind": "transaction", "a_id": a["id"], "b_kind": "transaction", "b_id": c["id"]})
    client.post("/links", json={"a_kind": "transaction", "a_id": a["id"], "b_kind": "transaction", "b_id": b["id"]})
    moved = move(client, a["id"], c["id"]).json()["moved"]
    # The same reference stays behind; the link between a and c would be a link to itself and stays too
    assert moved["references"] == [] and len(moved["links"]) == 1
    links = {frozenset((x[2], x[4])) for x in extras(client)["links"]}
    assert frozenset((hexid(c), hexid(b))) in links
    assert move(client, a["id"], "00000000-0000-4000-8000-000000000000").status_code == 404

def test_a_split_edit_in_the_browser_keeps_details_on_the_first_part(client):
    # What the add sheet does: the new parts are made, the details move, the old entry is deleted
    t = expense(client)
    other = expense(client, name="Other")
    dress(client, t, other)
    parts = client.post("/transactions/group", json=[
        {"name": "Part", "category": "Groceries", "amount": "6.00", "date": TODAY},
        {"name": "Part", "category": "Groceries", "amount": "4.00", "date": TODAY}]).json()
    assert move(client, t["id"], parts[0]["id"]).status_code == 200
    client.delete(f"/transactions/{t['id']}")
    got = extras(client)
    assert {x[2] for x in got["refs"] + got["files"]} == {hexid(parts[0])}

def test_a_repeating_rule_made_from_an_entry_gets_its_details_on_the_charge_of_that_day(client):
    t = expense(client, date="2026-09-27")
    dress(client, t, expense(client, name="Other"))
    r = rule(client, startDate="2026-09-27", amount="10.00")
    charge = [x for x in client.get("/transactions").json() if x["recurringID"] == r["id"] and x["date"] == "2026-09-27"][0]
    assert move(client, t["id"], charge["id"]).status_code == 200
    client.delete(f"/transactions/{t['id']}")
    got = extras(client)
    assert [x[2] for x in got["refs"]] == [hexid(charge)] and [x[2] for x in got["files"]] == [hexid(charge)]

def test_a_new_schedule_carries_details_to_the_charge_of_the_same_day(client):
    r = rule(client, startDate="2026-08-27")
    dates = made(client, r["id"])
    assert dates == ["2026-08-27", "2026-09-27"]
    by_date = {x["date"]: x for x in client.get("/transactions").json() if x["recurringID"] == r["id"]}
    kept_day, lost_day = dates[1], dates[0]
    for day in (kept_day, lost_day):
        client.post("/references", json={"target_kind": "transaction", "target_id": by_date[day]["id"], "value": "BILL-" + day})
    assert upload(client, by_date[kept_day], png(), thumb=JPEG).status_code == 200
    # The rule now starts on the second charge: the first day has no charge any more
    assert client.put(f"/recurring/{r['id']}", json={"startDate": kept_day, "applyTo": "all"}).status_code == 200
    new = {x["date"]: x for x in client.get("/transactions").json() if x["recurringID"] == r["id"]}
    assert lost_day not in new and kept_day in new
    got = extras(client)
    assert [(x[2], x[3]) for x in got["refs"]] == [(hexid(new[kept_day]), "BILL-" + kept_day)]
    assert [x[2] for x in got["files"]] == [hexid(new[kept_day])]
    # Putting the schedule back brings the same details back to the charge of the day they were on
    assert client.put(f"/recurring/{r['id']}", json={"startDate": "2026-08-27", "applyTo": "all"}).status_code == 200
    again = {x["date"]: x for x in client.get("/transactions").json() if x["recurringID"] == r["id"]}
    assert [x[2] for x in extras(client)["files"]] == [hexid(again[kept_day])]

def test_a_change_that_is_not_a_new_schedule_keeps_the_ids_and_details(client):
    r = rule(client, startDate="2026-08-27")
    one = [x for x in client.get("/transactions").json() if x["recurringID"] == r["id"]][0]
    client.post("/references", json={"target_kind": "transaction", "target_id": one["id"], "value": "K1"})
    client.put(f"/recurring/{r['id']}", json={"amount": "20.00", "applyTo": "all"})
    assert [x[2] for x in extras(client)["refs"]] == [hexid(one)]

# ---------- review round 1, the smaller fixes ----------
def test_the_encryption_guard_counts_only_what_is_visible(make_client):
    pytest.importorskip("argon2")
    pytest.importorskip("cryptography")
    from tests.test_vault import plain_household, PASS
    client = make_client()
    alex, ana = plain_household(client)
    a = expense(client)
    client.post("/references", json={"target_kind": "transaction", "target_id": a["id"], "value": "R1"})
    assert upload(client, a, png()).status_code == 200
    # Deleted: its rows wait for the clean-up and are not shown, so they do not stop encryption
    client.delete(f"/transactions/{a['id']}")
    from api.services import conversion
    assert conversion.encryption_blockers() == []
    client.post("/transactions/restore", json=[{k: a[k] for k in a if k in ("id", "name", "category", "amount", "type", "date", "tags", "note", "person_id", "created_by")}])
    assert len(conversion.encryption_blockers()) == 2

def test_files_without_a_row_are_removed_after_a_day_and_part_files_are_not_backed_up(client, tmp_path):
    import os, time
    t = expense(client)
    kept = upload(client, t, png(), thumb=JPEG).json()
    root = database.DATA_DIR / "attachments"
    stray = root / "ab" / ("ab" + "0" * 30)
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_bytes(png())
    fresh = root / "cd" / ("cd" + "1" * 30)
    fresh.parent.mkdir(parents=True, exist_ok=True)
    fresh.write_bytes(png())
    part = root / "ef" / "unfinished.part"
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"x")
    old = time.time() - 3 * 86400
    for path in (stray, part):
        os.utime(path, (old, old))
    names = [n for _, n in entries.full_backup_files(tmp_path / "x.db")]
    assert not any(n.endswith(".part") for n in names)
    with Session(database.engine) as db:
        assert entries.clean_stray_files(db) == 2
    assert not stray.exists() and not part.exists() and fresh.exists()
    assert client.get(f"/attachments/{kept['id']}").status_code == 200 and client.get(f"/attachments/{kept['id']}/thumb").status_code == 200

@pytest.mark.parametrize("sent,data,expected", [
    ("scan.pdf", None, "scan.png"), ("photo.jpeg", None, "photo.png"), ("bill", None, "bill.png"), ("bill.PNG", None, "bill.PNG"),
    ("my.bill.exe", None, "my.bill.png"), ("report.pdf", "pdf", "report.pdf"),
])
def test_the_stored_name_has_the_extension_of_what_the_file_is(client, sent, data, expected):
    t = expense(client)
    body = PDF if data == "pdf" else png()
    r = upload(client, t, body, name=sent)
    assert r.status_code == 200 and r.json()["filename"] == expected
    jpg = upload(client, t, JPEG, name="front.jpeg").json()["filename"]
    assert jpg == "front.jpeg"
    assert upload(client, t, JPEG, name="front.png").json()["filename"] == "front.jpg"

def test_attachments_are_never_cached(client):
    t = expense(client)
    made_file = upload(client, t, png(), thumb=JPEG).json()
    for url in (f"/attachments/{made_file['id']}", f"/attachments/{made_file['id']}/thumb"):
        assert client.get(url).headers["cache-control"] == "private, no-store"

def test_a_note_that_is_too_long_is_refused_on_a_rule_and_named_in_an_import(client):
    assert client.post("/recurring", json={"name": "x", "category": "Food", "amount": "1", "startDate": TODAY, "note": "n" * 5001}).status_code == 400
    assert client.post("/recurring", json={"name": "x", "category": "Food", "amount": "1", "startDate": TODAY, "note": "n" * 5000}).status_code == 200
    row = {"date": "2026-10-20", "name": "SHOP ONE", "amount": "-15.20", "import_ref": "ref-long", "action": "add", "category": "Shopping", "note": "n" * 5001}
    r = client.post("/import/commit", json={"rows": [row]})
    assert r.status_code == 400 and "SHOP ONE" in r.json()["detail"] and "2026-10-20" in r.json()["detail"]
    assert [x for x in client.get("/transactions").json() if x["name"] == "SHOP ONE"] == []

def test_a_transfer_restore_normalises_the_id_or_refuses_it(client):
    a, b = account(client, "A"), account(client, "B")
    t = transfer(client, a, b)
    client.delete(f"/transfers/{t['id']}")
    body = {k: t[k] for k in ("id", "date", "amount", "from_account", "to_account", "note", "created_by", "created_date")}
    assert client.post("/transfers/restore", json=[{**body, "id": "not-an-id"}]).status_code == 422
    assert client.post("/transfers/restore", json=[{**body, "id": t["id"][:20]}]).status_code == 422
    dashed = str(__import__("uuid").UUID(t["id"]))
    r = client.post("/transfers/restore", json=[{**body, "id": dashed.upper()}])
    assert r.status_code == 200 and r.json()[0]["id"] == t["id"]
