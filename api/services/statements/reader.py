"""File bytes to a Document. The type comes from the content, never from the file name.

A PDF becomes positioned words per page; everything else becomes a grid of cell text.
Passwords are used only to open the file. They are never stored, logged or put in an error.
Reading stops at the limits instead of afterwards, so a small file cannot use up memory or time.
(The compressed size of a PDF stream cannot be limited from here; the separate process in __init__ does that.)
"""
import csv
import io
import re
import zipfile
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from html.parser import HTMLParser

from . import normalize as nz
from .contract import (Document, MAX_BYTES, MAX_CELL, MAX_CHARS, MAX_COLS, MAX_PAGES, MAX_ROWS, MAX_SCAN_ROWS,
                       MAX_SHEETS, StatementError, Word)

_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# An Excel file with a password is an OLE container holding a stream with this name (UTF-16).
_OLE_ENCRYPTED = "EncryptedPackage".encode("utf-16-le")
_MAX_UNZIPPED = 300 * 1024 * 1024
_MAX_DEPTH = 20  # nested PDF forms


def sniff(data: bytes) -> str:
    """`pdf`, `xlsx`, `xls`, `html` or `csv`. Raises `unsupported` for anything else."""
    head = data[:1024]
    if b"%PDF-" in head:
        return "pdf"
    if data[:4] == b"PK\x03\x04":
        return "xlsx"
    if data[:8] == _OLE:
        return "xls"
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return "html" if re.search(r"(?i)<table", _decode(data)[:20000]) else "csv"
    if b"\x00" in data[:4096]:
        raise StatementError("unsupported", "This file type is not supported. Use a PDF, CSV, XLSX or XLS file.")
    if re.search(rb"(?i)<(table|html)\b", data[:20000]):
        return "html"
    return "csv"


def read(data: bytes, password: str | None = None) -> Document:
    if len(data) > MAX_BYTES:
        raise StatementError("too_large", "The file is larger than 20 MB.")
    if not data:
        raise StatementError("unsupported", "The file is empty.")
    kind = sniff(data)
    if kind == "xls" and _is_encrypted_office(data):
        data = _decrypt_office(data, password)  # in memory only: no decrypted copy is ever written
        kind = sniff(data)
        if kind not in ("xlsx", "xls"):
            raise StatementError("unsupported", "This protected Excel file could not be read.")
    return {"pdf": lambda: _pdf(data, password), "xlsx": lambda: _xlsx(data), "xls": lambda: _xls(data),
            "html": lambda: _html(data), "csv": lambda: _csv(data)}[kind]()


# ---------- protected Excel files ----------

def is_protected(data: bytes) -> bool:
    """Does opening this file take a password? (A PDF with only an owner password opens without one, so that case is not
    told apart here: the file is read without a password first by the caller, and only a refusal means it was needed.)"""
    try:
        kind = sniff(data)
    except StatementError:
        return False
    if kind == "pdf":
        return b"/Encrypt" in data
    return kind == "xls" and _is_encrypted_office(data)


def _is_encrypted_office(data: bytes) -> bool:
    """An OLE file holding EncryptionInfo is a protected XLSX. An old XLS that is protected keeps its password marker
    inside the workbook stream, which only msoffcrypto reads."""
    if _OLE_ENCRYPTED in data:
        return True
    try:
        import msoffcrypto
        return bool(msoffcrypto.OfficeFile(io.BytesIO(data)).is_encrypted())
    except Exception:
        return False


# Excel's own built-in key for files saved "read-only recommended". It is fixed and public, so trying it is not guessing a password.
_EXCEL_DEFAULT_KEY = "VelvetSweatshop"


def _decrypt_office(data: bytes, password: str | None) -> bytes:
    """The opened file, held in memory. The built-in Excel key is tried first; any other password must be given."""
    unsupported = StatementError("unsupported", "This kind of Excel protection is not supported. Save an unprotected copy.")
    try:
        import msoffcrypto
        from msoffcrypto.exceptions import InvalidKeyError
    except ImportError:
        raise unsupported from None

    def attempt(pw: str) -> bytes:
        office = msoffcrypto.OfficeFile(io.BytesIO(data))
        office.load_key(password=pw)
        out = io.BytesIO()
        office.decrypt(out)
        return out.getvalue()

    try:
        return attempt(_EXCEL_DEFAULT_KEY)
    except InvalidKeyError:
        pass
    except MemoryError:
        raise StatementError("too_complex", "This file needs too much memory to read.") from None
    except Exception:
        raise unsupported from None
    if not password:
        raise StatementError("password_needed", "This Excel file needs a password.")
    try:
        return attempt(password)
    except InvalidKeyError:
        raise StatementError("password_wrong", "The password does not open this Excel file.") from None
    except MemoryError:
        raise StatementError("too_complex", "This file needs too much memory to read.") from None
    except Exception:  # an encryption type the library cannot open, or a damaged file
        raise unsupported from None


