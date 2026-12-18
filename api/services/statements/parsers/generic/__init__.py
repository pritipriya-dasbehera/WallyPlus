"""The fallback reader. It finds the header row, works out the columns from the header words, joins wrapped
lines, drops repeated headers, footers and totals, and returns a ParsedStatement. When it cannot find the date,
description and amount, or finds two columns that fit, it returns a NeedsMapping, so the user can choose.

It is modest on purpose: bank plugins read the known layouts. Where a layout is unclear it returns the grid for
mapping instead of adding a rule.

It never guesses and never drops a line quietly:
- a direction is set only from proof (debit and credit columns, a Dr/Cr mark, a type word, Paid to / Received from);
  a minus only says "the opposite of the rows without one";
- a line with an amount or a date that does not become a row goes to `unread`, with a reason;
- a line that cannot be placed under one row is joined to none and reported;
- ambiguous dates, number styles and columns are reported.

A plugin imports only contract and normalize.
"""
import re
from decimal import Decimal
from collections import Counter
from statistics import median

from ...contract import (Document, MAX_WRAPPED, NeedsMapping, ParsedStatement, Row, StatementError, Unread, Word)
from ... import normalize as nz

ID = "generic"
LABEL = "Generic reader"
VERSION = "3"
KINDS = ("pdf", "csv", "xlsx", "xls", "html")

# Column roles in a mapping. All values are column indexes, `header_row` is the row index of the header,
# `date_order` is "dmy", "mdy" or "ymd".
ROLES = ("date", "description", "debit", "credit", "amount", "direction", "balance", "reference")
_NUMERIC = ("debit", "credit", "amount", "balance")
_UNIQUE = ("date", "amount", "debit", "credit", "balance", "direction")  # two columns like these need a decision


def matches(doc) -> float:
    return 0.1  # a fallback: any plugin that recognises the file should win


# ---------- finding columns ----------

_DEBIT = r"\b(?:debit|dr|withdraw\w*|paid out|money out)\b"
_CREDIT = r"\b(?:credit|cr|deposit\w*|paid in|money in)\b"
_MARKS_ONLY = re.compile(r"^(?:dr|cr|debit|credit|d|c)\s*/?\s*(?:dr|cr|debit|credit|d|c)$")


def _norm(cell: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9/ ]", " ", str(cell).lower()[:100])).strip()


def _role(cell: str) -> str | None:
    c = _norm(cell)
    if not c:
        return None
    if re.search(r"\b(?:debit|credit)\s+(?:card|a/?c|account|acc)\b|\b(?:card|account|acc)\s+(?:no|number|num)\b", c):
        return None  # "Debit Card No" is not the debit column
    if "balance" in c:
        return "balance"
    d, k = re.search(_DEBIT, c), re.search(_CREDIT, c)
    if d and k:
        # "Dr/Cr" or "Debit / Credit" alone holds only marks; a longer one such as "Withdrawal (Dr)/ Deposit (Cr)"
        # or "Amount (Dr/Cr)" is one column of amounts that carry marks
        return "direction" if _MARKS_ONLY.match(c) else "amount"
    if d:
        return "debit"
    if k:
        return "credit"
    if c in ("type", "txn type", "transaction type"):
        return "direction"
    if c in ("status", "txn status", "transaction status", "payment status", "state", "result"):
        return "status"
    if c in ("currency", "curr", "ccy", "currency code"):
        return "currency"
    if re.search(r"\bref|chq|cheque|\butr\b|reference|instrument", c):
        return "reference"
    if "date" in c:
        return "date"
    if re.search(r"narration|description|particulars|details|remarks|payee|merchant", c):
        return "description"
    if re.search(r"amount|\bamt\b", c):
        return "amount"
    return None


def _mapping_of(cells) -> tuple[dict, list[str]]:
    """The columns a header row names, and the roles that two columns claim (so the caller can ask).
    For dates a plain date wins over a value date."""
    m: dict[str, int] = {}
    dup: list[str] = []
    for i, c in enumerate(cells):
        r = _role(c)
        if not r:
            continue
        if r == "date" and "date" in m:
            old_value, new_value = "value" in cells[m["date"]].lower(), "value" in c.lower()
            if old_value and not new_value:
                m["date"] = i
            elif old_value == new_value and "date" not in dup:
                dup.append("date")
        elif r not in m:
            m[r] = i
        elif r in _UNIQUE and r not in dup:
            dup.append(r)
    return m, dup


def _complete(m: dict) -> bool:
    return "date" in m and ("amount" in m or "debit" in m or "credit" in m) and "description" in m


def _is_header(row) -> tuple[dict, list[str]] | None:
    """The mapping if this row is a header: it names the columns and holds no date or amount itself."""
    if not any("date" in str(c).lower() for c in row):
        return None
    m, dup = _mapping_of(row)
    if not _complete(m):
        return None
    if any(nz.parse_date(c) or (nz.parse_amount(c) is not None and re.search(r"\d", c)) for c in row):
        return None
    return m, dup


def _guess_header(grid) -> int | None:
    best, best_n = None, 1
    for i, row in enumerate(grid[:200]):
        n = len(_mapping_of(row)[0])
        if n > best_n:
            best, best_n = i, n
    return best


# ---------- PDF words to a grid ----------

