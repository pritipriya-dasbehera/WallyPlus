"""Dates, amounts, references and names. Everything here is a pure function, so it is easy to test.

Changing this file runs the tests of every plugin, because they all rely on it.
Nothing here guesses: a text that could mean two things gives None, or is reported by the caller.
"""
import hashlib
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

_MAX_TEXT = 60  # no amount or date is longer; this keeps every pattern below fast

# ---------- amounts ----------

# Unicode minus signs and dashes become "-", odd spaces become spaces.
_TRANS = str.maketrans({"\u2212": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\ufe63": "-", "\uff0d": "-",
                        "\u00a0": " ", "\u2009": " ", "\u202f": " ", "\u2007": " ", "\u200b": ""})
_CURRENCY = re.compile(r"(?i)(?<![a-z])(?:inr|rs\.?|usd|eur|gbp)(?![a-z])|[₹$€£]")
_AMOUNT = re.compile(r"(?i)^(?P<l>[-+(]*)\s*(?:(?P<ls>dr|cr)\.?\s*)?(?P<n>[\d.,]+)\s*(?P<r>[-+)]*)\s*(?:\(?(?P<rs>dr|cr)\)?\.?)?$")
# Commas may only group digits the Western way (1,234,567) or the Indian way (12,34,567). Never a decimal comma.
_EN = re.compile(r"^(?:(?:\d+|\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})+,\d{3})(?:\.\d+)?|\.\d+)$")
_EU = re.compile(r"^(?:(?:\d+|\d{1,3}(?:\.\d{3})+)(?:,\d+)?|,\d+)$")
_EN_CLEAR = re.compile(r"^(?:\d+|\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})+,\d{3})?\.\d{1,2}$")
_EU_CLEAR = re.compile(r"^(?:\d+|\d{1,3}(?:\.\d{3})+),\d{1,2}$")


def parse_amount_ex(text, style: str = "en") -> tuple[Decimal, str] | None:
    """The amount and the evidence about its direction: `dr`, `cr`, `neg` (minus or brackets), `pos` (explicit plus)
    or empty. None if it is not an amount. `style` is `en` (comma groups digits, dot is the decimal point,
    which also covers Indian grouping) or `eu` (dot groups digits, comma is the decimal point).
    The value is signed: negative for Dr, minus and brackets.
    A number made of several parts, like `12 250.00`, is refused, so two cells are never joined into one amount."""
    if text is None or isinstance(text, bool):
        return None
    if isinstance(text, (int, float, Decimal)):
        v = Decimal(str(text))
        return v, ("neg" if v < 0 else "")
    s = str(text).translate(_TRANS)
    if len(s) > _MAX_TEXT:
        return None
    s = _CURRENCY.sub(" ", s).strip()
    m = _AMOUNT.match(s)
    if not m:
        return None
    n = m["n"]
    if not (_EU if style == "eu" else _EN).match(n):
        return None
    if style == "eu":
        n = n.replace(".", "").replace(",", ".")
    else:
        n = n.replace(",", "")
    try:
        value = Decimal(n)
    except InvalidOperation:
        return None
    side = (m["ls"] or m["rs"] or "").lower()
    neg = "-" in m["l"] or "-" in m["r"] or "(" in m["l"] or ")" in m["r"]
    mark = side if side else ("neg" if neg else ("pos" if "+" in m["l"] + m["r"] else ""))
    if side == "dr" or neg:
        value = -value
    return value, mark


def parse_amount(text, style: str = "en") -> Decimal | None:
    """`1,23,456.78`, `(500.00)`, `500.00-`, `−500`, `500 Dr`, `INR250.00` and `₹ 1,000 Cr` to a signed Decimal.
    Negative means brackets, a minus sign or Dr. None if it is not an amount, or the commas do not group digits."""
    r = parse_amount_ex(text, style)
    return None if r is None else r[0]


def amount_style(cells) -> tuple[str, bool]:
    """`en` or `eu` for a whole file, from its amount cells, and whether both styles appear (then the
    caller should warn). A cell like `12,50` or `1.234,56` can only be `eu`; `1,234.50` only `en`."""
    en = eu = False
    for c in cells:
        s = _CURRENCY.sub(" ", str(c or "").translate(_TRANS))
        if len(s) > _MAX_TEXT:
            continue
        m = _AMOUNT.match(s.strip())
        if not m:
            continue
        en = en or bool(_EN_CLEAR.match(m["n"]))
        eu = eu or bool(_EU_CLEAR.match(m["n"]))
    return ("eu" if eu and not en else "en"), (en and eu)


