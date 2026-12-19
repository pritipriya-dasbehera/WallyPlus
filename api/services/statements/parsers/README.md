# Statement parser plugins

One folder per bank, app or format. A folder that loads and has the attributes below is found automatically.
There is no list to edit.

```
parsers/
  generic/               the fallback, used when no plugin is confident enough
  examplebank_pdf/       your plugin: <source>_<format>
    __init__.py
    test_parser.py       tests, with invented files
```

## The rule behind everything: never guess, never drop quietly

A wrong amount or a wrong direction with no warning is worse than a file that cannot be read. So:

- **Set `direction` only from proof.** Proof is separate debit and credit columns, a `Dr`/`Cr` mark (also with a space
  or in brackets, `50.00(Dr)`), a type word that is exactly a direction (`Sent`, `Received`, `D`, `C`), and `Paid to` or
  `Received from` at the start of a description (`normalize.text_direction`). Not proof: `UPI`, `POS`, `Payment`,
  `Paid`, `Credit Card`, and a minus or brackets. A minus proves only that a row is the OPPOSITE of the rows without
  one: set `sign="neg"` (or `"pos"`) and leave `direction` empty. Wally then asks once (`direction_question`
  "unmarked", or "minus" when every amount has a minus) and one answer sets both groups. When two pieces of proof
  disagree, leave `direction` empty and set `direction_source="conflict"`. Balances prove directions only when the
  kind of account is known (`read_statement(..., account_kind=...)`, since a card balance runs the other way); Wally
  does that after `parse`, not you. Set `direction_source` to `columns`, `mark`, `column` or `text`.
- **Put every line that looks like a transaction but cannot be read into `unread`** (`Unread(text, position, reason)`):
  anything with an amount or a date that does not become a row. Known headings, repeated headers, page footers, totals,
  opening and closing lines and wrapped lines you joined to a row do not belong there. The statement cannot be added
  while anything is unread.
- **Report what could mean two things** (a date order, number style or two columns that both fit) in `warnings`
  or by returning nothing, never by picking one quietly. `normalize.detect_date_order` and `normalize.amount_style`
  do this for you.
- Text that cannot be placed must not be joined to a row. A reference joined to the wrong row can cause a false
  match later.

## What a plugin has

`__init__.py` defines:

| Name | Meaning |
|---|---|
| `ID` | Lower case letters, digits and `_`, up to 60. Unique and stable, usually the folder name. It is saved with every statement. `generic` is reserved for the generic reader |
| `LABEL` | The name shown to people. One line of printable text, up to 80 characters |
| `VERSION` | Letters, digits, `.`, `_`, `-`, up to 20. Raise it when the output changes. It is saved with every statement |
| `KINDS` | File types it reads: any of `pdf`, `csv`, `xlsx`, `xls`, `html` |
| `matches(doc)` | A confidence from 0 to 1. At 0.5 or less the generic reader is used instead. NaN counts as 0 |
| `parse(doc)` | Returns a `ParsedStatement` |

A plugin that fails to import, has a bad attribute, raises anything while matching or reading (even `SystemExit`),
or returns a result that is not sound (wrong types, a negative amount, a direction other than `in`, `out` or `""`,
NaN) is skipped or replaced by the generic reader with a warning. The registry validates the result inside the same
`try`, so a broken plugin can never break the next step.

`doc` is a `Document` and it **cannot be changed**: the same object goes to every plugin, and trying to change it
fails. A PDF has `doc.pages`: tuples of pages, lines, then `Word` (`x0`, `x1`, `top`, `bottom`, `text`). Other files
have `doc.grid`, a tuple of rows of cell text (a spreadsheet's sheets and an HTML file's tables follow each other).
`doc.text` is all the text.

## What `parse` returns

`ParsedStatement` with `source`, `account_hint` (last 4 digits), `period_from`, `period_to`, `opening`, `closing`,
`warnings`, `rows` and `unread`. Each `Row` has:

- `date`, `name` (clean), `raw` (the original text, always kept), `amount` (positive), `refs`
- `account`: optional short text (up to 100 characters, default `""`) for a file that holds payments from several accounts.
  When the rows of one result have different accounts, Wally does not check the balances (each account has its own).
- `direction`: `in`, `out` or `""` (see above), `direction_source`, and `sign` (`neg`, `pos` or `""`)
- `balance`: the balance after the row when the file has one
- `position`: where it came from in the grid, so the user can find it