# ---------- PDF ----------

def _extract(data: bytes, password: str):
    """The pages of a PDF as lists of words. May raise pdfminer's password error."""
    from pdfminer.high_level import extract_pages
    from pdfminer.layout import LTChar, LTContainer

    total = [0]

    def chars(node, depth=0):
        if depth > _MAX_DEPTH:
            raise StatementError("too_complex", "This PDF is too deeply nested.")
        for item in node:
            if isinstance(item, LTChar):
                total[0] += 1
                if total[0] > MAX_CHARS:
                    raise StatementError("too_large", "The PDF has too much text.")
                yield item
            elif isinstance(item, LTContainer):
                yield from chars(item, depth + 1)

    pages, images = [], []
    # laparams=None skips layout analysis: we get single characters with positions and group them ourselves.
    for n, page in enumerate(extract_pages(io.BytesIO(data), password=password, laparams=None, maxpages=MAX_PAGES + 1)):
        if n >= MAX_PAGES:
            raise StatementError("too_large", "The PDF has more than 300 pages.")
        pages.append(_lines(list(chars(page)), page.height))
        images.append(_has_image(page))
    return pages, images


def _has_image(node, depth=0) -> bool:
    """Does the page hold a picture? (A page with a picture and no text is a scan.)"""
    from pdfminer.layout import LTContainer, LTImage
    if depth > _MAX_DEPTH:
        return False
    for item in node:
        if isinstance(item, LTImage) or (isinstance(item, LTContainer) and _has_image(item, depth + 1)):
            return True
    return False


_CID = re.compile(r"\(cid:\d+\)")


def _pdf_notes(pages, images) -> list[str]:
    """What the PDF holds that is not read: pages that are only pictures, and text that could not be decoded."""
    notes = []
    blank = [n + 1 for n, p in enumerate(pages) if not any(w.text.strip() for line in p for w in line)
             and n < len(images) and images[n]]
    if blank:
        notes.append("Page " + ", ".join(map(str, blank[:20])) + (" and more" if len(blank) > 20 else "")
                     + " " + ("has" if len(blank) == 1 else "have") + " a picture and no text, so " + ("it was" if len(blank) == 1 else "they were")
                     + " not read. Scans are not supported.")
    bad = sum(1 for p in pages for line in p for w in line if _CID.search(w.text))
    if bad:
        notes.append(f"{bad} words in this PDF could not be decoded, so some figures may be missing.")
    return notes


def _pdf(data: bytes, password: str | None) -> Document:
    from pdfminer.pdfdocument import PDFPasswordIncorrect

    # A password with characters outside Latin-1 is tried as UTF-8 too, which is what newer PDFs use.
    candidates = [password or ""]
    if password and not password.isascii():
        candidates.append(password.encode("utf-8", "surrogateescape").decode("latin-1"))
    pages, images, failure = None, [], None
    for pw in candidates:
        try:
            pages, images = _extract(data, pw)
            failure = None
            break
        except StatementError:
            raise
        except MemoryError:
            failure = "too_complex"
            break
        except PDFPasswordIncorrect:
            failure = "password_wrong" if password else "password_needed"
        except UnicodeError:  # the library cannot encode this form of the password: try the next form
            failure = "password_wrong"
        except Exception as e:  # damaged files raise many kinds of errors; none of their text is shown
            failure = "password_wrong" if ("assword" in type(e).__name__ and password) else \
                "password_needed" if "assword" in type(e).__name__ else "unsupported"
            if failure == "unsupported":
                break
    # Raised out here, not inside `except`, so the error carries no hidden context (and no password).
    if failure == "too_complex":
        raise StatementError("too_complex", "This file needs too much memory to read.")
    if failure == "password_needed":
        raise StatementError("password_needed", "This PDF is protected. Enter its password.")
    if failure == "password_wrong":
        raise StatementError("password_wrong", "The password is not correct.")
    if failure:
        raise StatementError("unsupported", "This PDF could not be read. It may be damaged.")
    if not any(w.text.strip() for p in pages for line in p for w in line):
        raise StatementError("no_text", "This PDF has no text, so it looks like a scan. Scans are not supported.")
    if sum(len(p) for p in pages) > MAX_ROWS * 2:
        raise StatementError("too_large", "The PDF has too many lines.")
    return Document(kind="pdf", pages=pages, warnings=_pdf_notes(pages, images))


