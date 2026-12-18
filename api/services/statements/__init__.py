"""Statement reading: file bytes to a ParsedStatement, or to a grid that needs column mapping.

    from api.services.statements import read_statement
    result = read_statement(data, password=None, parser=None, mapping=None, unmarked=None, date_order=None,
                            account_kind=None)

`unmarked` ("in" or "out") is the user's answer when the result says `needs_direction` (what `direction_question`
asks); `date_order` ("dmy", "mdy" or "ymd") when it says `date_order_ambiguous`; `account_kind` ("bank", "cash", "card"
or "wallet") lets the balances prove directions. Failures raise `contract.StatementError` with a code from
`contract.CODES`.

`read_statement` reads the file in a separate process with limits on time, memory and CPU (see contract.py), so a file
that is built to hang or to use all memory can only stop its own child. At most two files are read at once; the others
wait a short while. `read_statement_direct` does the same work in this process; it is for tests.
"""
import json
import logging
import subprocess
import sys
import threading
from pathlib import Path

from . import reader, registry
from .contract import (ACCOUNT_KINDS, CODES, MAX_ANSWER, MAX_PARALLEL, NeedsMapping, PARALLEL_WAIT, ParsedStatement,
                       StatementError, WORKER_MEMORY, WORKER_SECONDS)
from .finish import finish  # noqa: F401  (plugins' results are finished by the registry; exported for callers)

log = logging.getLogger("wally.statements")
_WORKER = Path(__file__).with_name("_worker.py")
_turns = threading.BoundedSemaphore(MAX_PARALLEL)


def _check_args(password, parser, mapping, unmarked, date_order, account_kind):
    if password is not None and not isinstance(password, str):
        raise StatementError("unsupported", "The password is not valid.")
    if parser is not None and not isinstance(parser, str):
        raise StatementError("unsupported", "The parser is not valid.")
    if mapping is not None and not isinstance(mapping, dict):
        raise StatementError("unsupported", "The column mapping does not fit this file.")
    if unmarked not in (None, "in", "out"):
        raise StatementError("unsupported", "Unmarked amounts must be money in or money out.")
    if date_order not in (None, "dmy", "mdy", "ymd"):
        raise StatementError("unsupported", "The date order is not valid.")
    if account_kind is not None and account_kind not in ACCOUNT_KINDS:
        raise StatementError("unsupported", "The account kind is not valid.")


def read_statement_direct(data: bytes, password: str | None = None, parser: str | None = None,
                          mapping: dict | None = None, unmarked: str | None = None, date_order: str | None = None,
                          account_kind: str | None = None) -> ParsedStatement | NeedsMapping:
    _check_args(password, parser, mapping, unmarked, date_order, account_kind)
    doc = reader.read(data, password)
    return registry.parse(doc, parser, mapping, unmarked, date_order, account_kind)


def read_statement(data: bytes, password: str | None = None, parser: str | None = None,
                   mapping: dict | None = None, unmarked: str | None = None, date_order: str | None = None,
                   account_kind: str | None = None, *, seconds: float = WORKER_SECONDS,
                   memory: int = WORKER_MEMORY) -> ParsedStatement | NeedsMapping:
    """Read the file in a child process. The file and the password go through a pipe, never as arguments or in the
    environment, and none of Wally's environment variables are passed on. A crash or a limit reached gives
    `too_complex`; the child is stopped completely, also when this process is stopped."""
    _check_args(password, parser, mapping, unmarked, date_order, account_kind)
    try:
        head = json.dumps({"password": password, "parser": parser, "mapping": mapping, "unmarked": unmarked,
                           "date_order": date_order, "account_kind": account_kind, "memory": memory,
                           "seconds": seconds}).encode()
    except (TypeError, ValueError):
        raise StatementError("unsupported", "The column mapping does not fit this file.") from None
    payload = len(head).to_bytes(4, "big") + head + len(data).to_bytes(8, "big") + data
    too_complex = StatementError("too_complex", "This file could not be read safely. It may be too large or too complex.")
    if not _turns.acquire(timeout=PARALLEL_WAIT):
        raise StatementError("too_complex", "Wally is busy reading other files. Try again in a moment.")
    try:
        proc = subprocess.Popen([sys.executable, "-I", str(_WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env={}, close_fds=True)
        try:
            out, _ = proc.communicate(payload, timeout=seconds)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise StatementError("too_complex", "Reading this file took too long.") from None
        except BaseException:  # this process is being stopped: the child must not outlive it
            proc.kill()
            raise
    finally:
        _turns.release()
    if proc.returncode != 0 or len(out) > MAX_ANSWER:
        raise too_complex
    try:
        msg = json.loads(out)
        if msg["ok"]:
            result = (NeedsMapping if msg["kind"] == "mapping" else ParsedStatement).from_dict(msg["result"])
            for f in getattr(result, "plugin_failures", []):  # the id and the kind of error only, never file contents
                log.warning("Statement parser %r failed: %s", f["id"], f["error"])
            return result
        code = msg["code"] if msg["code"] in CODES else "unsupported"
        raise StatementError(code, str(msg["message"])[:300])
    except StatementError:
        raise
    except Exception:
        raise too_complex from None
