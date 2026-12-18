"""Shared code for what hangs off an entry (a transaction or a transfer): references, attachments and links.

Ids are kept as 32 lower-case hex characters. A transaction's id shows up with and without hyphens
in different places, so every id goes through `norm_id`. Rows pointing at an entry survive its deletion:
they are ignored while it is missing (`live_targets`), work again after Undo, and `sweep` removes them
30 days after they first lost it, with their files."""
import re
from datetime import date, timedelta
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException
from sqlmodel import Session, select

from .. import database
from ..models.accounts import Transfer
from ..models.details import Attachment, EntryLink, Reference
from ..models.transactions import Transaction

KINDS = ("transaction", "transfer")
KEEP_DAYS = 30   # longer than the 14 nightly backups: restoring one still finds its files
MAX_NOTE = 5000
MAX_FILE = 10 * 1024 * 1024
MAX_THUMB = 1024 * 1024
MAX_FILES = 20
MAX_REFS = 20

def norm_id(value) -> str | None:
    """An id as 32 lower-case hex characters, or None when it is not one."""
    try:
        return UUID(str(value)).hex
    except (ValueError, AttributeError, TypeError):
        return None

def wally_code(entry_id: str) -> str:
    """The short code shown for an entry, from its permanent id: worked out, never stored."""
    return "W-" + (norm_id(entry_id) or str(entry_id))[:8].upper()

def norm_ref(value: str) -> str:
    """What references are matched on: upper case, letters and digits only."""
    return "".join(c for c in (value or "").upper() if c.isalnum())

def check_note(note) -> None:
    if note is not None and len(note) > MAX_NOTE:
        raise HTTPException(status_code=400, detail=f"A note can have up to {MAX_NOTE:,} characters.")

# ---------- does the entry exist ----------
def target(kind: str, entry_id: str) -> str:
    """The normalised id of an entry kind, or 400 for something that is not an id."""
    if kind not in KINDS:
        raise HTTPException(status_code=400, detail="An entry is a transaction or a transfer.")
    nid = norm_id(entry_id)
    if not nid:
        raise HTTPException(status_code=404, detail="This entry does not exist.")
    return nid

def exists(db: Session, kind: str, entry_id: str) -> bool:
    nid = norm_id(entry_id)
    if kind not in KINDS or not nid:
        return False
    if kind == "transaction":
        return db.get(Transaction, UUID(nid)) is not None
    return db.get(Transfer, nid) is not None

def require(db: Session, kind: str, entry_id: str) -> str:
    """The normalised id; 404 when there is no such entry."""
    nid = target(kind, entry_id)
    if not exists(db, kind, nid):
        raise HTTPException(status_code=404, detail="This entry does not exist.")
    return nid

def live_targets(db: Session) -> dict[str, set[str]]:
    """Every entry that exists now, by kind: for the places that read many rows at once."""
    return {
        "transaction": {i.hex for i in db.exec(select(Transaction.id)).all()},
        "transfer": {i for i in db.exec(select(Transfer.id)).all()},
    }

# ---------- files ----------
def attachments_dir() -> Path:
    return database.DATA_DIR / "attachments"

def file_path(attachment_id: str) -> Path:
    # Only ever built from an id that is 32 hex characters, never from an uploaded name
    if not re.fullmatch(r"[0-9a-f]{32}", attachment_id):
        raise HTTPException(status_code=404, detail="This file does not exist.")
    return attachments_dir() / attachment_id[:2] / attachment_id

def thumb_path(attachment_id: str) -> Path:
    path = file_path(attachment_id)
    return path.with_name(path.name + ".thumb")

def remove_files(attachment_id: str):
    for path in (file_path(attachment_id), thumb_path(attachment_id)):
        path.unlink(missing_ok=True)

def clean_filename(name: str | None) -> str:
    """The uploaded name is shown as text only: no folders, no control characters, not too long."""
    name = re.split(r"[\\/]", name or "")[-1]
    name = "".join(c for c in name if c.isprintable()).strip().lstrip(".")
    return name[:120] or "file"

EXTENSIONS = {"image/jpeg": (".jpg", ".jpeg"), "image/png": (".png",), "image/webp": (".webp",), "application/pdf": (".pdf",)}

def fit_filename(name: str | None, mime: str) -> str:
    """The cleaned name with an extension that matches what the file really is (a PNG named bill.pdf is bill.png)."""
    name = clean_filename(name)
    allowed = EXTENSIONS.get(mime, ())
    stem, dot, ext = name.rpartition(".")
    if dot and stem and ("." + ext.lower()) in allowed:
        return name
    if dot and stem and ext.isalnum() and len(ext) <= 5:
        name = stem
    return (name[:120 - len(allowed[0])] + allowed[0]) if allowed else name

def sniff(head: bytes) -> str | None:
    """What a file really is, from its first bytes. Only these four are accepted."""
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    return None

def image_size(data: bytes, mime: str) -> tuple[int | None, int | None]:
    """Width and height from the file's own header (no image library), or None, None."""
    try:
        if mime == "image/png" and data[12:16] == b"IHDR":
            return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        if mime == "image/jpeg":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7 or marker == 0xFF:
                    i += 1 if marker == 0xFF else 2
                    continue
                length = int.from_bytes(data[i + 2:i + 4], "big")
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
                i += 2 + length
        if mime == "image/webp":
            kind = data[12:16]
            if kind == b"VP8X":
                return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
            if kind == b"VP8L":
                bits = int.from_bytes(data[21:25], "little")
                return 1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF)
            if kind == b"VP8 ":
                return int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF
    except (IndexError, ValueError):
        pass
    return None, None

def alive(row: Attachment, live: dict[str, set[str]]) -> bool:
    return not row.removed and row.target_id in live.get(row.target_kind, ())