def _merge(words, factor: float = 0.9):
    """Words to cells: neighbours closer than about a character's height belong to one cell.
    Each cell is [x0, x1, text, words]."""
    cells = []
    for w in words:
        h = max(1.0, w.bottom - w.top)
        if cells and w.x0 - cells[-1][1] <= h * factor:
            cells[-1][1] = w.x1
            cells[-1][2] += " " + w.text
            cells[-1][3].append(w)
        else:
            cells.append([w.x0, w.x1, w.text, [w]])
    return cells


def _header_cells(words):
    """Header words to cells. Headers printed close together (`Debit Credit`) are merged by the rule above, so
    a cell that holds both a debit word and a credit word is split between them."""
    out = []
    for c in _merge(words):
        text = c[2]
        if len(c[3]) > 1 and "/" not in text and re.search(_DEBIT, text.lower()) and re.search(_CREDIT, text.lower()) \
                and not re.search(r"amount|\bamt\b", text.lower()):
            group, kind = [], None
            for w in c[3]:
                k = "d" if re.search(_DEBIT, w.text.lower()) else "c" if re.search(_CREDIT, w.text.lower()) else None
                if k and kind and k != kind:
                    out.append([group[0].x0, group[-1].x1, " ".join(x.text for x in group), group])
                    group, kind = [], None
                group.append(w)
                kind = kind or k
            out.append([group[0].x0, group[-1].x1, " ".join(x.text for x in group), group])
        else:
            out.append(c)
    return out


_CURRENCY_WORD = re.compile(r"(?i)^(rs\.?|inr|usd|₹|\$)$")
_MARK_WORD = re.compile(r"(?i)^\(?(dr|cr)\)?\.?$")


def _join_marks(line):
    """`Rs.` + `250`, `5,000.00` + `Cr` and `-` + `50.00` are one amount printed in pieces: join them, so the amount
    sits on its column's edge. Only close neighbours are joined."""
    out: list[Word] = []
    for w in line:
        prev = out[-1] if out else None
        h = max(1.0, w.bottom - w.top)
        if prev is not None and w.x0 - prev.x1 <= h * 1.5 and (
                (_CURRENCY_WORD.match(prev.text) and nz.parse_amount(w.text) is not None)
                or (prev.text == "-" and nz.parse_amount(w.text) is not None)
                or (_MARK_WORD.match(w.text) and nz.parse_amount(prev.text) is not None)):
            out[-1] = Word(prev.x0, w.x1, min(prev.top, w.top), max(prev.bottom, w.bottom), prev.text + " " + w.text)
        else:
            out.append(w)
    return out


def _is_num(text: str) -> bool:
    return nz.parse_amount(text) is not None


def _edges(cols, lines):
    """One right edge per number column: the largest group of right-aligned amounts with decimals that sits near
    the column's header. Anything not on an edge is text, whatever it looks like (a number in a narration)."""
    nums = sorted((w for line in lines for w in line if _is_num(w.text) and re.search(r"\.\d\d\D*$", w.text)),
                  key=lambda w: w.x1)
    groups: list[list[Word]] = []
    for w in nums:
        if groups and w.x1 - groups[-1][-1].x1 <= 1.5:
            groups[-1].append(w)
        else:
            groups.append([w])
    best: dict[int, list[Word]] = {}
    for gr in groups:
        lo, hi = min(w.x0 for w in gr), max(w.x1 for w in gr)
        near = [(max(0.0, lo - c[1], c[0] - hi), i) for i, c in enumerate(cols) if c[2]]
        if near and min(near)[0] <= 60:
            i = min(near)[1]
            if len(gr) > len(best.get(i, [])):
                best[i] = gr
    return {i: gr[-1].x1 for i, gr in best.items()}


def _column_of(word, cols, edges) -> int:
    """A number goes to the number column whose edge it sits on (or, for a column with no edge, under whose header it
    is). Anything else goes to the last text column that starts at or before it, so a narration, or a number in it,
    stays in its column."""
    if _is_num(word.text):
        for i, pos in edges.items():
            if abs(word.x1 - pos) <= 1.5:
                return i
        for i, (x0, x1, is_num) in enumerate(cols):
            if is_num and i not in edges and min(word.x1, x1) - max(word.x0, x0) > 0:
                return i
    text = [i for i, c in enumerate(cols) if not c[2]] or list(range(len(cols)))
    before = [i for i in text if cols[i][0] <= word.x0 + 1]
    return before[-1] if before else text[0]


def _starts_with_date(line) -> bool:
    return any(nz.parse_date(" ".join(w.text for w in line[:n])) for n in (1, 2, 3) if len(line) >= n)


def _clusters(lines):
    """Columns for a PDF with no header: the x ranges that cells share, wide notes left out."""
    spans = []
    for line in lines:
        cells = _merge(line)
        if len(cells) >= 3:
            spans += [(c[0], c[1]) for c in cells]
    spans.sort()
    cols: list[list[float]] = []
    for a, b in spans:
        if cols and a <= cols[-1][1]:
            cols[-1][1] = max(cols[-1][1], b)
        else:
            cols.append([a, b])
    return cols


_PAGE_LINE = re.compile(r"(?i)^(page\s*\d+(\s*(of|/)\s*\d+)?|\d+\s*(of|/)\s*\d+)$")