def _dedupe(chars):
    """Text drawn twice at the same spot (a cheap bold) would read `500` as `550000`. Keep one of each."""
    seen: set = set()
    out = []
    for c in chars:
        t = c.get_text()
        kx, ky = int(c.x0 * 2), int(c.y0 * 2)
        if any((t, kx + dx, ky + dy) in seen for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
            continue
        seen.add((t, kx, ky))
        out.append(c)
    return out


def _lines(chars, page_height: float) -> list[list[Word]]:
    """Group characters into lines top to bottom, and each line into words left to right."""
    items = [(page_height - c.y1, page_height - c.y0, c) for c in _dedupe(chars)]
    items.sort(key=lambda t: (t[0] + t[1]) / 2)
    rows: list[list] = []
    for top, bottom, c in items:
        mid = (top + bottom) / 2
        if rows and abs(mid - rows[-1][0]) <= max(1.0, (bottom - top) * 0.5):
            rows[-1][1].append((top, bottom, c))
            rows[-1][0] = (rows[-1][0] * (len(rows[-1][1]) - 1) + mid) / len(rows[-1][1])
        else:
            rows.append([mid, [(top, bottom, c)]])
    out = []
    for _, members in rows:
        members.sort(key=lambda t: t[2].x0)
        words: list[Word] = []
        cur = None
        for top, bottom, c in members:
            txt = c.get_text()
            if not txt.strip():
                cur = _close(cur, words)
                continue
            gap_limit = max(1.0, (bottom - top) * 0.25)
            if cur is not None and c.x0 - cur["x1"] > gap_limit:
                cur = _close(cur, words)
            if cur is None:
                cur = {"x0": c.x0, "x1": c.x1, "top": top, "bottom": bottom, "parts": [txt]}
            else:
                cur.update(x1=max(cur["x1"], c.x1), top=min(cur["top"], top), bottom=max(cur["bottom"], bottom))
                cur["parts"].append(txt)
        _close(cur, words)
        if words:
            out.append(words)
    return out


def _close(cur, words):
    if cur is not None:
        words.append(Word(cur["x0"], cur["x1"], cur["top"], cur["bottom"], "".join(cur["parts"])))
    return None


# ---------- grids ----------

def _decode(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1")


def _grid(rows, total_so_far: int = 0) -> list[list[str]]:
    """Trim cells, drop trailing empty cells and empty rows. Too many columns or rows, or a very long cell,
    stop the reading at once."""
    out = []
    for r in rows:
        cells = []
        for c in r:
            s = re.sub(r"\s+", " ", str(c)).strip()
            if len(s) > MAX_CELL:
                raise StatementError("too_large", "A cell in this file is too long.")
            cells.append(s)
        while cells and not cells[-1]:
            cells.pop()
        if len(cells) > MAX_COLS:
            raise StatementError("too_large", "This file has too many columns.")
        if cells:
            out.append(cells)
            if len(out) + total_so_far > MAX_ROWS + 1:
                raise StatementError("too_large", "The file has more than 20,000 rows.")
    return out


def _delimiter(lines: list[str]) -> str:
    """The delimiter that splits the most lines into the same number of fields (at least two)."""
    best, best_score = ",", 0
    sample = lines[:2000]
    for d in (",", ";", "\t", "|"):
        try:
            counts = Counter(len(r) for r in csv.reader(sample, delimiter=d) if r)
        except csv.Error:
            continue
        for width, n in counts.items():
            if width >= 2 and n * 1000 + width > best_score:
                best, best_score = d, n * 1000 + width
    return best


def _decode_notes(text: str) -> tuple:
    return ("Some characters in this file could not be decoded, so some text or figures may be wrong.",) \
        if "\ufffd" in text else ()


_DATE_IN_TEXT = re.compile(r"\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}")


def _csv(data: bytes) -> Document:
    text = _decode(data)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise StatementError("unsupported", "The file has no rows.")
    d = _delimiter(lines)
    warnings = _decode_notes(text)
    try:
        recs = list(csv.reader(io.StringIO(text), delimiter=d))
        # A quote mark that is never closed swallows the following lines into one cell: a cell with a line break that
        # also holds the delimiter or a date is damaged. (A real multi-line narration holds neither.)
        if any("\n" in c and (d in c or _DATE_IN_TEXT.search(c)) for r in recs for c in r):
            raise csv.Error("unclosed quote")
    except csv.Error:
        recs = [[c.strip().strip('"') for c in ln.split(d)] for ln in text.splitlines()]
        warnings += ("A quote mark in this file was not closed, so its lines were split without reading quotes. "
                     "Check the rows.",)
    return Document(kind="csv", grid=_grid(recs), warnings=warnings)


class _Tables(HTMLParser):
    """Collect the rows of every table, with `colspan` and `rowspan`, and cells or rows whose end tag is missing.
    The standard library parser fetches nothing and runs nothing."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._cell: list[str] | None = None
        self._cs = self._rs = 1
        self._row: list[str] | None = None
        self._span: dict[int, list] = {}  # column -> [text, rows still to fill]
        self._skip = 0
        self.outside: list[str] = []  # text that is in no cell

    def _carry(self):
        while len(self._row) in self._span:
            s = self._span[len(self._row)]
            self._row.append(s[0])
            s[1] -= 1
            if s[1] <= 0:
                del self._span[len(self._row) - 1]

    def _end_cell(self):
        if self._cell is None or self._row is None:
            self._cell = None
            return
        self._carry()
        text = "".join(self._cell)
        self._row.append(text)
        col = len(self._row) - 1
        for _ in range(min(self._cs, MAX_COLS + 1) - 1):
            self._carry()
            self._row.append("")
        if self._rs > 1:
            # A date printed once for several lines is copied to them; anything else (an amount) must not be copied
            self._span[col] = [text if nz.parse_date(text.strip()) else "", min(self._rs, 1000) - 1]
        self._cell = None

    def _end_row(self):
        self._end_cell()
        if self._row is not None:
            self._carry()
            self.rows.append(self._row)
            if len(self.rows) > MAX_SCAN_ROWS:
                raise StatementError("too_large", "This file has too many rows.")
        self._row = None

    @staticmethod
    def _n(attrs, name):
        try:
            return max(1, int(dict(attrs).get(name) or 1))
        except (TypeError, ValueError):
            return 1

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._end_row()
            self._row = []
        elif tag in ("td", "th"):
            if self._row is None:
                self._row = []
            self._end_cell()
            self._cell, self._cs, self._rs = [], self._n(attrs, "colspan"), self._n(attrs, "rowspan")
        elif tag in ("script", "style"):
            self._skip += 1
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self._end_cell()
        elif tag == "tr":
            self._end_row()
        elif tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if self._cell is None and not self._skip and sum(map(len, self.outside)) < 100000:
            self.outside.append(data)
        if self._cell is not None and not self._skip:
            self._cell.append(data)
            if sum(len(x) for x in self._cell) > MAX_CELL * 4:
                raise StatementError("too_large", "A cell in this file is too long.")


def _html(data: bytes) -> Document:
    p = _Tables()
    try:
        p.feed(_decode(data))
        p.close()
        p._end_row()
    except StatementError:
        raise
    except MemoryError:
        raise StatementError("too_complex", "This file needs too much memory to read.") from None
    except Exception:
        raise StatementError("unsupported", "This file could not be read.") from None
    grid = _grid(p.rows)
    if not grid:
        raise StatementError("unsupported", "No table was found in this file.")
    notes = _decode_notes(_decode(data))
    if re.search(r"\d[\d,]*\.\d{2}(?!\d)", " ".join(p.outside)):
        notes += ("This file has text with figures outside the tables (for example a balance above a table). "
                  "That text was not read.",)
    return Document(kind="html", grid=grid, warnings=notes)


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, datetime):
        return v.date().isoformat() if v.time() == datetime.min.time() else v.isoformat(sep=" ")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float):
        # Spreadsheets keep binary fractions; 15 significant digits is what the file's author saw.
        return format(Decimal(f"{v:.15g}"), "f")
    return str(v)


_FORMULA_NO_VALUE = re.compile(rb"<f\b[^>]*(?:/>|>[^<]*</f>)\s*(?:<v\s*/>|<v></v>)?\s*</c>")


def _formula_notes(z_data: bytes) -> tuple:
    """A formula cell that has no stored result (the file was never calculated) reads as empty: say so."""
    count = 0
    with zipfile.ZipFile(io.BytesIO(z_data)) as z:
        for info in z.infolist():
            if info.filename.startswith("xl/worksheets/") and info.filename.endswith(".xml") and info.file_size < 60 * 1024 * 1024:
                count += len(_FORMULA_NO_VALUE.findall(z.read(info)))
    return (f"{count} cells hold a formula with no stored result, so they were read as empty.",) if count else ()


def _xlsx(data: bytes) -> Document:
    notes: tuple = ()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if "xl/workbook.xml" not in z.namelist():
                raise StatementError("unsupported", "This file type is not supported. Use a PDF, CSV, XLSX or XLS file.")
            if sum(i.file_size for i in z.infolist()) > _MAX_UNZIPPED:
                raise StatementError("too_large", "The spreadsheet is too large when unpacked.")
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            if len(wb.worksheets) > MAX_SHEETS:
                raise StatementError("too_large", "This workbook has too many sheets.")
            grid: list[list[str]] = []
            for ws in wb.worksheets:  # every sheet: transactions are not always on the first one
                ws.reset_dimensions()  # the size written in the file is not trusted: it can hide rows and columns
                rows = []
                for row in ws.iter_rows(values_only=True):
                    if len(rows) >= MAX_SCAN_ROWS:
                        raise StatementError("too_large", "This spreadsheet has too many rows.")
                    if len(row) > MAX_COLS + 1:  # something far to the right: never cut it off silently
                        if any(c not in (None, "") for c in row[MAX_COLS + 1:]):
                            raise StatementError("too_large", "This file has too many columns.")
                        row = row[:MAX_COLS + 1]
                    rows.append([_text(c) for c in row])
                grid += _grid(rows, len(grid))
            notes = _formula_notes(z_data=data)
        finally:
            wb.close()
    except StatementError:
        raise
    except MemoryError:
        raise StatementError("too_complex", "This file needs too much memory to read.") from None
    except Exception:
        raise StatementError("unsupported", "This spreadsheet could not be read.") from None
    if not grid:
        raise StatementError("unsupported", "The spreadsheet has no rows.")
    return Document(kind="xlsx", grid=grid, warnings=notes)


def _xls(data: bytes) -> Document:
    try:
        import xlrd
        # logfile: xlrd prints notes about some valid files; they must never reach our answer
        book = xlrd.open_workbook(file_contents=data, on_demand=True, logfile=io.StringIO())
        grid: list[list[str]] = []
        if book.nsheets > MAX_SHEETS:
            raise StatementError("too_large", "This workbook has too many sheets.")
        for sheet in book.sheets():
            rows = []
            if sheet.ncols > MAX_COLS + 1:
                for r in range(min(sheet.nrows, MAX_SCAN_ROWS)):
                    if any(sheet.cell_value(r, c) not in ("", None) for c in range(MAX_COLS + 1, sheet.ncols)):
                        raise StatementError("too_large", "This file has too many columns.")
            for r in range(min(sheet.nrows, MAX_SCAN_ROWS + 1)):
                cells = []
                for c in range(min(sheet.ncols, MAX_COLS + 1)):
                    cell = sheet.cell(r, c)
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        try:
                            cells.append(_text(xlrd.xldate.xldate_as_datetime(cell.value, book.datemode)))
                        except Exception:
                            cells.append(str(cell.value))
                    elif cell.ctype == xlrd.XL_CELL_ERROR:
                        cells.append(xlrd.error_text_from_code.get(cell.value, "#ERROR"))  # never an amount
                    elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                        cells.append("TRUE" if cell.value else "FALSE")
                    else:
                        cells.append(_text(cell.value))
                rows.append(cells)
            if sheet.nrows > MAX_SCAN_ROWS:
                raise StatementError("too_large", "This spreadsheet has too many rows.")
            grid += _grid(rows, len(grid))
        book.release_resources()
    except StatementError:
        raise
    except MemoryError:
        raise StatementError("too_complex", "This file needs too much memory to read.") from None
    except Exception:
        raise StatementError("unsupported", "This Excel file could not be read. It may be protected or damaged.") from None
    if not grid:
        raise StatementError("unsupported", "The spreadsheet has no rows.")
    return Document(kind="xls", grid=grid)
