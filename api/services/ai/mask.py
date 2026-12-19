"""Removes private details from free text before it leaves the server.

Only free text (payee names, descriptions) goes through here: the amount, date and direction are
sent as separate fields, so the text does not need its numbers. The rules are simple on purpose, and
when in doubt they hide more:

1. Normalise (Unicode spaces and dashes to plain ones, control characters out) and cut to the length
   limit, both before any masking.
2. Every email and every `name@handle` goes, name part included.
3. Every group of digits with 4 or more digits in all goes, however it is split by single spaces,
   dots, commas, hyphens, slashes, brackets, colons, underscores, bars, plus, equals signs or mask characters (X, *, #).
4. Every word that mixes letters with 4 or more digits goes.
5. Only complete valid dates (not right after a label such as a/c or ref) and a lone year 1900-2099 stay.
6. Words joined by hyphens, slashes or underscores are judged one by one.

Each distinct hidden value gets a short made-up id (`<num1>`), the same one every time within one
Masker. The map back stays in memory and is never sent. Matching is linear in the text length.
"""
import re
import unicodedata
from datetime import date

DEFAULT_LIMIT = 500

# ---- 1. normalise -----------------------------------------------------------------------------
_DASHES = {ord(c): "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d\u00ad"}
_SPACES = re.compile(r"\s+")
_PARKED = re.compile(r"<(?:email|upi|num|ref)\d+>")
_SENTINEL = 0xF0000  # supplementary private use: input is stripped of these, so they never clash

def normalise(text, limit=DEFAULT_LIMIT) -> str:
    if not isinstance(text, str): return ""
    text = unicodedata.normalize("NFKC", text).translate(_DASHES)
    text = _SPACES.sub(" ", text)
    text = "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs", "Cn"))
    text = text.strip()
    return text if limit is None or len(text) <= limit else text[:limit]

# ---- 2. emails and name@handle ------------------------------------------------------------------
_HANDLES = re.compile(r"(?:ok)?(?:axis|hdfc\w*|sbi|icici|ybl|ibl|paytm|apl|axl|upi|pnb|boi|cnrb|idfc\w*|kotak|airtel|"
                      r"jio|fbl|freecharge|pingpay|yesbank|rbl|dbs|unionbank|uboi|aubank|federal|indus\w*|tmb|sib|cub|"
                      r"postbank|[a-z]{2,8}bank)\w*", re.I)
_DOMAIN = re.compile(r"[^\W\d_][\w]*(?:\.[^\W\d_][\w\-]*)*")
_LOCAL_MAX = 64

def _local_start(s: str, end: int, floor: int) -> int:
    """Start of the name part that ends just before `end`. A hyphen or underscore only joins after a
    lower-case letter or digit, so an upper-case statement prefix ("UPI-RAVI KUMAR-ravi.k@...") stays."""
    start, k = end, end - 1
    while k >= floor and end - k <= _LOCAL_MAX:
        c = s[k]
        if c.isalnum() or c in ".%+": pass
        elif c in "-_" and k > floor and (s[k - 1].islower() or s[k - 1].isdigit()): pass
        else: break
        start, k = k, k - 1
    return start

# ---- 3. digit groups ------------------------------------------------------------------------------
_ELEM = r"(?:\d+|[*#\u2022]+|(?<![^\W\d_])[Xx]{2,}(?![^\W\d_]))"
# Any punctuation a number can be written with between its groups, so 98_76_54_32_10 and 987:654:3210 are one number too
_CHAIN = re.compile(_ELEM + r"(?:[ .,\-/():_|+=;~\\]{0,3}" + _ELEM + r")*")
_SEPARATORS = " .,-/():_|+=;~\\"
# ---- 4. words mixing letters and digits -----------------------------------------------------------
_IFSC = re.compile(r"[A-Za-z]{4}0[A-Za-z0-9]{6}")  # bank branch codes can hold few digits: hide them anyway
_WORD = re.compile(r"(?<![^\W_])(?=[^\W_]*\d)(?=[^\W_]*[^\W\d_])[^\W_]+(?![^\W_])")
# ---- 5. dates, years, labels ----------------------------------------------------------------------
_DATE_YMD = re.compile(r"(\d{4})([-/.])(\d{1,2})\2(\d{1,2})(?!\d)")
_DATE_DMY = re.compile(r"(\d{1,2})([-/.])(\d{1,2})\2(\d{4})(?!\d)")
# A time of day is not a number to hide: 10:30 and 10:30:45, but not 987:654:3210
_TIME = re.compile(r"(?<![\d:])(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?![\d:])")
_YEAR = re.compile(r"(?:19|20)\d\d")
_LABEL = re.compile(r"(?i)(?<![^\W_])(?:a/?c|acct?|account|card|ending(?: with| in)?|refs?|reference|utr|upi|rrn|txn|"
                    r"aadhaa?r|pan|no|number|id|cheque|chq)[ .:#\-]*$")

