"""Demo mode (DEMO=true): a household of two with about two years of believable spending.

Recurring bills and salaries are real rules, turned into transactions by the same engine
that runs in production. Nothing is kept: the database is made fresh on every start.
"""
import base64
import random
import calendar
from datetime import date, timedelta
from decimal import Decimal
from dateutil.relativedelta import relativedelta
from sqlmodel import Session, select

from . import database
from .models.app import AppConfig
from .models.people import Person
from .models.transactions import Transaction
from .models.recurring_transactions import RecurringTransaction
from .models.money import ImportRule
from .models.budget import Budget
from .models.accounts import Account, Transfer
from .models.friends import Friend, Settlement
from .models.details import Attachment, EntryLink, Reference
from .models.transactions import Transaction as Tx
from .models.tags import Tag
from .services import entries
from .services.engine import run_all
from .services.ledger import resolve_owner
from .util import today as household_today

def _money(value: float) -> Decimal:
    return Decimal(str(round(value, 2)))

def _demo_png(width: int = 240, height: int = 160) -> bytes:
    """A small invented picture (a striped receipt), made here so the demo needs no image file."""
    import struct, zlib
    rows = b"".join(b"\x00" + b"".join((b"\xf4\xf1\xe8" if (x // 6 + y // 5) % 2 else b"\xdd\xd6\xc4") if 20 < x < width - 20 and 14 < y < height - 14 else b"\xff\xff\xff" for x in range(width)) for y in range(height))
    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")

# A 96 x 64 JPEG of the same invented receipt, for its thumbnail (the browser makes real ones when a photo is uploaded)
_DEMO_THUMB = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAA0JCgsKCA0LCgsODg0PEyAVExISEyccHhcgLikxMC4pLSwzOko+MzZGNywtQFdBRkxOUlNSMj5aYVpQYEpRUk//2wBDAQ4ODhMREyYVFSZPNS01T09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT0//wAARCABAAGADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD06iiuU1vSpLnVp5luIEDbeG3ZHygdhTVuoHV0Vwv9hzf8/Vt/4/8A/E0f2HN/z9W3/j//AMTTtHuLU7qiuF/sOb/n6tv/AB//AOJo/sOb/n6tv/H/AP4mi0e4andUVzmk2Vva2rR3VwC5ckeXnGMD1FXfL0//AJ7yfl/9aobKsa1FZPl6f/z3k/L/AOtR5en/APPeT8v/AK1K4WNaisyKOxEyFJpC24YBHU/lWnTTuIKpXEm2dh9h83p8+3rx9Ku1VmS8MpMMqKnYEf8A1qGCIPN/6hn/AI7/APWo83/qGf8Ajv8A9apPL1D/AJ7x/l/9ajy9Q/57x/l/9apGR+b/ANQz/wAd/wDrUeb/ANQz/wAd/wDrVJ5eof8APeP8v/rUeXqH/PeP8v8A61AEfm/9Qz/x3/61Hm/9Qz/x3/61SeXqH/PeP8v/AK1Hl6h/z3j/AC/+tQBH5v8A1DP/AB3/AOtR5v8A1DP/AB3/AOtUnl6h/wA94/y/+tR5eof894/y/wDrUANjkzKg/s/Z8w+bb09+lX6qJHfCRS80ZXIyAOo/KrdUgYVn3SWZuGM0rq/GQB7fStCqVxJtnYfYfN6fPt68fShgit5en/8APeT8v/rUeXp//PeT8v8A61S+b/1DP/Hf/rUeb/1DP/Hf/rVIyLy9P/57yfl/9ajy9P8A+e8n5f8A1ql83/qGf+O//Wo83/qGf+O//WoAi8vT/wDnvJ+X/wBajy9P/wCe8n5f/WqXzf8AqGf+O/8A1qPN/wCoZ/47/wDWoAi8vT/+e8n5f/Wo8vT/APnvJ+X/ANapfN/6hn/jv/1qPN/6hn/jv/1qAGxR2ImQpNIW3DAI6n8q06oRyZlQf2fs+YfNt6e/Sr9UhMKqzJeGUmGVFTsCP/rVaopiKXl6h/z3j/L/AOtR5eof894/y/8ArVdopWHcpeXqH/PeP8v/AK1Hl6h/z3j/AC/+tV2iiwXKXl6h/wA94/y/+tR5eof894/y/wDrVdoosFyl5eof894/y/8ArUeXqH/PeP8AL/61XaKLBcqJHfCRS80ZXIyAOo/KrdFFMR//2Q=="
)

def _demo_pdf() -> bytes:
    """A one-page invented bill, as a minimal PDF."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
               None, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    text = b"BT /F1 14 Tf 20 150 Td (Invented demo bill) Tj 0 -24 Td (Total 42.00) Tj ET"
    objects[3] = b"<< /Length %d >>\nstream\n" % len(text) + text + b"\nendstream"
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start)

def _demo_details(db: Session, rng, today: date):
    """References, a longer note, a link between two entries, and two attached bills, all invented."""
    recent = db.exec(select(Tx).where(Tx.date <= today, Tx.type == "expense").order_by(Tx.date.desc(), Tx.created_date.desc()).limit(40)).all()
    if len(recent) < 6:
        return
    big = [t for t in recent if t.amount >= 20]
    pick = (big + recent)[:6]
    db.add(Reference(target_kind="transaction", target_id=pick[0].id.hex, value="TXN-2041-8830", norm=entries.norm_ref("TXN-2041-8830"), label="Bank"))
    db.add(Reference(target_kind="transaction", target_id=pick[0].id.hex, value="318204557712", norm="318204557712", label="UPI"))
    db.add(Reference(target_kind="transaction", target_id=pick[1].id.hex, value="CHQ 004217", norm=entries.norm_ref("CHQ 004217"), label="Cheque"))
    pick[1].note = "Paid on delivery.\nThe box was dented, so I asked for a replacement.\nSupport case 77-1204 is still open."
    db.add(pick[1])
    # Two entries of one order
    db.add(EntryLink(a_kind="transaction", a_id=pick[2].id.hex, b_kind="transaction", b_id=pick[5].id.hex, note="Same order"))
    for entry, name, data, mime in [(pick[3], "receipt.png", _demo_png(), "image/png"), (pick[4], "bill.pdf", _demo_pdf(), "application/pdf")]:
        row = Attachment(target_kind="transaction", target_id=entry.id.hex, filename=name, mime=mime, size=len(data))
        row.width, row.height = entries.image_size(data, mime)
        path = entries.file_path(row.id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if mime == "image/png":
            path.with_name(path.name + ".thumb").write_bytes(_DEMO_THUMB)
        db.add(row)
    db.commit()

def _demo_friends(db: Session, today: date, account_id, person_id):
    """Three invented friends: a dinner shared four ways (one repaid in full, one in part, one still open), a trip they
    paid for, and a loan. Only the user's own share is the transaction amount."""
    mia, leo, zoe = (Friend(name=n, color=c) for n, c in [("Mia", 2), ("Leo", 5), ("Zoe", 8)])
    for friend in (mia, leo, zoe):
        db.add(friend)
    db.flush()
    # In this month, so the finished months (and the reports made from them) are as they were
    day = max(today - timedelta(days=2), today.replace(day=1))
    dinner = Transaction(name="Birthday dinner", category="Food", amount=Decimal("30.00"), type="expense", date=day, person_id=person_id,
                         friend_shares={mia.id: 3000, leo.id: 3000, zoe.id: 3000}, account_id=account_id, created_by=person_id)
    taxi = Transaction(name="Taxi home, paid by Leo", category="Travel", amount=Decimal("8.50"), type="expense", date=day, person_id=person_id,
                       paid_by_friend=leo.id, created_by=person_id)
    db.add(dinner)
    db.add(taxi)
    db.flush()
    full = Transfer(date=day, amount=Decimal("30.00"), from_friend=mia.id, to_account=account_id, note="Dinner")
    part = Transfer(date=day, amount=Decimal("12.00"), from_friend=leo.id, to_account=account_id, note="Part of dinner")
    loan = Transfer(date=day, amount=Decimal("8.50"), from_account=account_id, to_friend=leo.id, note="Taxi")
    for row in (full, part, loan):
        db.add(row)
    db.flush()
    db.add(Settlement(transfer_id=full.id, transaction_id=dinner.id.hex, friend_id=mia.id, cents=3000))
    db.add(Settlement(transfer_id=part.id, transaction_id=dinner.id.hex, friend_id=leo.id, cents=1200))
    db.add(Settlement(transfer_id=loan.id, transaction_id=taxi.id.hex, friend_id=leo.id, cents=850))
    db.commit()

def _demo_statement(db: Session, today: date, account_id):
    """One invented statement waiting in the scratch pad. Nothing in it counts until it is added."""
    from .models.statements import Statement, StatementRow
    first = today.replace(day=1) - relativedelta(months=1)
    st = Statement(filename="demo-statement.csv", sha256="demo", kind="csv", size=0, account_id=account_id, parser="generic", parser_version="3", status="review",
                   period_from=first, period_to=first + relativedelta(days=27), warnings=[], info={"source": "Generic reader", "balance": {"status": "not_checked", "verified": 0, "total": 3, "breaks": [], "rest_ok": False}})
    db.add(st)
    for i, (name, raw, amount, direction, cat) in enumerate([("Corner Cafe", "UPI/DR/412345678901/CORNER CAFE/cafe@ybl", "6.50", "out", "Food"), ("Bright Books", "UPI/DR/412345678902/BRIGHT BOOKS/books@ybl", "18.00", "out", ""), ("Acme Payroll", "NEFT-ACME PAYROLL", "900.00", "in", "")]):
        d = first + relativedelta(days=3 + i * 5)
        db.add(StatementRow(statement_id=st.id, position=i, raw=raw, raw_name=name, direction=direction, direction_source="columns", file_date=d, file_amount=Decimal(amount),
                            date=d, name=name, amount=Decimal(amount), type="income" if direction == "in" else "expense", category=cat, account_id=account_id,
                            import_ref=f"demo{i}", status="new", action="add" if cat else "", filled={"category": "rule"} if cat else {}))
    db.commit()

def _demo_suggestion(db: Session):
    """One invented suggestion for an entry without a note, as AI help would leave it. AI itself stays off in the demo."""
    from .models.ai import Suggestion
    tx = db.exec(select(Transaction).where(Transaction.note == "").order_by(Transaction.date.desc())).first()
    if tx:
        db.add(Suggestion(target_kind="transaction", target_id=tx.id.hex, changes={"fields": {"note": "Checked against the receipt"}, "base": {"note": ""}}, reason="An example suggestion."))
        db.commit()

def generate_demo():
    db_path = database.DB_PATH

    # Safety check: refuse to run demo mode if a real database already exists
    if db_path.exists():
        print("\n" + "=" * 60)
        print("ERROR: Cannot start in DEMO mode.")
        print(f"An existing database was found at: {db_path.resolve()}")
        print("This may contain real data that would be permanently lost.")
        print("Remove the database file manually or unset DEMO=true.")
        print("=" * 60 + "\n")
        raise SystemExit(1)

    database.create_db_and_tables()
    rng = random.Random(20261024)
    today = household_today()
    # About two years, and always all of last year, so "this year against the same days of last
    # year" has something to compare with on any day
    start = min(today.replace(day=1) - relativedelta(months=21), date(today.year - 1, 1, 1))

    with Session(database.engine) as db:
        alex, ana = Person(name="Alex", position=0, color=6), Person(name="Ana", position=1, color=2)
        db.add_all([alex, ana])
        db.add(AppConfig(key="ONBOARDED", value="1"))
        db.commit()
        db.refresh(alex)
        db.refresh(ana)
        A, N = alex.id, ana.id
        ids = [A, N]

        def owner(person, payer=None):
            return {"person_id": person, "paid_by": payer}

        def add(on: date, name: str, category: str, amount: float, person=None, payer=None, tags=None, type="expense"):
            data = {"name": name, "category": category, "amount": _money(amount), "type": type, "tags": tags or [], "date": on, **owner(person, payer)}
            if person is None and type == "expense" and payer is None:
                data["paid_by"] = rng.choice(ids)
            data = resolve_owner(db, data, None, ids)
            db.add(Transaction(**data, created_by=person if person is not None else data.get("paid_by")))

        def rule(name, category, amount, person, day_start, frequency="monthly", interval=1, end=None, type="expense", payer=None, about=False):
            data = {"name": name, "category": category, "amount": _money(amount), "type": type, "startDate": day_start,
                    "endDate": end, "frequency": frequency, "interval": interval, "about": about, "tags": [], **owner(person, payer)}
            data = resolve_owner(db, data, None, ids)
            db.add(RecurringTransaction(**data))

        def on_day(year, month, day):
            return date(year, month, min(day, calendar.monthrange(year, month)[1]))

        s = start
        price_change = (today.replace(day=1) - relativedelta(months=7))
        spotify_change = (today.replace(day=1) - relativedelta(months=14))
        rule("Alex salary", "Income", 2450, A, on_day(s.year, s.month, 1), type="income")
        rule("Ana salary", "Income", 2780, N, on_day(s.year, s.month, 2), type="income")
        rule("Rent", "Rent", 1250, None, on_day(s.year, s.month, 1), payer=A)
        rule("Digi Fibra", "Utilities", 45, None, on_day(s.year, s.month, 5), payer=A)
        rule("Spotify", "Entertainment", 9.99, A, on_day(s.year, s.month, 9), end=on_day(spotify_change.year, spotify_change.month, 8))
        rule("Spotify", "Entertainment", 10.99, A, on_day(spotify_change.year, spotify_change.month, 9))
        rule("Simyo", "Utilities", 20, A, on_day(s.year, s.month, 12))
        rule("Netflix", "Entertainment", 11.99, None, on_day(s.year, s.month, 27), payer=N, end=on_day(price_change.year, price_change.month, 26))
        rule("Netflix", "Entertainment", 13.99, None, on_day(price_change.year, price_change.month, 27), payer=N)
        rule("DiR Gym", "Healthcare", 39, A, on_day(s.year, s.month, 28))
        rule("Pepephone", "Utilities", 24, N, on_day(s.year, s.month, 30))
        swim = today - timedelta(days=50)
        rule("Swimming lessons", "Healthcare", 32, N, swim, frequency="weekly", interval=2, end=swim + timedelta(weeks=30))
        insurance = today.replace(day=14) - relativedelta(months=11)
        rule("Car insurance", "Utilities", 384, None, insurance, frequency="yearly", payer=A)
        db.commit()

        cursor = start
        while cursor <= today:
            y, m = cursor.year, cursor.month
            last = min(calendar.monthrange(y, m)[1], today.day if (y, m) == (today.year, today.month) else 31)
            def day(d):
                return date(y, m, d)
            if rng.random() < .45 and 15 <= last:
                add(day(15), "Ana freelance", "Income", round(rng.uniform(250, 700) / 10) * 10, N, type="income")
            if m == 12 and 19 <= last:
                add(day(19), "Alex bonus", "Income", 1100, A, type="income")
            if 13 <= last:
                add(day(13), "Holaluz", "Utilities", rng.uniform(88, 128) if (m <= 3 or m >= 11) else rng.uniform(46, 78), A)
            if m % 2 == 0 and 18 <= last:
                add(day(18), "Aigües de Barcelona", "Utilities", rng.uniform(28, 42), N)
            if m in (3, 9) and 11 <= last:
                add(day(11), "Clínica Dental Sants", "Healthcare", 75, N)
            for d in range(1, last + 1):
                current = day(d)
                weekend = current.weekday() >= 5
                if rng.random() < (.55 if weekend else .27):
                    name = rng.choice(["Mercadona", "Mercadona", "Mercadona", "Lidl", "Lidl", "Bon Preu", "Bon Preu", "Carrefour", "Fruiteria Rosa"])
                    add(current, name, "Groceries", rng.uniform(42, 118) if weekend else rng.uniform(11, 52), rng.choice(ids))
                if rng.random() < .33:
                    if current.weekday() in (4, 5) and rng.random() < .55:
                        add(current, rng.choice(["Bar Pinotxo", "Honest Greens", "La Pubilla", "Glovo"]), "Food", rng.uniform(26, 68), None if rng.random() < .35 else rng.choice(ids))
                    else:
                        add(current, rng.choice(["Café Nómada", "Forn Sant Jordi", "Satan's Coffee"]), "Food", rng.uniform(3.2, 11.5), rng.choice(ids), tags=["coffee"])
                if rng.random() < .075:
                    name = rng.choice(["Decathlon", "Zara", "Amazon", "IKEA", "FNAC"])
                    add(current, name, "Shopping", rng.uniform(14, 118), rng.choice(ids), tags=["sport"] if name == "Decathlon" else [])
                if rng.random() < .035:
                    add(current, "Cinesa" if rng.random() < .6 else "Razzmatazz", "Entertainment", rng.uniform(16, 48), None if rng.random() < .6 else A)
                if rng.random() < .045:
                    add(current, "Farmacia Central", "Healthcare", rng.uniform(6, 28), rng.choice(ids))
                if rng.random() < .05:
                    name = rng.choice(["Correos", "Barbería Gràcia", "Gift"])
                    add(current, name, "Miscellaneous", rng.uniform(5, 40), rng.choice(ids), tags=["gift"] if name == "Gift" else [])
            if m == 12:
                for d in (5, 8, 11, 14, 17, 21):
                    if d <= last:
                        add(day(d), rng.choice(["Amazon", "FNAC", "El Corte Inglés"]), "Shopping", rng.uniform(35, 160), rng.choice(ids), tags=["gift"])
                if 23 <= last:
                    add(day(23), "Renfe", "Travel", 186, None, tags=["holiday"])
            if m == 8 and 9 <= last:
                add(day(8), "Vueling", "Travel", 420, None, tags=["holiday"])
                add(day(9), "Airbnb Menorca", "Travel", 690, None, tags=["holiday"])
            if m == 4 and 18 <= last:
                add(day(17), "Renfe", "Travel", 128, None, tags=["holiday"])
                add(day(18), "Hotel Girona", "Travel", 240, None, tags=["holiday"])
            cursor = (cursor + relativedelta(months=1)).replace(day=1)
        db.commit()

        # The engine makes every rule's transactions up to today, as it does every night
        run_all(db, today)

        for name in ("coffee", "sport", "gift", "holiday"):
            if not db.get(Tag, name):
                db.add(Tag(name=name))

        # Import rules to look at
        for position, (match, category, person, learned) in enumerate([("MERCADONA", "Groceries", N, True), ("NETFLIX", "Entertainment", None, False),
                                                                        ("HOLALUZ", "Utilities", A, True), ("DECATHLON", "Shopping", A, False), ("GLOVO", "Food", None, True)]):
            db.add(ImportRule(match=match, category=category, person_id=person, learned=learned, position=position, uses=rng.randint(8, 80)))

        # Limits, set three months ago, so the Budget opens working and its past months have them too
        since = (today.replace(day=1) - relativedelta(months=3)).strftime("%Y-%m")
        for category, period, amount in [("", "month", "2700"), ("Groceries", "month", "600"), ("Utilities", "month", "200"), ("Shopping", "month", "120"),
                                         ("Food", "month", "120"), ("Entertainment", "month", "60"), ("Travel", "year", "1600")]:
            db.add(Budget(category=category, period=period, amount=Decimal(amount), since=since))
        db.commit()

        # Accounts: balances known from the start of the month six months ago. Entries from then on are
        # spread over them, the older ones have none (they cannot change a balance anyway)
        since_day = today.replace(day=1) - relativedelta(months=6)
        bank = Account(name="Santander", kind="bank", last4="4821", balance=Decimal("3250.00"), balance_date=since_day, position=0)
        cash = Account(name="Cash", kind="cash", balance=Decimal("140.00"), balance_date=since_day, position=1)
        card = Account(name="Visa", kind="card", last4="7305", balance=Decimal("-180.00"), balance_date=since_day, position=2)
        savings = Account(name="Savings", kind="bank", balance=Decimal("8400.00"), balance_date=since_day, position=3)
        db.add_all([bank, cash, card, savings])
        db.commit()
        for row in db.exec(select(Tx).where(Tx.date >= since_day)).all():
            if row.type == "income" or row.recurringID:
                row.account_id = bank.id
            elif row.category in ("Groceries", "Food") and row.amount < 20:
                row.account_id = cash.id
            else:
                row.account_id = rng.choice([card.id, card.id, bank.id])
            db.add(row)
        for rule_row in db.exec(select(RecurringTransaction)).all():
            rule_row.account_id = bank.id
            db.add(rule_row)
        # A cash withdrawal, a monthly saving and the card paid off: moves between accounts, never spending or income
        month = since_day
        while month <= today:
            for day_of, amount, source, target, note in [(3, 150, bank, cash, "Cash withdrawal"), (4, 250, bank, savings, "Monthly saving"), (28, 420, bank, card, "Card payment")]:
                on = on_day(month.year, month.month, day_of)
                if on > since_day and on <= today:
                    db.add(Transfer(date=on, amount=Decimal(amount), from_account=source.id, to_account=target.id, note=note))
            month = (month + relativedelta(months=1)).replace(day=1)
        db.commit()
        _demo_details(db, rng, today)
        _demo_friends(db, today, bank.id, A)
        _demo_statement(db, today, bank.id)
        _demo_suggestion(db)

    print(f"✅ Demo database created in {db_path.resolve()}.")