_OUT = {"dr", "debit", "d", "withdrawal", "sent", "debited", "out"}
_IN = {"cr", "credit", "c", "deposit", "received", "credited", "in"}


def direction_of(text) -> str | None:
    """`in` or `out` from a type column that holds exactly Dr/Cr, D/C, Debit/Credit, Sent/Received or
    Withdrawal/Deposit. None for anything else: `UPI`, `POS`, `Credit Card`, `Payment`, `Interest Paid` say nothing
    about the direction."""
    s = re.sub(r"[^a-z]", "", str(text or "").strip().lower()[:40])
    if s in _OUT:
        return "out"
    if s in _IN:
        return "in"
    return None


def text_direction(raw) -> str | None:
    """`out` for a description that starts with `Paid to`, `in` for one that starts with `Received from`."""
    s = str(raw or "").strip().lower()[:40]
    if re.match(r"paid\s+to\b", s):
        return "out"
    if re.match(r"received\s+from\b", s):
        return "in"
    return None


PLACEHOLDERS = {"-", "--", "\u2014", "nil", "na", "n/a", "."}  # what some banks print in an empty amount cell


def is_placeholder(text) -> bool:
    return str(text or "").strip().lower() in PLACEHOLDERS


# An amount in text: two decimals (`250.00`, `1,250.00`), or any number right after a currency (`Rs.250`, `Rs 250`, `INR 1,250`,
# `₹250`). Not a date, a time, a reference, or a percentage (`2.75%`), and not part of a word or a version (`v2.10`).
_AMOUNT_TEXT = re.compile(
    r"(?i)(?<![\w.,])(?:(?:rs|inr)\.?\s*|[₹$€£]\s*)\d[\d,]*(?:\.\d+)?(?![\d%]|\.\d|:\d)"
    r"|(?<![\w.,])(?<!:)\d[\d,]*\.\d{2}(?![\d%]|\.\d|:\d)")


def has_amount_text(text) -> bool:
    """Does free text contain something that looks like an amount with two decimals?"""
    return bool(_AMOUNT_TEXT.search(str(text or "")[:2000]))


# ---------- dates ----------

_NUM_DATE = re.compile(r"^(\d{1,4})[/\-.](\d{1,2})[/\-.](\d{1,4})$")
_DMY_TEXT = re.compile(r"^(\d{1,2})[\s\-/.]*([A-Za-z]{3,9})\.?[\s\-/.,]*(\d{2,4})$")
_MDY_TEXT = re.compile(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})$")
# A time after the date, with a space, comma, "at", "@", a dash or T between: `10:30`, `at 10:30`, `, 10:30 AM`.
_TIME = re.compile(r"(?i)(?:\s*(?:,|@|\bat\b|[-–]|T)\s*|\s+)\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?\s*(?:[ap]\.?m\.?)?"
                   r"\s*(?:Z|[+-]\d{2}:?\d{2}|[a-z]{2,4})?$")
ORDERS = ("dmy", "mdy", "ymd")


def _year(y: str) -> int:
    return int(y) if len(y) == 4 else 2000 + int(y)


def _month(name: str) -> int | None:
    return _MONTHS.get(name[:3].lower())


def parse_date(text, order: str = "dmy") -> date | None:
    """Most statement date formats. `order` says how an all-numeric date reads: `dmy`, `mdy`, or `ymd` for two-digit
    years that come first (`25/03/07`). A date that starts with four digits is always year first. A time after
    the date is ignored. An Excel date number such as `45720` is not a date here."""
    if text is None or text == "":
        return None
    if isinstance(text, date):
        return text
    s = str(text).strip()
    if len(s) > _MAX_TEXT:
        return None
    s = _TIME.sub("", s).strip()
    try:
        m = _NUM_DATE.match(s)
        if m:
            a, b, c = m.groups()
            if len(a) == 4:
                return date(int(a), int(b), int(c))
            if order == "ymd":
                return date(_year(a), int(b), int(c)) if len(a) == 2 and len(c) <= 2 else None
            if len(c) in (2, 4):
                d, mo = (int(b), int(a)) if order == "mdy" else (int(a), int(b))
                return date(_year(c), mo, d)
            return None
        m = _DMY_TEXT.match(s)
        if m and _month(m[2]):
            return date(_year(m[3]), _month(m[2]), int(m[1]))
        m = _MDY_TEXT.match(s)
        if m and _month(m[1]):
            return date(int(m[3]), _month(m[1]), int(m[2]))
    except ValueError:
        return None
    return None


