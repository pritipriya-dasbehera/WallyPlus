import os
import logging
import sqlite3
from datetime import date
from pathlib import Path
from sqlalchemy import event, inspect
from fastapi import Request
from sqlmodel import Session, SQLModel, create_engine

log = logging.getLogger("wally")

DATA_DIR = Path(os.getenv("WALLY_DATA", "data"))
DB_PATH = DATA_DIR / "wally.db"
BACKUP_DIR = DATA_DIR / "backups"

# Version 1 is Wally 2.0. Databases from Wally 1.x have no version.
SCHEMA_VERSION = 1

def _on_connect(dbapi_connection, _):
    dbapi_connection.execute("PRAGMA busy_timeout = 5000")

def make_engine(path: Path):
    # Create the engine to connect to the SQLite database
    new_engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
    event.listen(new_engine, "connect", _on_connect)
    return new_engine

engine = make_engine(DB_PATH)

def configure(data_dir: Path):
    """Point Wally at another data folder (used by the tests)."""
    global DATA_DIR, DB_PATH, BACKUP_DIR, engine
    engine.dispose()
    DATA_DIR = Path(data_dir)
    DB_PATH = DATA_DIR / "wally.db"
    BACKUP_DIR = DATA_DIR / "backups"
    engine = make_engine(DB_PATH)
    STATE["read_only"] = None
    STATE["vault"] = None
    STATE.pop("upgrade", None)
    STATE.pop("conversion", None)

# read_only: set when an upgrade step failed; Wally then opens read-only and says why.
# vault: the household's vault id while encryption is on. conversion: while it is being turned on or off.
STATE = {"read_only": None, "vault": None}

def import_models():
    # Every table must be registered before create_all
    from .models import app, people, api_keys, transactions, recurring_transactions, categories, tags, currency, money, vault, budget, accounts, details, friends, statements, ai  # noqa: F401

def create_db_and_tables():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    import_models()
    migrate_db()

def get_session(request: Request = None):
    # An API key on an encrypted household: the data this call may use, opened for it alone
    view = getattr(request.state, "view", None) if request is not None else None
    if view is not None:
        # Not closed here: FastAPI may close it after the response, while the view is saving. The
        # view closes its connection when the call is done (services/sealed_view.py).
        yield view.session()
        return
    with Session(engine) as session:
        yield session

def copy_database(source: Path, target: Path):
    """Copy a SQLite database safely, even while it is open."""
    target.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(source)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

def _schema_version(conn, tables: set[str]) -> int | None:
    """None for an empty database, 0 for Wally 1.x, otherwise the stored version."""
    if "transaction" not in tables:
        return None
    if "appconfig" in tables:
        row = conn.exec_driver_sql("SELECT value FROM appconfig WHERE key = 'SCHEMA_VERSION'").fetchone()
        if row:
            return int(row[0])
    return 0

def _set_schema_version(conn, version: int):
    conn.exec_driver_sql("INSERT OR REPLACE INTO appconfig (key, value) VALUES ('SCHEMA_VERSION', ?)", (str(version),))

def _add_column(conn, table: str, column: str, ddl: str):
    # A table an older release never had (API keys came in 1.12) is made whole by create_all later
    if table not in inspect(conn).get_table_names():
        return
    columns = {c["name"] for c in inspect(conn).get_columns(table)}
    if column not in columns:
        conn.exec_driver_sql(f'ALTER TABLE "{table}" ADD COLUMN {ddl}')