def _same_header(a, b) -> bool:
    """The same header cells in the same place (within 3 pt): only then is it a repeat of the header above.
    The same words in other places are a table with moved columns."""
    return len(a) == len(b) and all(_norm(x[2]) == _norm(y[2]) and abs(x[0] - y[0]) <= 3 and abs(x[1] - y[1]) <= 3
                                    for x, y in zip(a, b))


def _pdf_grid(doc: Document):
    """(grid, meta). Every grid row has all the columns, empty cells included, so the columns stay in place.
    meta[i] is (page, top, bottom) of grid row i, to tell a wrapped line from a footer."""
    lines = [(pi + 1, line) for pi, page in enumerate(doc.pages) for line in page]
    # A page number line ("Page 2 of 3") is a known footer. Other numbers that are not part of a row are not dropped.
    lines = [(p, ln) for p, ln in lines if not _PAGE_LINE.match(" ".join(w.text for w in ln))]
    lines = [(p, _join_marks(ln)) for p, ln in lines]
    box = lambda line: (min(w.top for w in line), max(w.bottom for w in line))
    header = None
    for n, (_, line) in enumerate(lines):
        h = _header_cells(line)
        if _is_header([c[2] for c in h]):
            header, hcells = n, h
            break
    if header is None:
        cols = _clusters([ln for _, ln in lines])
        if not cols:
            return [[" ".join(w.text for w in ln)] for _, ln in lines], [(p,) + box(ln) for p, ln in lines]
        grid = []
        for _, ln in lines:
            row = [""] * len(cols)
            for c in _merge(ln):
                k = min(range(len(cols)), key=lambda i: abs((c[0] + c[1]) / 2 - (cols[i][0] + cols[i][1]) / 2))
                row[k] = (row[k] + " " + c[2]).strip()
            grid.append(row)
        return grid, [(p,) + box(ln) for p, ln in lines]
    # Every table has its own header, so its own columns and edges: a later table with other columns (or the same
    # words in another order) is not read with the first table's. A header that repeats the one above (the next page)
    # only continues that table.
    marks = []  # (line index, header cells) of each header that starts a table
    for n, (_, line) in enumerate(lines):
        h = _header_cells(line)
        if n >= header and _is_header([c[2] for c in h]):
            if marks and _same_header(marks[-1][1], h):
                continue
            marks.append((n, h))
    grid = [[c[2] for c in _merge(ln)] for _, ln in lines[:header]]
    meta = [(p,) + box(ln) for p, ln in lines[:header]]
    for k, (n, hc) in enumerate(marks):
        end = marks[k + 1][0] if k + 1 < len(marks) else len(lines)
        htext = [c[2] for c in hc]
        cols = [(c[0], c[1], _role(c[2]) in _NUMERIC) for c in hc]
        # Edges come from the lines that start with a date: those are rows, not summaries or notes.
        dated = [ln for _, ln in lines[n + 1:end] if _starts_with_date(ln)]
        edges = _edges(cols, dated or [ln for _, ln in lines[n + 1:end]])
        grid.append(htext)
        meta.append((lines[n][0],) + box(lines[n][1]))
        for pi, line in lines[n + 1:end]:
            if _same_header(hc, _header_cells(line)):
                row = list(htext)  # a repeated header on a later page
            else:
                row = [""] * len(cols)
                for w in line:
                    j = _column_of(w, cols, edges)
                    row[j] = (row[j] + " " + w.text).strip()
            grid.append(row)
            meta.append((pi,) + box(line))
    return grid, meta


# ---------- grid to rows ----------

# The end of the table: what follows is a summary or notes, not transactions.
_END = re.compile(r"(?i)^(statement\s+summary|account\s+summary|summary\b|legends?\b|end\s+of\s+statement|\*+\s*end)")
_DATE_TEXT = re.compile(r"\d{1,2}[/\-. ](?:\d{1,2}|[A-Za-z]{3,9})[/\-. ,]{0,2}\d{2,4}|\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?",
                        re.I)
_KNOWN_FOOTER = re.compile(r"(?i)(page\s*\d+(\s*(of|/)\s*\d+)?|\d+\s*(/|of)\s*\d+|this is a (computer|system)[- ]generated\b.*|"
                           r"(statement\s+)?(generated|printed|downloaded)(\s+(on|at|by))?|end\s+of\s+(the\s+)?statement\b.*|\*+\s*(end|this)\b.*)")


def _is_footer(text: str) -> bool:
    """Only an exact known footer: a line that merely starts like one (`Statement fee Rs.250.00`) is not."""
    t = re.sub(r"[\s:,\-]+$", "", _DATE_TEXT.sub(" ", text)).strip()
    return bool(_KNOWN_FOOTER.fullmatch(re.sub(r"\s+", " ", t)))
_TIME_ONLY = re.compile(r"(?i)^\d{1,2}:\d{2}(:\d{2})?\s*([ap]\.?m\.?)?$")


def _cell(row, i) -> str:
    return row[i] if isinstance(i, int) and 0 <= i < len(row) else ""


def _bad(msg="The column mapping does not fit this file."):
    return StatementError("unsupported", msg)


def _valid(grid, mapping) -> dict:
    if not isinstance(mapping, dict):
        raise _bad()
    out = {}
    width = max((len(r) for r in grid), default=0)
    for k, v in mapping.items():
        if k in ROLES:
            if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v < max(width, 1):
                raise _bad()
            out[k] = v
        elif k == "header_row":
            if v is not None and (not isinstance(v, int) or isinstance(v, bool) or not 0 <= v < len(grid)):
                raise _bad()
            out[k] = v
        elif k == "date_order":
            if v not in nz.ORDERS:
                raise _bad()
            out[k] = v
    if "date" not in out or not ("amount" in out or "debit" in out or "credit" in out):
        raise _bad("Choose at least a date column and an amount, debit or credit column.")
    return out


