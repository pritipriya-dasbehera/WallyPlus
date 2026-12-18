"""The child process that reads one file. Started by read_statement with `python -I`.

stdin: 4-byte length and a JSON header (password, parser, mapping, unmarked, date_order, account_kind, memory,
seconds), then an 8-byte length and the file. stdout: one JSON message, and nothing else: everything a library or a
plugin prints is thrown away. Nothing is written to stderr or to disk, and nothing from the file or the password is
ever printed. The child stops itself when its parent is gone.
"""
import json
import os
import sys
import threading
import time
from pathlib import Path

MAX_ANSWER = 30 * 1024 * 1024  # less than the parent accepts


def _read(n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sys.stdin.buffer.read(n - len(buf))
        if not chunk:
            raise EOFError
        buf += chunk
    return bytes(buf)


def _watch_parent() -> None:
    """If the parent is stopped (even by SIGKILL) this process would keep running: stop it instead."""
    parent = os.getppid()

    def loop():
        while True:
            time.sleep(0.5)
            if os.getppid() != parent:
                os._exit(1)

    threading.Thread(target=loop, daemon=True).start()


def main() -> None:
    # Keep a private copy of stdout for the answer, then point the real one at nowhere.
    answer = os.fdopen(os.dup(1), "wb")
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 1)
    sys.stdout = open(os.devnull, "w")
    _watch_parent()
    head = json.loads(_read(int.from_bytes(_read(4), "big")))
    data = _read(int.from_bytes(_read(8), "big"))
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (head["memory"], head["memory"]))
        cpu = int(head.get("seconds", 60)) + 1
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 5))  # a busy loop is stopped by the system
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ImportError, ValueError, OSError):
        pass  # no `resource` on this system; the time limit in the parent still applies
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from api.services.statements import read_statement_direct
    from api.services.statements.contract import NeedsMapping, StatementError
    try:
        result = read_statement_direct(data, head["password"], head["parser"], head["mapping"], head["unmarked"],
                                       head["date_order"], head.get("account_kind"))
        msg = {"ok": True, "kind": "mapping" if isinstance(result, NeedsMapping) else "parsed",
               "result": result.as_dict()}
    except StatementError as e:
        msg = {"ok": False, "code": e.code, "message": e.message}
    except MemoryError:
        msg = {"ok": False, "code": "too_complex", "message": "This file needs too much memory to read."}
    except BaseException:  # includes SystemExit from a plugin
        msg = {"ok": False, "code": "unsupported", "message": "This file could not be read."}
    out = json.dumps(msg).encode()
    if len(out) > MAX_ANSWER:
        out = json.dumps({"ok": False, "code": "too_large", "message": "The result is too large."}).encode()
    answer.write(out)
    answer.flush()


if __name__ == "__main__":
    main()