def _monotone(days: list[date]) -> bool:
    return all(a <= b for a, b in zip(days, days[1:])) or all(a >= b for a, b in zip(days, days[1:]))


def _sane(days: list[date]) -> bool:
    """A statement covers a few months, not many years, and nothing in it is in the future."""
    return bool(days) and (max(days) - min(days)).days <= 3 * 366 and max(days) <= date.today() + timedelta(days=7)


def detect_date_order(samples, period: tuple[date | None, date | None] = (None, None)) -> tuple[str, bool]:
    """How all-numeric dates read, from every date in the file: `(order, ambiguous)`.
    An order that fails to read a date is dropped; so is one that spreads the dates over many years, puts them in the
    future or outside the printed period. If more than one order is left, nothing in the file decides it:
    the answer is ambiguous, and the caller must report it. The sort order of the rows only supports a choice
    (it picks the default); it never decides alone."""
    samples = [str(s) for s in samples if s not in (None, "")]
    numeric = [s for s in samples if (m := _NUM_DATE.match(_TIME.sub("", s.strip()).strip())) and len(m[1]) != 4]
    if not numeric:
        return "dmy", False  # the order does not matter: every date is textual or starts with the year
    alive = [o for o in ORDERS if all(parse_date(s, o) for s in numeric)]
    if any(m[1] and len(m[1]) == 4 for m in (_NUM_DATE.match(_TIME.sub("", s.strip()).strip()) for s in samples) if m):
        alive = [o for o in alive if o == "ymd"] or alive  # other dates in the file show that the year comes first
    if not alive:
        return "dmy", False  # some cells are not dates at all; the caller reports those rows
    days = lambda o: [d for d in (parse_date(s, o) for s in samples) if d]
    if len(alive) > 1:
        alive = [o for o in alive if _sane(days(o))] or alive
    start, end = period
    if start and end and len(alive) > 1:
        fits = [o for o in alive if all(start - timedelta(days=5) <= d <= end + timedelta(days=5) for d in days(o))]
        alive = fits or alive
    if len(alive) == 1:
        return alive[0], False
    ordered = [o for o in alive if _monotone(days(o))]
    return (ordered[0] if len(ordered) == 1 else "dmy" if "dmy" in alive else alive[0]), True


# ---------- references ----------

_UPI_REF = re.compile(r"(?<!\d)\d{12}(?!\d)")


def extract_refs(*texts) -> list[str]:
    """The 12-digit UPI references in the given texts, without repeats, in order."""
    out: list[str] = []
    for t in texts:
        for r in _UPI_REF.findall(str(t or "")[:5000]):
            if r not in out:
                out.append(r)
    return out


# ---------- names ----------

_NOISE = {"upi", "dr", "cr", "p2a", "p2m", "p2p", "neft", "imps", "rtgs", "pos", "ecom", "atm", "ach", "nach", "ecs",
          "mob", "ib", "by", "to", "from", "transfer", "payment", "paid", "via", "txn", "ref", "no", "debit",
          "credit", "purchase", "trf", "cash", "withdrawal", "mmt", "inft", "bil", "bill", "pay"}
_PREFIXED = re.compile(r"(?i)^(upi|neft|imps|rtgs|pos|ach|nach|ecs|mmt|inft|ib|mob)[\-:]")


def _is_code(tok: str) -> bool:
    """A reference, card or account fragment: six or more characters that include a digit, or a masked number."""
    return bool(re.search(r"\d", tok) and len(tok) >= 6) or bool(re.search(r"(?i)[x*]{3,}", tok))


def _tidy(seg: str) -> str:
    words = [w for w in seg.split() if not _is_code(w)]
    while words and words[0].lower().strip(".:") in _NOISE:
        words.pop(0)
    return " ".join(words).strip(" -.,:;")


def clean_name(raw) -> str:
    """A readable payee from a bank's narration, e.g. `UPI/DR/412345678901/SWIGGY/x@bank` becomes `Swiggy`.
    The caller keeps the original text; this is only for the name field."""
    text = re.sub(r"\s+", " ", str(raw or "")[:2000]).strip()
    if not text:
        return ""
    if _PREFIXED.match(text):
        parts = re.split(r"[/|]|(?<=\w)-(?=\w)", text)
    elif "/" in text:
        parts = re.split(r"[/|]", text)
    else:
        parts = [text]
    name = ""
    for p in parts[:40]:
        p = p.strip()
        if "@" in p or p.lower() in _NOISE or not re.search(r"[A-Za-z]", p):
            continue
        name = _tidy(p)
        if name:
            break
    # Nothing left but noise words (a plain "ATM cash withdrawal"): keep the words, drop the numbers.
    name = name or " ".join(w for w in text.split() if not _is_code(w)) or text
    if name.isupper() or name.islower():
        name = name.title()
    return name[:60]