def _tables(grid, mapping):
    """[(header row index, mapping)] in order. A table starts at every header row; a header with the same cells as the
    one before is only a repeat. With a mapping from the user, that is the first table, and a later header with other
    columns starts a table that uses its own."""
    if mapping:
        h = mapping.get("header_row")
        h = h if h is not None else -1
        out = [(h, mapping)]
        # A later header with other columns is a table of its own: the mapping must not be applied to it
        for i in range(h + 1, len(grid)):
            found = _is_header(grid[i])
            if found and any(found[0].get(k) != mapping.get(k) for k in ("date", "description", "debit", "credit", "amount", "balance")):
                out.append((i, {**found[0], "header_row": i}))
        return out, []
    out, dups = [], []
    for i, row in enumerate(grid):
        found = _is_header(row)
        if found:
            if out and [_norm(c) for c in grid[out[-1][0]]] == [_norm(c) for c in row]:
                continue
            out.append((i, {**found[0], "header_row": i}))
            dups.append((i, found[1]))
    return out, dups


def _src(row) -> str:
    return " | ".join(c for c in row if c)[:500]


_THREE = re.compile(r"^\d{1,3}\.\d{3}$")


def _core(text: str) -> str:
    return re.sub(r"[^\d.,]", "", str(text))


def _read_amounts(r, m, style, flags):
    """(amount, evidence, sign, problem). `evidence` is a list of (direction, source) pairs: only proof counts.
    amount is None with no problem when the row has no amount (empty cells); a zero amount returns `0`."""
    def val(i):
        t = _cell(r, i).strip()
        if not t or nz.is_placeholder(t):
            return None, "", bool(t)
        if flags["ambiguous3"] and _THREE.match(_core(t)):
            return None, "bad3", False
        got = nz.parse_amount_ex(t, style)
        return (got[0], got[1], False) if got else (None, "bad", False)

    placeholder = False
    if "debit" in m or "credit" in m:
        (dv, dm, dp), (cv, cm, cp) = val(m.get("debit")), val(m.get("credit"))
        placeholder = dp or cp
        if "bad3" in (dm, cm):
            return None, [], "", "an amount with three decimals could be 1.5 or 1,500"
        if "bad" in (dm, cm):
            return None, [], "", "an amount could not be read"
        zero_cell = (dv == 0) or (cv == 0)  # "0.00" in a cell: no money moved
        dv, cv = (dv or None), (cv or None)
        if dv is not None and cv is not None:
            return None, [], "", "both the debit and the credit column have an amount"
        for v, mark, role, want in ((dv, dm, "debit", "dr"), (cv, cm, "credit", "cr")):
            if v is None:
                continue
            if mark in ("cr", "dr") and mark != want:
                return None, [], "", f"a {mark.upper()} mark in the {role} column"
            if mark == "neg" and not flags[role]:  # a minus in one row only is a reversal: not guessed
                return None, [], "", f"a negative amount in the {role} column"
            return abs(v), [("out" if role == "debit" else "in", "columns")], "", ""
        if placeholder or zero_cell:
            return 0, [], "", ""  # "-", NIL, NA or 0.00 in the amount cells: no money moved
        return None, [], "", ""
    v, mark, placeholder = val(m.get("amount"))
    if mark == "bad3":
        return None, [], "", "an amount with three decimals could be 1.5 or 1,500"
    if mark == "bad":
        return None, [], "", "the amount could not be read"
    if placeholder:
        return 0, [], "", ""
    if v is None:
        return None, [], "", ""
    if v == 0:
        return 0, [], "", ""
    evidence = []
    typed = nz.direction_of(_cell(r, m.get("direction"))) if "direction" in m else None
    if typed:
        evidence.append((typed, "column"))
    if mark in ("dr", "cr"):
        evidence.append(("out" if mark == "dr" else "in", "mark"))
    return abs(v), evidence, ("neg" if mark == "neg" else "pos" if mark == "pos" else ""), ""


def _judge(evidence):
    """(direction, source) from the pieces of proof; two pieces that disagree leave the direction empty."""
    dirs = {d for d, _ in evidence}
    if len(dirs) == 1:
        order = ("columns", "column", "mark", "text")
        return evidence[0][0], min((s for _, s in evidence), key=order.index)
    return ("", "conflict") if dirs else ("", "")


def _table_flags(grid, start, end, m, style):
    """Per table: does every debit (or credit) cell carry a minus? Then the sign is only how the bank prints it."""
    flags = {"debit": False, "credit": False, "ambiguous3": False}
    cells = {"debit": [], "credit": []}
    has2 = has3 = False
    for r in grid[start:end]:
        for role in ("debit", "credit"):
            t = _cell(r, m.get(role)).strip()
            if t and not nz.is_placeholder(t):
                got = nz.parse_amount_ex(t, style)
                if got:
                    cells[role].append(got)
        for role in ("debit", "credit", "amount"):
            core = _core(_cell(r, m.get(role)))
            has3 = has3 or bool(_THREE.match(core))
            has2 = has2 or bool(re.search(r"\.\d{2}$", core))
    for role in ("debit", "credit"):
        flags[role] = bool(cells[role]) and all(mk == "neg" for _, mk in cells[role])
    flags["ambiguous3"] = has3 and has2
    flags["has3"] = has3
    cur = Counter(_norm(_cell(r, m["currency"])).upper() for r in grid[start:end] if _cell(r, m["currency"]).strip()) \
        if "currency" in m else Counter()
    flags["currency"] = cur.most_common(1)[0][0] if cur else ""
    return flags


