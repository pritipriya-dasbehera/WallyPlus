"""Plain HTTPS for the providers: no SDK, no redirects, retries only for temporary errors."""
import http.client
import json
import socket
import threading
import time
import urllib.error
import urllib.request

from .errors import AIError

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # A redirect could carry the key to another host, so refuse to follow one.
    def redirect_request(self, *a, **k):
        return None

def _watchdog(base, deadline_of):
    """A connection class that shuts its socket when the call's deadline passes, so a server that
    trickles response headers (each read within the per-read timeout) still cannot stretch the call."""
    class Conn(base):
        def connect(self):
            super().connect()
            wait = max(deadline_of() - _now(), 0)
            self._wd = threading.Timer(wait, _shut, (self.sock,)); self._wd.daemon = True; self._wd.start()
        def close(self):
            wd = getattr(self, "_wd", None)
            if wd: wd.cancel()
            super().close()
    return Conn

def _shut(sock):
    try: sock.shutdown(socket.SHUT_RDWR)
    except (OSError, AttributeError): pass

def _make_opener(deadline):
    http_conn = _watchdog(http.client.HTTPConnection, lambda: deadline)
    https_conn = _watchdog(http.client.HTTPSConnection, lambda: deadline)
    class H(urllib.request.HTTPHandler):
        def http_open(self, req): return self.do_open(http_conn, req)
    class S(urllib.request.HTTPSHandler):
        def https_open(self, req): return self.do_open(https_conn, req, context=self._context)
    return urllib.request.build_opener(_NoRedirect, H, S)

def _sleep(s):  # a seam, so tests can skip the waits without touching time.sleep itself
    time.sleep(s)

_now = time.monotonic
RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}
MAX_ANSWER = 8_000_000

def _no_constant(name):
    raise ValueError("NaN and infinity are not allowed")

def post_json(url: str, headers: dict, body: dict, timeout: float = 60, retries: int = 2) -> dict:
    """POST JSON, return the parsed answer. `timeout` is the whole call, retries and waits included
    (a slow trickle of bytes cannot stretch it). Errors carry the status only, never contents or headers."""
    if not url.lower().startswith(("http://", "https://")):
        raise AIError("not_configured", "the address must start with http:// or https://")
    for v in headers.values():
        # Keys and tokens are plain printable ASCII. Anything else (a line break, a space) is refused before sending.
        if not (isinstance(v, str) and v.isascii() and v.isprintable() and not any(c.isspace() for c in v.replace("Bearer ", "", 1))):
            raise AIError("not_configured", "a key or header value has a line break, space or unusual character in it")
    data = json.dumps(body).encode()
    deadline = _now() + timeout
    delay = 1.0
    for attempt in range(retries + 1):
        remaining = deadline - _now()
        if remaining <= 0:
            raise AIError("timeout", "the service did not answer in time")
        try:
            req = urllib.request.Request(url, data=data, method="POST",
                                         headers={"Content-Type": "application/json", **headers})
            with _make_opener(deadline).open(req, timeout=remaining) as r:
                chunks, size = [], 0
                while True:
                    if _now() > deadline: raise TimeoutError()
                    chunk = r.read1(65536)  # read1 returns what has arrived, so the deadline is checked often
                    if not chunk: break
                    chunks.append(chunk); size += len(chunk)
                    if size > MAX_ANSWER: raise AIError("bad_answer", "the answer is too large")
            try:
                return json.loads(b"".join(chunks), parse_constant=_no_constant)
            except (ValueError, RecursionError):
                # An answer that stalled and was cut at the deadline is a time-out, not a bad answer
                if _now() >= deadline: raise AIError("timeout", "the service did not answer in time")
                raise AIError("bad_answer", "the service did not answer with JSON")
        except AIError:
            raise
        except urllib.error.HTTPError as e:
            status = e.code
            e.close()
            if status in RETRY_STATUS and attempt < retries and delay < deadline - _now():
                _sleep(delay); delay *= 2
                continue
            if status in (401, 403): raise AIError("auth", f"the service refused the key (HTTP {status})")
            if status == 429: raise AIError("rate_limit", "the service's limit was reached (HTTP 429)")
            if 300 <= status < 400: raise AIError("failed", f"the service redirected (HTTP {status}); redirects are not followed")
            if status >= 500: raise AIError("unavailable", f"the service failed (HTTP {status})")
            raise AIError("failed", f"the service refused the request (HTTP {status})")
        except (TimeoutError, OSError, urllib.error.URLError, http.client.HTTPException) as e:
            # URLError wraps socket timeouts too.
            reason = getattr(e, "reason", e)
            timed_out = (isinstance(e, TimeoutError) or isinstance(reason, TimeoutError) or "timed out" in str(reason)
                         or _now() >= deadline)  # the watchdog's shutdown looks like a dropped connection
            if timed_out or attempt >= retries or delay >= deadline - _now():
                if timed_out: raise AIError("timeout", "the service did not answer in time")
                raise AIError("unavailable", "could not reach the service")
            _sleep(delay); delay *= 2
        except (ValueError, UnicodeError):
            # A bad header value (such as a line break in a key) or address. Say nothing about the value.
            raise AIError("not_configured", "the address or a header value is not valid")
    raise AIError("unavailable", "could not reach the service")  # pragma: no cover