# ---------- rows that are not transactions ----------

_OPENING = re.compile(r"(?i)(opening\s+bal(ance)?|(balance\s+|bal\s+)?b/?f|(balance\s+)?brought\s+forward)")
_CLOSING = re.compile(r"(?i)(closing\s+bal(ance)?|(balance\s+|bal\s+)?c/?f|(balance\s+)?carried\s+forward)")
_TOTAL = re.compile(r"(?i)((grand\s+|sub\s*|page\s+|statement\s+|transaction\s+)?totals?|total\s+transactions?)")


def summary_kind(text) -> str | None:
    """`opening`, `closing` or `total` when the WHOLE text of a row is one of those lines. A payee that only starts
    with the same words (`TOTAL ENERGIES`, `CF Fitness Club`) is a transaction."""
    s = re.sub(r"\s+", " ", str(text or "")[:100]).strip().strip(":-.").strip()
    if _OPENING.fullmatch(s):
        return "opening"
    if _CLOSING.fullmatch(s):
        return "closing"
    if _TOTAL.fullmatch(s):
        return "total"
    return None


# ---------- details found in the text above the table ----------

_ACCT = re.compile(r"(?i)(?:\ba/?c\b|\baccount\b|\bacct\b|\bcard\b)(?:\s*(?:no|number|num|#))?\.?\s*[:\-]?\s*([x*\d][x*\d ]{2,30})")


def account_hint(text: str) -> str:
    """The last 4 digits of an account or card number printed above the table, or empty.
    Something that reads as a date is never an account number."""
    for line in (text or "")[:20000].splitlines():
        for m in _ACCT.finditer(line[:300]):
            cand = m[1].rstrip()
            if parse_date(cand) or re.match(r"^\d{1,2} \d{1,2} \d{2,4}$", cand):
                continue
            tail = re.search(r"(\d{4})$", cand)
            if tail:
                return tail[1]
    return ""


_D = r"(\d{1,2}[/\-. ](?:\d{1,2}|[A-Za-z]{3,9})[/\-. ,]{0,2}\d{2,4}|\d{4}-\d{2}-\d{2})"
_PERIOD = re.compile(rf"(?i)(?:\bfrom\b|period[^\n]{{0,30}}?)\s*:?\s*{_D}\s*(?:to|till|until|-|–)\s*:?\s*{_D}")


def find_period(text: str) -> tuple[date | None, date | None]:
    """The statement period printed in the text, as two dates, or (None, None). All-numeric dates are read
    day first here; the caller compares them with the rows before trusting them."""
    m = _PERIOD.search((text or "")[:20000])
    if not m:
        return None, None
    a, b = parse_date(m[1].strip()), parse_date(m[2].strip())
    return (a, b) if a and b else (None, None)


_BAL = re.compile(r"([-(]?\s*\d[\d,]*\.\d+\s*\)?\s*(?:\(?(?:dr|cr)\)?)?)", re.I)


def find_balance(text: str, label: str) -> Decimal | None:
    """The first amount with decimals that follows a label such as `opening balance` on the same line, or None."""
    lab = re.compile(rf"(?i)\b{label}\b")
    for line in (text or "")[:200000].splitlines():
        line = line[:300]
        m = lab.search(line)
        if m:
            rest = line[m.end():]
            a = _BAL.search(rest)
            if a and (v := parse_amount(a[1])) is not None:
                return v
            # An amount with no decimals (a spreadsheet's 10000) only when it is all that follows the label
            b = re.match(r"[\s:\-]*([-(]?\d[\d,]*\)?(?:\s*\(?(?:dr|cr)\)?)?)\s*$", rest, re.I)
            if b and (v := parse_amount(b[1])) is not None:
                return v
    return None


def header_signature(cells) -> str:
    """A hash of a normalised header row, to recognise the same layout again."""
    norm = "|".join(re.sub(r"[^a-z0-9]", "", str(c).lower()) for c in cells if str(c).strip())
    return hashlib.sha256(norm.encode()).hexdigest()[:32]