# What used a line of the grid. A line nobody used and that holds a digit (in any script) is handled in one place,
# `_sweep`: it goes to `unread`, or into a counted warning when it has no description. Nothing else drops a line.
ROW, PART, BALANCE, TOTAL, ZERO, HEADING, ABOVE, FAILED = "row", "part", "balance", "total", "zero", "heading", "above", "failed"


def _money(text) -> bool:
    """Does the text hold an amount with decimals that is not zero?"""
    return any(Decimal(t.replace(",", "")) != 0 for t in re.findall(r"\d[\d,]*\.\d{2}(?!\d)", str(text)))


def _has_digit(row) -> bool:
    return any(ch.isdigit() for c in row for ch in c)


_LEAD = re.compile(r"^\s*(?:(\d{1,2})[\s/\-.]+(\d{1,2}|[A-Za-z]{3,9})\b[\s/\-.,]*(?:\d{2,4}\b)?|\d{4}-\d{2}-\d{2})")
_ANY_DATE = re.compile(r"\d{1,2}[/\-. ](?:\d{1,2}|[A-Za-z]{3,9})[/\-. ,]{0,2}\d{2,4}|\d{4}-\d{2}-\d{2}")


def _lead_date_rest(row):
    """If the line starts with a date (also one without a year): what follows it, with other dates taken out. Else None."""
    text = " ".join(c for c in row if c)
    m = _LEAD.match(text)
    if not m:
        return None
    if m.group(1) is not None:
        day, month = int(m.group(1)), m.group(2)
        if not 1 <= day <= 31 or (month.isdigit() and not 1 <= int(month) <= 31) \
                or (not month.isdigit() and nz._month(month) is None):
            return None
    return _ANY_DATE.sub(" ", text[m.end():])


def _has_words(row, numeric) -> bool:
    """Does the line say what it is? A date, or letters or a long number (a reference) outside the amount columns."""
    if any(nz.parse_date(c) for c in row if c):
        return True
    for j, c in enumerate(row):
        if c and j not in numeric:
            text = re.sub(r"[-(]?\d[\d,]*\.\d+\)?", " ", c)  # figures with decimals are amounts, not words
            if any(ch.isalpha() for ch in text) or re.search(r"\d{3}", text):
                return True
    return False


def _payment_like(row, numeric, datecols) -> bool:
    """Could the line be a payment? It has a date (in the date column, or first), a figure in an amount column, or an
    amount in its text. A page header or a note with other numbers (a phone number, a pin code) is not."""
    if any(nz.parse_date(_cell(row, j).strip()) for j in datecols) or _lead_date_rest(row) is not None:
        return True
    if any(re.search(r"\d", _cell(row, j)) for j in numeric):
        return True
    return any(nz.has_amount_text(c) for c in row)


def _sweep(grid, meta, marks, why, force, context, numeric, datecols):
    """The one place where a line that nobody used is dealt with. Returns (unread, counted lines): a line that could
    be a payment and says what it is goes to `unread`; the others (notes, page headers, bare figures) are counted."""
    unread, counted = [], []
    for i, r in enumerate(grid):
        if marks[i] or not (_has_digit(r) or i in force):
            continue  # used, or text with no digit (there is no amount in it) that no step refused
        if i in force or context[i] == "above" or (_payment_like(r, numeric, datecols) and _has_words(r, numeric)):
            reason = why.get(i) or {"above": "This line has a date and a figure but comes before the first header row.",
                                    "end": "This line has figures after the end of the table."}.get(
                context[i], "This line has figures but was not used as a row.")
            unread.append(Unread(text=_src(r), position=i, reason=reason, page=meta[i][0] if meta else None))
        else:
            counted.append(r)
    return unread, counted


_OK_STATUS = {"success", "successful", "successfully", "completed", "complete", "paid", "settled", "posted", "processed",
              "done", "credited", "debited", "received", "sent", "approved", "cleared", "booked", "ok"}
_FAILED_STATUS = {"failed", "failure", "declined", "rejected", "cancelled", "canceled", "unsuccessful", "expired", "denied",
                  "error", "timed out", "timeout"}


def _status_kind(text: str) -> str:
    """`ok`, `failed` (clearly failed or declined: the money did not move) or `other` (reversed, pending, unknown)."""
    t = _norm(text)
    if not t or t in _OK_STATUS:
        return "ok"
    return "failed" if t in _FAILED_STATUS else "other"


def _near_above(meta, last_i, i, grid, order, m):
    """Does the position say that line i is a wrapped line of the row above (last_i)? Right below it on the same page,
    and clearly nearer to it than to the row that starts below."""
    if not meta:
        return True
    (pp, ptop, pbot), (cp, ctop, cbot) = meta[last_i], meta[i]
    gap = ctop - pbot
    if pp != cp or gap > 1.2 * max(1.0, pbot - ptop):
        return False
    nxt = next((k for k in range(i + 1, len(grid)) if meta[k][0] == cp and nz.parse_date(_cell(grid[k], m["date"]), order)), None)
    return nxt is None or meta[nxt][1] - cbot >= gap + 1.5