def _step_1(conn, today: date):
    """Wally 1.x to 2.0: people, shared costs, sign-in per person, the recurring engine."""
    # Transactions
    for column, ddl in [
        ("person_id", "person_id INTEGER"),
        ("shares", "shares JSON"),
        ("paid_by", "paid_by INTEGER"),
        ("note", "note VARCHAR NOT NULL DEFAULT ''"),
        ("created_by", "created_by INTEGER"),
        ("import_ref", "import_ref VARCHAR"),
        ("source", "source JSON"),
        ("group_id", "group_id VARCHAR"),
    ]:
        _add_column(conn, "transaction", column, ddl)
    for column in ("person_id", "import_ref", "group_id"):
        conn.exec_driver_sql(f'CREATE INDEX IF NOT EXISTS ix_transaction_{column} ON "transaction" ({column})')

    # API keys belong to a person now
    _add_column(conn, "apikeys", "name", "name VARCHAR NOT NULL DEFAULT ''")
    _add_column(conn, "apikeys", "prefix", "prefix VARCHAR NOT NULL DEFAULT ''")
    _add_column(conn, "apikeys", "person_id", "person_id INTEGER")

    # Recurring rules: SQLite cannot drop NOT NULL from endDate, so the table is rebuilt
    # with every v1 column kept as it was
    for index in inspect(conn).get_indexes("recurringtransaction"):
        conn.exec_driver_sql(f'DROP INDEX IF EXISTS "{index["name"]}"')
    conn.exec_driver_sql("ALTER TABLE recurringtransaction RENAME TO recurringtransaction_v1")
    SQLModel.metadata.tables["recurringtransaction"].create(conn)
    conn.exec_driver_sql(
        'INSERT INTO recurringtransaction (name, category, tags, amount, type, "startDate", "endDate", frequency, id, created_date, '
        'interval, person_id, shares, paid_by, about, note, paused, last_run) '
        'SELECT name, category, tags, amount, type, "startDate", "endDate", frequency, id, created_date, 1, NULL, NULL, NULL, 0, \'\', 0, ? '
        'FROM recurringtransaction_v1',
        (today.isoformat(),),
    )
    conn.exec_driver_sql("DROP TABLE recurringtransaction_v1")

    # v1 created every charge up front, up to the end date. 2.0 never stores future dates:
    # the engine adds each one on its day, and calendars work them out.
    conn.exec_driver_sql('DELETE FROM "transaction" WHERE "recurringID" != \'\' AND date > ?', (today.isoformat(),))

    # People upgrading skip the first-run steps
    conn.exec_driver_sql("INSERT OR REPLACE INTO appconfig (key, value) VALUES ('ONBOARDED', '1')")

STEPS = {1: _step_1}

def _rename_parser(conn):
    """A parser plugin that was renamed (see statements/registry.py ALIASES): what was stored under the old id follows it"""
    from .services.statements.registry import ALIASES
    for old, new in ALIASES.items():
        conn.exec_driver_sql("UPDATE statement SET parser = ? WHERE parser = ?", (new, old))
        conn.exec_driver_sql("UPDATE savedpassword SET parser = ? WHERE parser = ?", (new, old))
        conn.exec_driver_sql("UPDATE statementformat SET signature = ? || substr(signature, ?) WHERE signature LIKE ?",
                             (f"account:{new}:", len(f"account:{old}:") + 1, f"account:{old}:%"))

def _add_columns():
    """Columns added during 2.0's development, for a database made by an earlier build of it"""
    with engine.begin() as conn:
        _add_column(conn, "apikeys", "scope", "scope VARCHAR NOT NULL DEFAULT 'write'")
        _add_column(conn, "apikeys", "wrap", "wrap VARCHAR")
        _add_column(conn, "person", "color", "color INTEGER")
        _keep_avatar_colors(conn)
        # Accounts (2.6): which account a transaction, or each charge of a rule, belongs to
        _add_column(conn, "transaction", "account_id", "account_id VARCHAR")
        _add_column(conn, "recurringtransaction", "account_id", "account_id VARCHAR")
        conn.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_transaction_account_id ON "transaction" (account_id)')
        # Friends (2.6): costs shared with friends, and costs a friend paid for the user
        _add_column(conn, "transaction", "friend_shares", "friend_shares JSON")
        _add_column(conn, "transaction", "paid_by_friend", "paid_by_friend VARCHAR")
        _rename_parser(conn)
        conn.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_transaction_paid_by_friend ON "transaction" (paid_by_friend)')

def _keep_avatar_colors(conn):
    """Avatars used to take their color from their place in the list; keep each person's for good."""
    from .models.people import COLORS
    if "person" not in inspect(conn).get_table_names():
        return
    rows = conn.exec_driver_sql("SELECT id, color FROM person ORDER BY position, id").fetchall()
    for i, (pid, color) in enumerate(rows):
        if color is None:
            conn.exec_driver_sql("UPDATE person SET color = ? WHERE id = ?", (COLORS[i % 6], pid))

def _version() -> str:
    try:
        from .main import VERSION
        return VERSION
    except Exception:
        return "2.0.0"