def _valid_date_end(raw: str) -> int:
    """Length of a complete, valid date at the start of `raw` (0 if none)."""
    for rx, order in ((_DATE_YMD, "ymd"), (_DATE_DMY, "dmy")):
        m = rx.match(raw)
        if not m: continue
        a, _, b, c = m.group(1), m.group(2), m.group(3), m.group(4)
        y, mo, d = (int(a), int(b), int(c)) if order == "ymd" else (int(c), int(b), int(a))
        if not 1900 <= y <= 2099: continue
        try: date(y, mo, d)
        except ValueError: continue
        return m.end()
    return 0

class Masker:
    def __init__(self):
        self._ids: dict[tuple, str] = {}
        self._count: dict[str, int] = {}
        self._parked: list[str] = []
    def _id(self, kind: str, value: str) -> str:
        key = (kind, re.sub(r"[\W_]", "", value).lower())
        if key not in self._ids:
            self._count[kind] = self._count.get(kind, 0) + 1
            self._ids[key] = f"<{kind}{self._count[kind]}>"
        return self._ids[key]
    def _park(self, placeholder: str) -> str:
        """Swap a placeholder for one private-use character, so later rules cannot read its digit."""
        self._parked.append(placeholder)
        return chr(_SENTINEL + len(self._parked) - 1)

    def _emails(self, s: str) -> str:
        out, pos, i = [], 0, s.find("@")
        while i != -1:
            spaced_before = i - 1 >= pos and s[i - 1] == " "
            local_end = i - 1 if spaced_before else i
            start = _local_start(s, local_end, pos)
            j, spaced_after = i + 1, False
            if j < len(s) and s[j] == " ": j, spaced_after = j + 1, True
            m = None
            if start < local_end and j < len(s):
                if spaced_before and spaced_after: m = _DOMAIN.match(s, j)   # `ravi @ yapl`: spaces on both sides, any handle
                elif spaced_before or spaced_after: m = _HANDLES.match(s, j)  # a space on one side only for a known handle
                else: m = _DOMAIN.match(s, j)
            if m:
                value = s[start:local_end] + "@" + m.group(0)
                kind = "email" if "." in m.group(0) else "upi"
                out.append(s[pos:start]); out.append(self._park(self._id(kind, value)))
                pos = m.end()
                i = s.find("@", pos)
            else:
                i = s.find("@", i + 1)
        out.append(s[pos:])
        return "".join(out)

    def _words(self, s: str) -> str:
        def sub(m):
            w = m.group(0)
            return self._park(self._id("ref", w)) if sum(c.isdigit() for c in w) >= 4 or _IFSC.fullmatch(w) else w
        return _WORD.sub(sub, s)

    def _digits(self, s: str) -> str:
        def sub(m):
            raw = m.group(0)
            if sum(c.isdigit() for c in raw) < 4: return raw
            labelled = _LABEL.search(s, max(0, m.start() - 24), m.start())
            if not labelled:
                if _YEAR.fullmatch(raw): return raw
                end = _valid_date_end(raw)
                if end:
                    rest = raw[end:]
                    if sum(c.isdigit() for c in rest) < 4: return raw
                    body = rest.lstrip(_SEPARATORS)
                    return raw[:end] + rest[:len(rest) - len(body)] + self._park(self._id("num", body))
            return self._park(self._id("num", raw))
        return _CHAIN.sub(sub, s)

    def mask(self, text, limit=DEFAULT_LIMIT) -> str:
        s = normalise(text, limit)
        if not s: return ""
        # Park placeholders already in the text, so masking twice changes nothing.
        s = _PARKED.sub(lambda m: self._park(m.group(0)), s)
        s = self._emails(s)
        s = _TIME.sub(lambda m: self._park(m.group(0)), s)
        s = self._digits(self._words(s))
        return "".join(self._parked[ord(c) - _SENTINEL] if _SENTINEL <= ord(c) < _SENTINEL + len(self._parked) else c for c in s)

    @property
    def mapping(self) -> dict:
        """placeholder -> normalised real value. Stays on the server; never put it in a prompt."""
        return {v: k[1] for k, v in self._ids.items()}

def mask(text, limit=DEFAULT_LIMIT) -> str:
    """Mask one text on its own (ids restart at 1)."""
    return Masker().mask(text, limit)

def clip(text, limit: int) -> str:
    """Cut long text before sending, so one row cannot carry a huge payload."""
    text = text if isinstance(text, str) else ""
    return text if len(text) <= limit else text[:limit - 1] + "\u2026"