Leave these to Wally, it fills them in after `parse`: `parser`, `parser_version`, `needs_direction`, `balance`
(the check) and, where the balances prove it, the direction of rows you left empty.

**The balance check** has three results: `ok`, `broken` and `not_checked`, with `verified` rows out of `total`.
`ok` needs every row verified and nothing in `unread`. A file with no balance column is `not_checked`, and that is
never shown as a pass; `rest_ok` then says that every row after the first adds up ("Everything after the first row adds up"). The check carries the sum across rows that have no balance and checks the order against the
dates.

**The generic reader accounts for every line.** It starts with every line of the grid as "not accounted for". Each step
that uses a line marks it (row, part of a row, balance, total, zero row, failed row, heading, text above the table). At the
end one place (`_sweep`) deals with every line nobody used that holds a digit (in any script). A line that could be a
payment (a date, a figure in an amount column, or an amount in its text) and says what it is goes to `unread`. The others
(page headers, notes, bare figures) are counted in one warning that shows the first few. A bank plugin should do the same:
nothing that could be a payment may be dropped without a row, an `Unread` or a counted warning.

**What the shared reader (`reader.py`) tells you in `doc.warnings`** (they are added to every result, plugins too): a page
that is only a picture (a scan inside a mixed PDF), text that could not be decoded (`(cid:..)`), formula cells with no stored
result, figures in HTML outside the tables, and damaged text. Excel files are read to the last row and column that hold data,
whatever size the file says it has; an HTML `rowspan` copies a date to the next lines, never an amount.

## Rules

- Import only the standard library, `contract` and `normalize` (`from ...contract import ...`, `from ... import normalize`),
  and your own folder. Never import another plugin, the database or a router. A test checks this.
- Use `normalize` for amounts, dates, references and names. `parse_amount` refuses `12 250.00` (two pieces) and a
  comma that is not a thousands separator, so a decimal comma is never read 100 times too large. Use `parse_amount_ex`
  when you need the evidence (`dr`, `cr`, `neg`, `pos`) for a direction.
- Never log or put file contents in an error. If you cannot read the file, raise any exception: Wally logs only its
  type and reads the file with the generic reader, with a warning.
- Files are read in a separate process with limits on time and memory, so a slow plugin cannot hang Wally. Still keep
  loops bounded by the size of the file, and avoid regular expressions that can backtrack on long text.
- Tests use invented data in the same layout. Never copy a real statement, name, number or amount into the repository.

## When a bank changes its layout

Do not edit the old folder. Add a new one beside it, such as `examplebank_pdf_2027`, and let `matches` decide:
the old plugin returns a low confidence for the new layout and the new one a high confidence. Old statements keep
the `ID` and `VERSION` they were read with.

A plugin whose `ID` must change is added to `ALIASES` in `registry.py` (old id to new id). The id stored in statements,
remembered account choices and saved passwords is then rewritten at start, and a request for the old id still works.

## Example

```python
"""Example Bank, CSV export."""
from ...contract import ParsedStatement, Row, Unread
from ... import normalize as nz

ID = "examplebank_csv"
LABEL = "Example Bank (CSV)"
VERSION = "1"
KINDS = ("csv",)


def matches(doc):
    return 0.95 if doc.grid and list(doc.grid[0][:3]) == ["Posted", "Details", "Money"] else 0.0


def parse(doc):
    rows, unread = [], []
    for i, cells in enumerate(doc.grid[1:], start=1):
        day, details, got = nz.parse_date(cells[0]), cells[1], nz.parse_amount_ex(cells[2])
        if not (day and got):
            unread.append(Unread(text=" | ".join(cells), position=i, reason="The date or amount could not be read."))
            continue
        money, mark = got
        # A minus only says "the opposite of the unmarked rows". It proves no direction, so that stays empty.
        rows.append(Row(date=day, name=nz.clean_name(details), raw=details, amount=abs(money), direction="",
                        sign="neg" if mark == "neg" else "", refs=nz.extract_refs(details), position=i))
    return ParsedStatement(source=LABEL, rows=rows, unread=unread)
```

## Tests

Put `test_parser.py` in the folder. `pytest api/services/statements` runs these and every other test here.
A change to `normalize.py` runs them all. `testkit.py` builds invented CSV, XLSX, XLS, HTML and PDF files
(it needs `requirements-test.txt`).