def _parse_rows(grid, meta, tables, order, style, warnings):
    """(rows, unread, opening, closing, marks). `marks[i]` says what used line i, or is None."""
    n = len(grid)
    marks: list[str | None] = [None] * n
    why: dict[int, str] = {}  # the reason a step refused a line (shown if the sweep reports it)
    force: set[int] = set()   # refused wrapped text: reported even without a digit, because its words are lost
    context: list[str] = [""] * n  # "above" (before the first header) or "end" (after an end marker)
    items: list[dict] = []
    balance_lines: list[tuple[str, object, int]] = []
    carried = 0
    starts = {t[0]: k for k, t in enumerate(tables)}
    bounds = [t[0] for t in tables] + [n]
    cur = tables[0] if tables[0][0] == -1 else None  # a mapping from the user may have no header row
    flags = None
    closed = False
    last_i = -2  # the last line that became a row or was joined to one
    three_only = False

    for i, r in enumerate(grid):
        if i in starts:
            cur, closed = tables[starts[i]], False  # a new header ends any "end of table" state
            k = starts[i]
            flags = _table_flags(grid, max(cur[0], -1) + 1, bounds[k + 1], cur[1], style)
            three_only = three_only or (flags["has3"] and not flags["ambiguous3"])
            marks[i] = HEADING
            continue
        if cur is None:
            # Text above the first table is not a transaction, but a line with a date and an amount might be one
            others = lambda j, c: c and not nz.parse_date(c) and nz.parse_amount(c) is not None
            rest = _lead_date_rest(r)
            if (any(nz.parse_date(c) for c in r) and any(others(j, c) for j, c in enumerate(r))) \
                    or (rest is not None and re.search(r"\d", rest)):
                context[i] = "above"  # period lines ("01/03/2025 to 31/03/2025") have no other number
            else:
                marks[i] = ABOVE
            continue
        if flags is None:
            flags = _table_flags(grid, 0, n, cur[1], style)
            three_only = flags["has3"] and not flags["ambiguous3"]
        if not any(r):
            continue
        hdr = grid[cur[0]] if cur[0] >= 0 else None
        m = cur[1]
        if hdr and [_norm(c) for c in r] == [_norm(c) for c in hdr]:
            closed, marks[i] = False, HEADING  # a header repeated on the next page
            continue
        first = next((c for c in r if c), "")
        rowtext = " ".join(c for c in r if c)
        desc = _cell(r, m.get("description"))
        refc = _cell(r, m.get("reference"))
        if closed:
            context[i] = "end"
        has_date = bool(nz.parse_date(_cell(r, m["date"]).strip(), order))
        kind = nz.summary_kind(desc) or nz.summary_kind(first)
        if kind == "total" and has_date:
            kind = None  # a dated line with an amount is a payment, whatever it is called
        if kind in ("opening", "closing"):
            own = _read_amounts(r, m, style, flags)[0]
            if own and own != abs(nz.parse_amount(_cell(r, m.get("balance")), style) or 0):
                why[i] = "An opening or closing line also holds an amount of its own."
                continue  # (an amount that is the balance itself is the same figure, not a second one)
        if kind:  # opening and closing lines and totals are not transactions
            bal = nz.parse_amount(_cell(r, m.get("balance")), style)
            if bal is None:  # the figure may stand in any cell of the line (a spreadsheet's `Opening Balance | 10000`)
                nums = [v for v in (nz.parse_amount(c, style) for c in r[1:]) if v is not None]
                bal = nums[-1] if len(nums) == 1 else None
            if kind == "total":
                marks[i] = TOTAL
            elif bal is not None:
                balance_lines.append((kind, bal, len(items)))
                marks[i] = BALANCE
            else:
                why[i] = "An opening or closing line has an amount that could not be read."
            continue
        if not has_date and _is_footer(rowtext) and not any(nz.has_amount_text(c) for c in r) \
                and not any(re.search(r"\d", _cell(r, m[k])) for k in _NUMERIC if k in m):
            marks[i] = HEADING  # a known footer ("Generated on ...", "Registered Office ...") with no figures of its own
            continue
        if not has_date and (_END.match(rowtext) or _PAGE_LINE.match(rowtext) or closed):
            # a heading, a legend, a page number, or what follows them. Nothing after it is joined or given a date.
            closed = closed or not _PAGE_LINE.match(rowtext)
            if _PAGE_LINE.match(rowtext) or not _has_digit(r):
                marks[i] = HEADING
            continue
        amount, evidence, sign, problem = _read_amounts(r, m, style, flags)
        dtxt = _cell(r, m["date"]).strip()
        timeonly = bool(_TIME_ONLY.match(dtxt))
        clock = dtxt if timeonly else ""
        if timeonly:
            dtxt = ""  # the time of the transaction on a line of its own
        day = nz.parse_date(dtxt, order) if dtxt else None
        bal_txt = _cell(r, m.get("balance")).strip()
        bal = nz.parse_amount(bal_txt, style) if bal_txt and not nz.is_placeholder(bal_txt) else None
        if problem:
            why[i] = problem[0].upper() + problem[1:] + "."
            continue
        if amount == 0:
            used = {m.get(k) for k in ("date", "balance", "status", "currency")}
            other = any(_money(c) for j, c in enumerate(r) if j not in used) or any(
                (nz.parse_amount(c, style) or 0) != 0 for j, c in enumerate(r)
                if j not in used and j not in (m.get("description"), m.get("reference")) and c.strip())
            if other:
                why[i] = "The amount columns are empty or zero, but another cell holds an amount."
            else:
                marks[i] = ZERO  # a row that moved no money: counted in a warning, not unread
            continue
        if dtxt and day is None:
            why[i] = "The date is a plain number, not a date." if re.fullmatch(r"\d{4,6}(\.0+)?", dtxt) \
                else "The date could not be read."
            continue
        if amount is None and day is None:
            # No date and no amount: a wrapped line of the row above, or something else (left to the sweep)
            if not items or last_i != i - 1 or _is_footer(rowtext):
                continue  # not next to a row: loose text (reported by the sweep only if it holds a digit)
            if [c for j, c in enumerate(r) if c and j not in (m.get("description"), m.get("reference"))
                    and not (j == m["date"] and timeonly)]:
                if bal is not None:
                    why[i] = "The line has a balance but no amount."
                continue
            if not _near_above(meta, last_i, i, grid, order, m):
                why[i] = "It is not clear which row this line belongs to."
                force.add(i)
            elif len(items[-1]["parts"]) >= MAX_WRAPPED:
                why[i], last_i = "There are too many wrapped lines to join.", i  # and so are the ones after it
                force.add(i)
            else:
                items[-1]["parts"].append((clock + " " + desc).strip())  # the time stays in the text
                if refc:
                    items[-1]["refs"].append(refc)
                marks[i], last_i = PART, i
            continue
        if day is None:  # an amount and no date
            # A date printed once for several rows: only when the row has its own balance that follows from the row
            # above, a description, and the line above was read. Never on a summary line (handled above).
            prev = items[-1] if items and last_i == i - 1 else None
            if prev is not None and desc and amount and prev["balance"] is not None and bal is not None \
                    and abs(bal - prev["balance"]) == amount:
                day, carried = prev["date"], carried + 1
            else:
                why[i] = "The row has an amount but no date, and it cannot be tied to the row above."
                continue
        if amount is None:
            why[i] = "The row has a date but no amount that could be read."
            continue
        if bal_txt and bal is None and not nz.is_placeholder(bal_txt):
            warnings.append(f"The balance on row {i + 1} could not be read.")
        status = _cell(r, m.get("status")).strip()
        if status and _status_kind(status) == "failed":
            marks[i] = FAILED  # the money did not move: left out, counted in a warning
            continue
        if status and _status_kind(status) == "other":
            why[i] = f"The status is '{status[:40]}', so it is not clear whether the money moved."
            continue
        cur_code = _norm(_cell(r, m.get("currency"))).upper()
        if cur_code and flags["currency"] and cur_code != flags["currency"]:
            why[i] = f"The currency is {cur_code[:10]}, not {flags['currency'][:10]} like the rest of the file."
            continue
        items.append({"date": day, "parts": [desc], "refs": [refc] if refc else [], "amount": amount,
                      "evidence": evidence, "sign": sign, "balance": bal, "pos": i})
        marks[i], last_i = ROW, i
    # The order of the rows decides which opening and closing lines count: the opening comes before the first row
    # (oldest first) or after the last (newest first); a closing line only at the other end. Lines in the middle
    # ("Brought Forward", "Carried Forward") are page carries.
    newest_first = len(items) > 1 and items[0]["date"] > items[-1]["date"]
    opening = closing = None
    ignored = 0
    for kind, bal, at in balance_lines:
        if at == (len(items) if newest_first == (kind == "opening") else 0):
            if kind == "opening" and opening is None:
                opening = bal
            elif kind == "closing":
                closing = bal if closing is None or not newest_first else closing
        else:
            ignored += 1
    if ignored:
        warnings.append(f"{ignored} balance lines in the middle of the rows were not used as the opening or closing balance.")
    rows: list[Row] = []
    for it in items:
        text = " ".join(p for p in it["parts"] if p)
        refs = nz.extract_refs(text, *it["refs"])
        left = []
        for code in it["refs"]:
            code = code.strip()
            if code and code not in refs:
                if len(re.sub(r"[^A-Za-z0-9]", "", code)) >= 6 and set(code) - {"0"}:
                    refs.append(code)
                else:
                    left.append(code)  # a short value is not a reference, but it stays visible in the text
        raw = " ".join([text] + left).strip()
        evidence = list(it["evidence"])
        said = nz.text_direction(text)
        if said:
            evidence.append((said, "text"))
        direction, source = _judge(evidence)
        rows.append(Row(date=it["date"], name=nz.clean_name(text), raw=raw, amount=it["amount"], direction=direction,
                        direction_source=source, sign=it["sign"], balance=it["balance"], refs=refs, position=it["pos"]))
    numeric = {m[k] for _, m in tables for k in _NUMERIC if k in m}
    datecols = {m["date"] for _, m in tables}
    unread, counted = _sweep(grid, meta, marks, why, force, context, numeric, datecols)
    if carried:
        warnings.append(f"{carried} rows had no date and took the date of the row above.")
    if marks.count(ZERO):
        warnings.append(f"{marks.count(ZERO)} rows with no amount (zero) were skipped.")
    if marks.count(TOTAL):
        warnings.append(f"{marks.count(TOTAL)} total lines were skipped.")
    if marks.count(FAILED):
        warnings.append(f"{marks.count(FAILED)} rows marked failed or declined were left out.")
    if counted:
        shown = " / ".join(_src(r)[:50] for r in counted[:3])
        warnings.append(f"{len(counted)} lines with figures but no date, amount or description were not used "
                        f"(for example: {shown}).")
    if three_only:
        warnings.append("Some amounts have three decimals and are read as written (1.500 is one and a half).")
    return rows, unread, opening, closing, marks