# ---------- an entry that is made again under a new id ----------
def move_details(db: Session, old_ids, new_id: str, only: dict | None = None) -> dict:
    """Point the references, files and links of transactions that are being replaced at the transaction that
    replaces them (a split receipt, a rule's remade charges). Nothing is dropped: what the new entry already has
    (the same reference, the same link) is left behind and goes with the old one at the clean-up. `only` limits it to
    the rows a first call moved, so Undo can bring exactly those back. Returns the ids it moved."""
    new = norm_id(new_id)
    olds = [o for o in (norm_id(i) for i in old_ids) if o and o != new]
    moved = {"references": [], "attachments": [], "links": []}
    if not new or not olds:
        return moved
    want = lambda name, row_id: only is None or row_id in (only.get(name) or ())
    have = {r.norm for r in db.exec(select(Reference).where(Reference.target_kind == "transaction", Reference.target_id == new)).all()}
    for row in db.exec(select(Reference).where(Reference.target_kind == "transaction", Reference.target_id.in_(olds)).order_by(Reference.created_date, Reference.id)).all():
        if not want("references", row.id) or row.norm in have:
            continue
        have.add(row.norm)
        row.target_id, row.orphan_since = new, None
        db.add(row)
        moved["references"].append(row.id)
    for row in db.exec(select(Attachment).where(Attachment.target_kind == "transaction", Attachment.target_id.in_(olds))).all():
        if not want("attachments", row.id):
            continue
        row.target_id, row.orphan_since = new, None
        db.add(row)
        moved["attachments"].append(row.id)
    pairs = set()
    links = db.exec(select(EntryLink)).all()
    for row in links:
        pairs.add(frozenset(((row.a_kind, row.a_id), (row.b_kind, row.b_id))))
    me = ("transaction", new)
    for row in links:
        if not want("links", row.id):
            continue
        a, b = (row.a_kind, row.a_id), (row.b_kind, row.b_id)
        a_old, b_old = a[0] == "transaction" and a[1] in olds, b[0] == "transaction" and b[1] in olds
        if not (a_old or b_old):
            continue
        a2, b2 = me if a_old else a, me if b_old else b
        pair = frozenset((a2, b2))
        if a2 == b2 or pair in pairs:
            continue
        pairs.discard(frozenset((a, b))); pairs.add(pair)
        row.a_kind, row.a_id = a2
        row.b_kind, row.b_id = b2
        row.orphan_since = None
        db.add(row)
        moved["links"].append(row.id)
    return moved

# ---------- the nightly clean-up ----------
def sweep(db: Session, today: date | None = None) -> dict:
    """Note when a row first lost its entry, forget that when the entry is back, and remove what has been
    missing for KEEP_DAYS days, with its files. A deleted attachment (removed) counts from its deletion."""
    from ..util import today as household_today
    today = today or household_today(db)
    limit = today - timedelta(days=KEEP_DAYS)
    live = live_targets(db)
    gone = {"references": 0, "attachments": 0, "links": 0}
    for row in db.exec(select(Reference)).all():
        here = row.target_id in live.get(row.target_kind, ())
        if here and row.orphan_since:
            row.orphan_since = None
            db.add(row)
        elif not here and not row.orphan_since:
            row.orphan_since = today
            db.add(row)
        elif not here and row.orphan_since <= limit:
            db.delete(row)
            gone["references"] += 1
    for row in db.exec(select(EntryLink)).all():
        here = row.a_id in live.get(row.a_kind, ()) and row.b_id in live.get(row.b_kind, ())
        if here and row.orphan_since:
            row.orphan_since = None
            db.add(row)
        elif not here and not row.orphan_since:
            row.orphan_since = today
            db.add(row)
        elif not here and row.orphan_since <= limit:
            db.delete(row)
            gone["links"] += 1
    for row in db.exec(select(Attachment)).all():
        here = row.target_id in live.get(row.target_kind, ())
        if row.removed:
            if not row.orphan_since:
                row.orphan_since = today
                db.add(row)
        elif here and row.orphan_since:
            row.orphan_since = None
            db.add(row)
        elif not here and not row.orphan_since:
            row.orphan_since = today
            db.add(row)
        if row.orphan_since and row.orphan_since <= limit and (row.removed or not here):
            remove_files(row.id)
            db.delete(row)
            gone["attachments"] += 1
    # What repayments were for (friends): the same 30 days, not counted among the details above
    from .friends import sweep_settlements
    sweep_settlements(db, today, limit, live)
    db.commit()
    return gone

def clean_stray_files(db: Session, now: float | None = None) -> int:
    """Remove files under attachments/ that no database row points at (an upload that failed half way, or a restore
    that left some behind) once they are more than a day old: a newer one may be an upload still being saved."""
    import time
    root = attachments_dir()
    if not root.exists():
        return 0
    now = now or time.time()
    known = {a for a in db.exec(select(Attachment.id)).all()}
    removed = 0
    for path in root.rglob("*"):
        if not path.is_file() or now - path.stat().st_mtime < 86400:
            continue
        name = path.name
        for suffix in (".thumb", ".part"):
            name = name.removesuffix(suffix)
        if path.suffix == ".part" or name not in known:
            path.unlink(missing_ok=True)
            removed += 1
    return removed

def full_backup_files(db_copy: Path) -> list[tuple[Path, str]]:
    """What a full backup holds: the consistent copy of the database and every file under attachments/."""
    out = [(db_copy, "wally.db")]
    root = attachments_dir()
    if root.exists():
        for path in sorted(root.rglob("*")):
            if path.is_file() and path.suffix != ".part":
                out.append((path, "attachments/" + path.relative_to(root).as_posix()))
    return out