def _record_upgrade(report: dict):
    """Keep the report: in the data folder, and in the database for the app to show once."""
    import json
    from . import upgrade
    STATE["upgrade"] = report
    try:
        log.info("Upgrade report written to %s", upgrade.save(report, DATA_DIR))
    except OSError:
        log.exception("Could not write the upgrade report to the data folder")
    with engine.begin() as conn:
        conn.exec_driver_sql("INSERT OR REPLACE INTO appconfig (key, value) VALUES ('UPGRADE_REPORT', ?)", (json.dumps(report, ensure_ascii=False),))

def _drop_old_budget(tables: set[str]):
    """A budget table from the development builds before 2.0 (removed before any release) has another
    shape: it goes, so the limits' table can be made. Its budgets were already gone from the app."""
    if "budget" not in tables:
        return
    with engine.begin() as conn:
        cols = {c["name"] for c in inspect(conn).get_columns("budget")}
        if "since" not in cols:
            conn.exec_driver_sql('DROP TABLE "budget"')

def _backup_before_accounts(tables: set[str]):
    """A 2.5 database gains the account columns: it is copied first, once (the columns are there afterwards)."""
    with engine.connect() as conn:
        if "transaction" not in tables or "account_id" in {c["name"] for c in inspect(conn).get_columns("transaction")}:
            return
    from .util import today as household_today
    backup = BACKUP_DIR / f"pre-accounts-{household_today().isoformat()}.db"
    if _backup_ok(backup):
        return
    # Copied under another name, checked, then renamed: a copy that failed halfway is never taken for the backup
    part = backup.with_suffix(".db.part")
    part.unlink(missing_ok=True)
    try:
        copy_database(DB_PATH, part)
        if not _backup_ok(part):
            raise OSError("the copy is not a readable database")
        part.replace(backup)
    except Exception:
        part.unlink(missing_ok=True)
        raise
    log.info("Copied the database to %s before adding accounts", backup)

def _backup_ok(path: Path) -> bool:
    """A database file that has the transaction table and passes SQLite's own check."""
    try:
        if not path.exists() or path.stat().st_size == 0:
            return False
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return con.execute("PRAGMA integrity_check").fetchone()[0] == "ok" and con.execute("SELECT 1 FROM sqlite_master WHERE name = 'transaction'").fetchone() is not None
        finally:
            con.close()
    except sqlite3.Error:
        return False

def migrate_db():
    """Bring the database up to SCHEMA_VERSION in small additive steps.

    Before changing anything, the database is copied to backups/. If a step fails,
    the copy is put back and Wally opens read-only with a banner that says why.
    """
    with engine.connect() as conn:
        tables = set(inspect(conn).get_table_names())
        version = _schema_version(conn, tables)

    if version is None:
        SQLModel.metadata.create_all(engine)
        with engine.begin() as conn:
            _set_schema_version(conn, SCHEMA_VERSION)
        return

    if version >= SCHEMA_VERSION:
        _backup_before_accounts(tables)
        _drop_old_budget(tables)
        SQLModel.metadata.create_all(engine)
        _add_columns()
        return

    from .util import today as household_today
    from . import upgrade
    today = household_today()
    backup = BACKUP_DIR / f"pre-2.0-{today.isoformat()}.db"
    copy_database(DB_PATH, backup)
    log.info("Copied the database to %s before upgrading", backup)

    try:
        with engine.connect() as conn:
            before = upgrade.snapshot(conn)
        with engine.begin() as conn:
            for step in range(version + 1, SCHEMA_VERSION + 1):
                STEPS[step](conn, today)
            _set_schema_version(conn, SCHEMA_VERSION)
            # Kept only if it holds what the old database held, less what 2.0 takes out on purpose
            upgrade.verify(before, upgrade.snapshot(conn), today)
        # New tables (people, sessions, rules)
        SQLModel.metadata.create_all(engine)
        _add_columns()
        with engine.connect() as conn:
            if conn.exec_driver_sql("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise upgrade.UpgradeCheckFailed("SQLite's integrity check failed")
        _record_upgrade(upgrade.report(before, today, _version(), backup.name))
    except Exception as error:
        log.exception("Upgrade failed, restoring %s", backup)
        engine.dispose()
        for suffix in ("-wal", "-shm"):
            Path(f"{DB_PATH}{suffix}").unlink(missing_ok=True)
        copy_database(backup, DB_PATH)
        STATE["read_only"] = f"The upgrade to Wally 2.0 failed ({error}). Your data was put back as it was, and Wally is read-only until this is fixed. The copy is in {backup}."
