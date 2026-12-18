"""References, attachments and related links of transactions and transfers (see models/details.py).
An encrypted household has none: main.py answers 409. API keys can't reach any of it."""
import os
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlmodel import Session, select, func, or_, and_

from ..database import get_session
from ..models.details import Attachment, EntryLink, LinkCreate, Reference, ReferenceCreate
from ..services import entries
from ..util import today as household_today
from .auth import Actor, check_login

router = APIRouter(tags=["Details"], dependencies=[Depends(check_login)])

# ---------- everything at once ----------
@router.get("/entries/extras")
def read_extras(db: Annotated[Session, Depends(get_session)]):
    """References, links and attachments of every entry that exists, compact, loaded once with the ledger.
    refs   [id, kind, entry, value, label]
    links  [id, a kind, a entry, b kind, b entry, note]
    files  [id, kind, entry, filename, mime, size, has thumbnail, width, height]"""
    live = entries.live_targets(db)
    refs = [[r.id, r.target_kind, r.target_id, r.value, r.label]
            for r in db.exec(select(Reference).order_by(Reference.created_date, Reference.id)).all() if r.target_id in live.get(r.target_kind, ())]
    links = [[k.id, k.a_kind, k.a_id, k.b_kind, k.b_id, k.note]
             for k in db.exec(select(EntryLink).order_by(EntryLink.created_date, EntryLink.id)).all()
             if k.a_id in live.get(k.a_kind, ()) and k.b_id in live.get(k.b_kind, ())]
    files = [[a.id, a.target_kind, a.target_id, a.filename, a.mime, a.size, entries.thumb_path(a.id).exists(), a.width, a.height]
             for a in db.exec(select(Attachment).order_by(Attachment.created_date, Attachment.id)).all() if entries.alive(a, live)]
    return {"refs": refs, "links": links, "files": files}

# ---------- an entry made again under a new id ----------
class MoveBody(BaseModel):
    from_ids: list[str] = Field(max_length=100)
    to: str
    only: dict | None = None

@router.post("/entries/move")
def move_entry_details(body: MoveBody, db: Annotated[Session, Depends(get_session)]):
    """When a transaction becomes a split receipt, or the other way: its references, files and links go to the
    transaction that replaces it. `only` (what a first call returned as `moved`) undoes exactly that."""
    new = entries.require(db, "transaction", body.to)
    moved = entries.move_details(db, body.from_ids, new, body.only)
    db.commit()
    return {"moved": moved}

# ---------- references ----------
@router.post("/references")
def add_reference(body: ReferenceCreate, db: Annotated[Session, Depends(get_session)]):
    """A reference on an entry. Another entry may have the same one (both sides of a transfer): `also` lists them."""
    nid = entries.require(db, body.target_kind, body.target_id)
    value, label = " ".join(body.value.split()), " ".join(body.label.split())
    norm = entries.norm_ref(value)
    if not norm or len(value) > 80 or len(label) > 30:
        raise HTTPException(status_code=400, detail="A reference has letters or digits, up to 80 characters.")
    mine = db.exec(select(Reference).where(Reference.target_kind == body.target_kind, Reference.target_id == nid)).all()
    if any(r.norm == norm for r in mine):
        raise HTTPException(status_code=409, detail="This entry already has this reference.")
    if len(mine) >= entries.MAX_REFS:
        raise HTTPException(status_code=400, detail=f"An entry can have up to {entries.MAX_REFS} references.")
    row = Reference(target_kind=body.target_kind, target_id=nid, value=value, norm=norm, label=label)
    db.add(row)
    db.commit()
    live = entries.live_targets(db)
    also = [[r.target_kind, r.target_id] for r in db.exec(select(Reference).where(Reference.norm == norm, Reference.id != row.id)).all()
            if r.target_id in live.get(r.target_kind, ())]
    return {"id": row.id, "kind": row.target_kind, "entry": nid, "value": value, "label": label, "also": also}

@router.delete("/references/{reference_id}")
def remove_reference(reference_id: str, db: Annotated[Session, Depends(get_session)]):
    row = db.get(Reference, reference_id)
    if not row:
        raise HTTPException(status_code=404, detail="This reference does not exist.")
    db.delete(row)
    db.commit()
    return {"ok": True}

# ---------- related links ----------
@router.post("/links")
def add_link(body: LinkCreate, db: Annotated[Session, Depends(get_session)]):
    """"Related to": a refund and its purchase. It changes no figure. One link for a pair, in either order."""
    a, b = entries.require(db, body.a_kind, body.a_id), entries.require(db, body.b_kind, body.b_id)
    if (body.a_kind, a) == (body.b_kind, b):
        raise HTTPException(status_code=400, detail="An entry can’t be linked to itself.")
    note = " ".join(body.note.split())
    if len(note) > 200:
        raise HTTPException(status_code=400, detail="A link’s note can have up to 200 characters.")
    clash = db.exec(select(func.count()).select_from(EntryLink).where(or_(
        and_(EntryLink.a_kind == body.a_kind, EntryLink.a_id == a, EntryLink.b_kind == body.b_kind, EntryLink.b_id == b),
        and_(EntryLink.a_kind == body.b_kind, EntryLink.a_id == b, EntryLink.b_kind == body.a_kind, EntryLink.b_id == a)))).one()
    if clash:
        raise HTTPException(status_code=409, detail="These two entries are already linked.")
    row = EntryLink(a_kind=body.a_kind, a_id=a, b_kind=body.b_kind, b_id=b, note=note)
    db.add(row)
    db.commit()
    return {"id": row.id, "a_kind": row.a_kind, "a_id": a, "b_kind": row.b_kind, "b_id": b, "note": note}

