"""Copies of the database: nightly, by hand, and before an upgrade or a restore."""
import re
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from fastapi import HTTPException
from sqlmodel import Session

from .. import database
from ..util import household_tz

KEEP_AUTOMATIC = 14
NAME = re.compile(r"^[A-Za-z0-9._-]+\.db$")

def _stamp(db: Session | None = None) -> str:
    return datetime.now(household_tz(db)).strftime("%Y-%m-%d-%H%M%S")

def list_backups() -> list[dict]:
    folder = database.BACKUP_DIR
    if not folder.exists():
        return []
    out = []
    for path in folder.glob("*.db"):
        stat = path.stat()
        kind = "auto" if path.name.startswith("auto-") else "upgrade" if path.name.startswith("pre-") else "restore" if path.name.startswith("before-restore-") \
            else "encrypted" if path.name.startswith("before-turning-off-encryption-") else "manual"
        out.append({"name": path.name, "size": stat.st_size, "created": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"), "kind": kind})
    return sorted(out, key=lambda b: b["created"], reverse=True)

def create_backup(kind: str = "manual", db: Session | None = None) -> dict:
    target = database.BACKUP_DIR / f"{kind}-{_stamp(db)}.db"
    database.copy_database(database.DB_PATH, target)
    return next(b for b in list_backups() if b["name"] == target.name)

def nightly_backup(db: Session):
    from ..routers.auth import flag
    if not flag(db, "NIGHTLY_BACKUP"):
        return
    create_backup("auto", db)
    automatic = [b for b in list_backups() if b["kind"] == "auto"]
    for old in automatic[KEEP_AUTOMATIC:]:
        (database.BACKUP_DIR / old["name"]).unlink(missing_ok=True)

def backup_path(name: str) -> Path:
    if not NAME.match(name):
        raise HTTPException(status_code=400, detail="Not a backup name.")
    path = database.BACKUP_DIR / name
    if not path.exists():
        raise HTTPException(status_code=404, detail="This backup does not exist.")
    return path

PLAIN_TABLES = ("transaction", "recurringtransaction", "category", "categorycolor", "categoryicon", "tag", "tagicon", "importrule", "budget", "account", "transfer", "reference", "attachment", "entrylink", "friend", "settlement", "statement", "statementrow", "statementref", "statementformat", "savedpassword", "suggestion")

def plain_rows(path: Path) -> int:
    """How many rows of the household's data a database file holds in the clear."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return sum(conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in PLAIN_TABLES if t in tables)
    except sqlite3.DatabaseError:
        return 0
    finally:
        conn.close()

def plain_backups() -> list[Path]:
    folder = database.BACKUP_DIR
    return [p for p in folder.glob("*.db") if plain_rows(p)] if folder.exists() else []

def check_wally_database(path: Path):
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        raise HTTPException(status_code=400, detail="This file is not a Wally backup.")
    if not {"transaction", "category", "appconfig"} <= tables:
        raise HTTPException(status_code=400, detail="This file is not a Wally backup.")

def restore(path: Path) -> dict:
    """Put a backup in place of the current database. The current one is kept as a backup first."""
    check_wally_database(path)
    safety = create_backup("before-restore")
    database.engine.dispose()
    for suffix in ("-wal", "-shm"):
        Path(f"{database.DB_PATH}{suffix}").unlink(missing_ok=True)
    database.copy_database(path, database.DB_PATH)
    # An older backup is brought up to date the same way an upgrade is
    database.migrate_db()
    return {"restored": path.name, "previous": safety["name"]}

class _Sink:
    """What a ZIP is written to: it keeps what was written until the stream takes it (no seeking, so
    zipfile writes sizes after each file and the archive can be sent while it is made)."""
    def __init__(self):
        self.buffer, self.at = bytearray(), 0
    def write(self, data):
        self.buffer += data
        self.at += len(data)
        return len(data)
    def tell(self):
        return self.at
    def flush(self):
        pass
    def take(self) -> bytes:
        out, self.buffer = bytes(self.buffer), bytearray()
        return out

def full_backup_stream():
    """A ZIP of a consistent copy of the database (wally.db) and every attachment, made piece by piece:
    nothing is built in memory. The database is copied first: every attachment it names is already a file."""
    from .entries import full_backup_files
    folder = Path(tempfile.mkdtemp(prefix="full-backup-", dir=database.DATA_DIR))
    try:
        copy = folder / "wally.db"
        database.copy_database(database.DB_PATH, copy)
        sink = _Sink()
        with zipfile.ZipFile(sink, "w") as archive:
            for path, name in full_backup_files(copy):
                # Photos and PDFs are compressed already; the database is not
                info = zipfile.ZipInfo.from_file(path, name)
                info.compress_type = zipfile.ZIP_DEFLATED if name == "wally.db" else zipfile.ZIP_STORED
                with path.open("rb") as source, archive.open(info, "w", force_zip64=True) as target:
                    while chunk := source.read(1024 * 1024):
                        target.write(chunk)
                        yield sink.take()
        yield sink.take()
    finally:
        shutil.rmtree(folder, ignore_errors=True)