def parse(doc: Document, mapping: dict | None = None, date_order: str | None = None):
    """A ParsedStatement, or a NeedsMapping when the columns cannot be found, two columns fit, or the mapping
    gives no rows."""
    return read_marked(doc, mapping, date_order)[0]


def _unused_columns(grid, tables, style) -> list[str]:
    """Names of the header cells of columns that nothing reads and that hold amounts."""
    names: list[str] = []
    bounds = [t[0] for t in tables] + [len(grid)]
    for k, (h, m) in enumerate(tables):
        if h < 0:
            continue
        used = {v for v in m.values() if isinstance(v, int)}
        for j, name in enumerate(grid[h]):
            if not name or j in used or name in names:
                continue
            if any(nz.has_amount_text(_cell(r, j)) for r in grid[h + 1:bounds[k + 1]]):
                names.append(name[:30])
    return names[:8]


def read_marked(doc: Document, mapping: dict | None = None, date_order: str | None = None):
    """(result, grid, marks): `parse` with the grid and what used each of its lines, for the tests."""
    meta = None
    if doc.kind == "pdf":
        grid, meta = _pdf_grid(doc)
    else:
        grid = [list(r) for r in doc.grid]
    if date_order is not None and date_order not in nz.ORDERS:
        raise _bad("The date order is not valid.")
    if mapping is not None:
        mapping = _valid(grid, mapping)
    tables, dups = _tables(grid, mapping)
    guess = tables[0][0] if tables and tables[0][0] >= 0 else _guess_header(grid)
    # With no header found, the layout is told by the first of the widest rows (the likely header or first row).
    wide = max(range(min(len(grid), 30)), key=lambda i: (len(grid[i]), -i), default=None)
    sig_row = guess if guess is not None else wide
    signature = nz.header_signature(grid[sig_row]) if sig_row is not None else ""

    def needs(reason):
        return NeedsMapping(grid=grid, header_row=guess, signature=signature, reason=reason), grid, None

    if not tables:
        return needs("No row names the date, description and amount columns.")
    for at, roles in dups:
        if roles:
            names = {"date": "date", "amount": "amount", "debit": "debit", "credit": "credit",
                     "balance": "balance", "direction": "debit/credit mark"}
            return needs("Two columns could be the " + " and the ".join(names[r] for r in roles)
                         + " column. Choose which.")
    first = tables[0][0]
    pre = "\n".join("  ".join(c for c in r if c) for r in (grid[:first] if first > 0 else []))
    # Number style and date order come from every row of the file, not the first few.
    amt_cells, date_cells = [], []
    for _, m in tables:
        for r in grid[max(first, 0) + 1:]:
            amt_cells += [_cell(r, m.get(k)) for k in _NUMERIC if k in m]
            date_cells.append(_cell(r, m["date"]))
    style, mixed = nz.amount_style(amt_cells)
    warnings: list[str] = []
    if mixed:
        warnings.append("Some amounts use decimal commas and some use decimal points. Amounts that could not be "
                        "read are listed as unread.")
    period = nz.find_period(pre)
    ambiguous = False
    user_order = date_order or (tables[0][1].get("date_order") if mapping else None)
    if user_order:
        order = user_order
    else:
        order, ambiguous = nz.detect_date_order(date_cells, period)
        if ambiguous:
            warnings.append("The dates could be day/month or month/day and nothing in the file decides it. "
                            f"They are read as {'day/month/year' if order == 'dmy' else 'month/day/year' if order == 'mdy' else 'year/month/day'}. "
                            "Check the dates.")
    rows, unread, opening, closing, marks = _parse_rows(grid, meta, tables, order, style, warnings)
    if not rows and not unread:
        return needs("No transactions were found with these columns.")
    whole = doc.text
    stated_open, stated_close = nz.find_balance(whole, "opening balance"), nz.find_balance(whole, "closing balance")
    opening = opening if stated_open is None else stated_open
    closing = closing if stated_close is None else stated_close
    ps = ParsedStatement(source=LABEL, account_hint=nz.account_hint(pre), warnings=warnings, rows=rows,
                         unread=unread, opening=opening, closing=closing, date_order=order,
                         date_order_ambiguous=ambiguous)
    ps.period_from, ps.period_to = period
    if not ps.period_from and rows:
        days = [r.date for r in rows]
        ps.period_from, ps.period_to = min(days), max(days)
    unused = _unused_columns(grid, tables, style)
    if unused:
        ps.warnings.append("These columns were not used, and they hold amounts: " + ", ".join(unused) + ". "
                           "Check that the amounts in them (a fee, a tax) do not belong to the payments.")
    if unread:
        ps.warnings.append(f"{len(unread)} lines look like transactions but could not be read.")
    return ps, grid, marks