@router.delete("/links/{link_id}")
def remove_link(link_id: str, db: Annotated[Session, Depends(get_session)]):
    row = db.get(EntryLink, link_id)
    if not row:
        raise HTTPException(status_code=404, detail="This link does not exist.")
    db.delete(row)
    db.commit()
    return {"ok": True}

# ---------- attachments ----------
def _read(upload: UploadFile, limit: int) -> bytes:
    data = upload.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(status_code=413, detail=f"A file can be up to {limit // 1048576} MB." if limit >= 1048576 else "The thumbnail is too large.")
    return data

def _write(path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    with part.open("wb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    part.replace(path)

@router.post("/attachments")
def upload_attachment(
    file: UploadFile,
    db: Annotated[Session, Depends(get_session)],
    target_kind: Annotated[str, Form()],
    target_id: Annotated[str, Form()],
    actor: Actor = Depends(check_login),
    thumb: UploadFile | None = File(None),
):
    """One JPEG, PNG, WebP or PDF, checked by what is inside it. Photos come already shrunk by the browser, with
    a small thumbnail. The name it was uploaded with is shown as text and never used as a path."""
    nid = entries.require(db, target_kind, target_id)
    data = _read(file, entries.MAX_FILE)
    mime = entries.sniff(data[:16])
    if not mime:
        raise HTTPException(status_code=415, detail="Only JPEG, PNG, WebP and PDF files can be attached.")
    small = None
    if thumb is not None and thumb.filename:
        small = _read(thumb, entries.MAX_THUMB)
        if entries.sniff(small[:16]) != "image/jpeg" or mime == "application/pdf":
            raise HTTPException(status_code=415, detail="The thumbnail must be a JPEG, of a photo.")
    live = entries.live_targets(db)
    count = sum(1 for a in db.exec(select(Attachment).where(Attachment.target_kind == target_kind, Attachment.target_id == nid)).all() if entries.alive(a, live))
    if count >= entries.MAX_FILES:
        raise HTTPException(status_code=409, detail=f"An entry can have up to {entries.MAX_FILES} files.")
    width, height = entries.image_size(data, mime)
    row = Attachment(target_kind=target_kind, target_id=nid, filename=entries.fit_filename(file.filename, mime), mime=mime, size=len(data),
                     width=width, height=height, created_by=actor.person_id)
    _write(entries.file_path(row.id), data)
    try:
        if small:
            _write(entries.thumb_path(row.id), small)
        db.add(row)
        db.commit()
    except Exception:
        entries.remove_files(row.id)
        raise
    return {"id": row.id, "kind": target_kind, "entry": nid, "filename": row.filename, "mime": mime, "size": row.size, "thumb": bool(small), "width": width, "height": height}

def _live_attachment(db: Session, attachment_id: str) -> Attachment:
    row = db.get(Attachment, attachment_id)
    if not row or not entries.alive(row, entries.live_targets(db)):
        raise HTTPException(status_code=404, detail="This file does not exist.")
    return row

# Served as what it was found to be, never sniffed again; nothing in it can run, even if opened by itself
SAFE = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox", "Cache-Control": "private, no-store"}

@router.get("/attachments/{attachment_id}")
def read_attachment(attachment_id: str, db: Annotated[Session, Depends(get_session)]):
    row = _live_attachment(db, attachment_id)
    path = entries.file_path(row.id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="This file does not exist.")
    # A PDF is downloaded, not opened in the page
    return FileResponse(path, media_type=row.mime, headers=SAFE, filename=row.filename if row.mime == "application/pdf" else None, content_disposition_type="attachment")

@router.get("/attachments/{attachment_id}/thumb")
def read_thumb(attachment_id: str, db: Annotated[Session, Depends(get_session)]):
    row = _live_attachment(db, attachment_id)
    path = entries.thumb_path(row.id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="This photo has no thumbnail.")
    return FileResponse(path, media_type="image/jpeg", headers=SAFE)

@router.delete("/attachments/{attachment_id}")
def delete_attachment(attachment_id: str, db: Annotated[Session, Depends(get_session)]):
    """Kept for 30 days, so Undo can bring it back; the nightly clean-up removes it, with its file, after that."""
    row = db.get(Attachment, attachment_id)
    if not row or row.removed:
        raise HTTPException(status_code=404, detail="This file does not exist.")
    row.removed, row.orphan_since = True, household_today(db)
    db.add(row)
    db.commit()
    return {"ok": True}

@router.post("/attachments/{attachment_id}/restore")
def restore_attachment(attachment_id: str, db: Annotated[Session, Depends(get_session)]):
    row = db.get(Attachment, attachment_id)
    if not row or not row.removed or not entries.file_path(row.id).exists():
        raise HTTPException(status_code=404, detail="This file can no longer be brought back.")
    row.removed, row.orphan_since = False, None
    db.add(row)
    db.commit()
    return {"ok": True}
