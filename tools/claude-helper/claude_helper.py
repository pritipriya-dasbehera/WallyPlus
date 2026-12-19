#!/usr/bin/env python3
"""Runs Wally's AI jobs through the Claude Code installed on this server.

The helper asks Wally for jobs, so nothing here accepts connections. For each job it runs
`claude -p` with the prompt on standard input, no tools, no MCP servers and no permissions,
in an empty folder, with a time limit. It never reads Claude's login: Claude Code finds it.

Standard library only. Settings come from the environment or from a `.env` next to this file:
  WALLY_HELPER_URL        where Wally is, for example http://127.0.0.1:8080
  WALLY_AI_HELPER_TOKEN   the token shared with Wally (32+ characters)
  CLAUDE_BIN              optional, full path of the claude program (default: found on PATH)
  CLAUDE_MODEL            optional, the model every run uses (default haiku)
  CLAUDE_EFFORT           optional, low, medium, high, xhigh or max (default high)
  WALLY_HELPER_WORK       optional, where each run's empty folder is made (default ~/.cache/wally-claude-helper)
"""
import http.client
import json
import math
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

# Every option a run relies on. If this Claude Code does not define one, refuse to run: a missing
# option could silently leave hooks, tools or MCP servers switched on.
REQUIRED_FLAGS = ("--print", "--output-format", "--json-schema", "--tools", "--strict-mcp-config",
                  "--mcp-config", "--permission-mode", "--no-session-persistence",
                  "--safe-mode", "--restricted", "--settings", "--disable-slash-commands", "--model", "--effort")
# Only these variables reach Claude. An allowlist, so a key variable we did not think of (or the
# helper token) can never reach it: with a key, Claude Code would bill the key instead of the plan.
ENV_ALLOW = ("HOME", "PATH", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TERM", "TZ", "CLAUDE_CONFIG_DIR",
             "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_TMPDIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
             "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "no_proxy",
             "all_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS")
ENV_ALLOW_PREFIX = ("LC_",)
MAX_TIMEOUT = 600
POLL_WAIT = 35          # a little over Wally's 25 second wait
CANCEL_EVERY = 3
MIN_TOKEN = 32
JOB_ID = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")  # goes into a URL path, so keep it plain

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # the token must only go to the configured address
        return None
_opener = urllib.request.build_opener(NoRedirect)

def load_dotenv(path: str, env=os.environ):
    """Read KEY=VALUE lines. Real environment variables win."""
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line: continue
        k, v = line.split("=", 1)
        v = v.strip().strip('"').strip("'")
        env.setdefault(k.strip(), v)

DEFAULT_MODEL, DEFAULT_EFFORT = "haiku", "high"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-\[\]]{0,63}$")

def model_and_effort(env=None) -> tuple:
    """The model and effort of every run: haiku and high unless .env says otherwise. A value that does not look
    right is ignored (the default is used), so a typo cannot put a stray word on the command line."""
    env = os.environ if env is None else env
    model, effort = (env.get("CLAUDE_MODEL") or "").strip(), (env.get("CLAUDE_EFFORT") or "").strip().lower()
    return (model if _MODEL.match(model) else DEFAULT_MODEL), (effort if effort in EFFORTS else DEFAULT_EFFORT)

def claude_args(schema: dict) -> list:
    """The exact arguments of a run. The prompt goes on standard input, never in the arguments.

    --restricted ignores the user's, project's and local settings files (no hooks, no apiKeyHelper, no env
    block) and drops the code-running tools; --safe-mode turns off CLAUDE.md, plugins, skills and commands;
    --settings repeats "no hooks" in case a managed hook setting is the only thing left; safe mode does
    not cover built-in skills, so --disable-slash-commands stays."""
    model, effort = model_and_effort()
    return ["-p", "--model", model, "--effort", effort, "--output-format", "json", "--json-schema", json.dumps(schema),
            "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
            "--permission-mode", "dontAsk", "--no-session-persistence",
            "--safe-mode", "--restricted", "--settings", '{"disableAllHooks":true}',
            "--disable-slash-commands"]

def clean_env(env=None) -> dict:
    env = os.environ if env is None else env
    return {k: v for k, v in env.items() if k in ENV_ALLOW or k.startswith(ENV_ALLOW_PREFIX)}

def option_names(help_text: str) -> set:
    """Options the help text *defines*: a short-indented line that starts with `-`. Wrapped description
    lines are indented deep, so a `--flag` that only appears in one is not counted."""
    names = set()
    for line in help_text.splitlines():
        if re.match(r"^ {1,6}-", line):
            names.update(re.findall(r"--[A-Za-z][\w-]*", re.split(r"\s{2,}", line.strip())[0]))
    return names

def _run_claude(claude, *args) -> str:
    return subprocess.run([claude, *args], capture_output=True, text=True, timeout=30, env=clean_env(),
                          stdin=subprocess.DEVNULL).stdout

def check_flags(claude: str) -> str:
    """'' if every needed option is defined, otherwise a sentence saying what is missing."""
    try:
        have = option_names(_run_claude(claude, "--help"))
    except (OSError, subprocess.SubprocessError):
        return "could not run `claude --help`"
    missing = [f for f in REQUIRED_FLAGS if f not in have]
    return f"this Claude Code does not support: {', '.join(missing)}" if missing else ""

PLAN_METHODS = {"claude.ai", "oauth_token"}  # a claude.ai plan login or a plan token (the two values Claude Code documents)

def check_login(claude: str) -> str:
    """'' when Claude Code is signed in with a plan login; 'signed_out' when not signed in or the login would be
    billed some other way (an API key, a Console or cloud login); 'failed' when the check itself broke.
    `claude auth status` prints account details, so only two fields are read and nothing is logged."""
    try:
        data = json.loads(_run_claude(claude, "auth", "status", "--json"), parse_constant=_no_constant)
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        return "failed"
    if not isinstance(data, dict): return "failed"
    method = data.get("authMethod")
    provider = data.get("apiProvider")
    if data.get("loggedIn") is not True or not isinstance(method, str) or method.lower() not in PLAN_METHODS:
        return "signed_out"
    if provider is not None and provider != "firstParty": return "signed_out"
    return ""

class Guard:
    """Checks the options again whenever Claude Code's version changes (an update could drop one)."""
    def __init__(self, claude): self.claude, self.version, self.problem = claude, None, ""
    def ensure(self) -> str:
        try:
            v = _run_claude(self.claude, "--version").strip()
        except (OSError, subprocess.SubprocessError):
            v = ""
        if v != self.version or not v:
            self.version, self.problem = v, check_flags(self.claude)
        return self.problem

_SIGNED_OUT = re.compile(r"not logged in|/login|login (?:expired|reached)|invalid api key|authentication|sign in|signed out|oauth token|"
                         r"credentials|unauthorized|\b401\b")
# Only the plan limits and rate limits. "Context limit reached" is a failure of the job, not of the plan.
_LIMIT = re.compile(r"usage limit|session limit|weekly limit|monthly (?:spend )?limit|spend limit|\d-hour limit|hit your (?:\w+ ){0,4}limit|rate.?limit|out of extra usage|"
                    r"\bresets? (?:at )?\d|\bresets? (?:mon|tue|wed|thu|fri|sat|sun)|too many requests|overloaded|\b429\b|quota")

def classify(text: str) -> str:
    t = (text or "").lower().replace("\u2019", "'")
    if _SIGNED_OUT.search(t): return "signed_out"   # first: "Login reached its time limit" is a sign-in problem
    if _LIMIT.search(t): return "limit"
    return "failed"

def _no_constant(name):
    raise ValueError("NaN and infinity are not allowed")

def read_output(stdout: str, returncode: int):
    """(output, error_code). Claude's text is only used to pick a code; it is never passed on."""
    try:
        data = json.loads(stdout, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return None, classify(stdout) if returncode else "failed"
    if isinstance(data, list):  # stream-style array: take the final result entry
        data = next((x for x in reversed(data) if isinstance(x, dict) and x.get("type") == "result"), {})
    if not isinstance(data, dict): return None, "failed"
    if data.get("is_error") or returncode:
        return None, classify(str(data.get("result", "")))
    out = data.get("structured_output")
    if isinstance(out, dict): return out, ""
    res = data.get("result")
    if isinstance(res, dict): return res, ""
    if isinstance(res, str):
        s = res.strip()
        if s.startswith("```"):
            s = s.strip("`").removeprefix("json").strip()
        try:
            val = json.loads(s, parse_constant=_no_constant)
            if isinstance(val, dict): return val, ""
        except (ValueError, RecursionError):
            pass
    return None, "failed"

def _finite(x) -> bool:
    if isinstance(x, float): return math.isfinite(x)
    if isinstance(x, dict): return all(_finite(v) for v in x.values())
    if isinstance(x, list): return all(_finite(v) for v in x)
    return True

def valid_job(job) -> str:
    """'' if the job is well formed, else a reason (never the job's text)."""
    if not isinstance(job, dict) or not isinstance(job.get("id"), str) or not JOB_ID.match(job["id"]): return "bad id"
    if not isinstance(job.get("prompt"), str) or not job["prompt"]: return "bad prompt"
    if not isinstance(job.get("schema"), dict) or not _finite(job["schema"]): return "bad schema"
    t = job.get("timeout")
    if t is not None and (isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t)): return "bad timeout"
    return ""

NET_ERRORS = (OSError, ValueError, http.client.HTTPException)  # HTTPError is an OSError too

class Wally:
    def __init__(self, base: str, token: str):
        self.base, self.token = base.rstrip("/"), token
    def call(self, method, path, body=None, timeout=30):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        with _opener.open(req, timeout=timeout) as r:
            raw = r.read(8_000_000)
            return r.status, (json.loads(raw, parse_constant=_no_constant) if raw else None)
    def next(self):
        status, body = self.call("GET", "/api/ai/helper/next", timeout=POLL_WAIT)
        return body if status == 200 else None
    def cancelled(self, job_id) -> bool:
        """True when Wally says so, or no longer knows the job (404). Other failures mean "keep going"."""
        try:
            _, body = self.call("GET", f"/api/ai/helper/{job_id}", timeout=10)
        except urllib.error.HTTPError as e:
            code = e.code; e.close()
            return code == 404
        except NET_ERRORS:
            return False  # a failed check must not kill a good run
        return isinstance(body, dict) and body.get("cancelled") is True
    def result(self, job_id, ok: bool, output=None, error=None):
        body = {"ok": True, "output": output} if ok else {"ok": False, "error": error or "failed"}
        self.call("POST", f"/api/ai/helper/{job_id}/result", body)

def work_base() -> str:
    """Where each run's empty folder is made: the helper's own, private, not the shared /tmp (another
    user's CLAUDE.md there could otherwise be picked up)."""
    base = os.environ.get("WALLY_HELPER_WORK", "").strip() or os.path.join(
        os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache"), "wally-claude-helper")
    os.makedirs(base, mode=0o700, exist_ok=True)
    return base

def kill_group(proc):
    try: os.killpg(proc.pid, signal.SIGKILL)  # start_new_session made the process its own group leader
    except OSError: pass

def run_job(job: dict, claude: str, is_cancelled=lambda: False, cancel_every=None, base=None):
    """Run one job. Returns (output, error_code). However it ends (finish, time limit, cancel, Ctrl+C,
    SIGTERM) the whole process group is stopped and waited for before this returns or raises."""
    cancel_every = cancel_every or CANCEL_EVERY
    timeout = max(5, min(int(job.get("timeout") or 120), MAX_TIMEOUT))
    try:
        base = base or work_base()
        work = tempfile.mkdtemp(prefix="job-", dir=base)  # empty: nothing to read even if a tool slipped through
    except OSError:
        return None, "failed"
    proc = None
    try:
        try:
            proc = subprocess.Popen([claude, *claude_args(job["schema"])], cwd=work, env=clean_env(),
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    text=True, start_new_session=True)
        except (OSError, ValueError):
            return None, "failed"
        box = {}
        def feed():
            try: box["out"], _ = proc.communicate(job["prompt"], timeout=None)
            except Exception: box["out"] = ""
        t = threading.Thread(target=feed, daemon=True); t.start()
        deadline, reason = time.monotonic() + timeout, ""
        while t.is_alive():
            t.join(cancel_every)
            if not t.is_alive(): break
            if time.monotonic() > deadline: reason = "timeout"
            elif is_cancelled(): reason = "cancelled"
            if reason:
                kill_group(proc)
                t.join(10)
                break
        if reason: return None, reason
        return read_output(box.get("out", ""), proc.returncode)
    finally:
        if proc is not None:
            # Always stop the group, also after a normal finish: a child Claude started must not outlive the job.
            # (The group id stays valid while any member lives, so this cannot hit an unrelated process.)
            kill_group(proc)
            try: proc.wait(10)
            except subprocess.SubprocessError: pass
        shutil.rmtree(work, ignore_errors=True)

def deliver(wally: Wally, jid, ok, output, error, sleep=time.sleep, log=print, waits=(1, 2, 4, 8, 16)):
    """Post the result, retrying with growing waits so one failed request does not lose a finished answer."""
    for i, wait in enumerate((0,) + tuple(waits)):
        if wait: sleep(wait)
        try:
            wally.result(jid, ok=ok, output=output, error=error)
            return True
        except urllib.error.HTTPError as e:
            code = e.code; e.close()
            if code < 500 and code not in (408, 429):
                log(f"Wally refused the result (HTTP {code}); not retrying")
                return False
        except NET_ERRORS:
            pass
    log("could not deliver a result to Wally")
    return False

def serve(wally: Wally, claude: str, once=False, sleep=time.sleep, log=lambda m: print(m, flush=True), guard=None, base=None):
    delay = 1.0
    while True:
        try:
            job = wally.next()
            delay = 1.0
        except urllib.error.HTTPError as e:
            code = e.code; e.close()
            log(f"Wally answered HTTP {code}; retrying in {delay:.0f}s")
            if code in (401, 403): log("The helper token was refused. Check WALLY_AI_HELPER_TOKEN on both sides.")
            sleep(delay + random.random()); delay = min(delay * 2, 60)
            if once: return
            continue
        except NET_ERRORS:
            log(f"Wally is not reachable; retrying in {delay:.0f}s")
            sleep(delay + random.random()); delay = min(delay * 2, 60)
            if once: return
            continue
        if job is not None:
            bad = valid_job(job)
            jid = job.get("id") if isinstance(job, dict) else None
            if bad:
                log(f"ignored a malformed job ({bad})")
                if isinstance(jid, str) and JOB_ID.match(jid):
                    deliver(wally, jid, False, None, "failed", sleep, log)
            else:
                output, error = None, "failed"
                problem = guard.ensure() if guard else ""
                login = check_login(claude) if (guard and not problem) else ""
                if problem:
                    log(f"Refusing the job: {problem}")
                elif login:
                    error = login
                    log("Refusing the job: Claude Code is not signed in with a Claude plan on this server" if login == "signed_out"
                        else "Refusing the job: could not check the Claude Code sign-in")
                else:
                    try:
                        output, error = run_job(job, claude, is_cancelled=lambda: wally.cancelled(jid), base=base)
                    except Exception:  # never let one job stop the helper, and always report a result
                        output, error = None, "failed"
                if error == "cancelled":
                    log("job cancelled")
                elif deliver(wally, jid, not error, output, error, sleep, log):
                    log(f"job finished: {'ok' if not error else error}")
        if once: return

def main() -> int:
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        print("Refusing to run as root. Use a normal user: it is the one signed in to Claude Code.", file=sys.stderr); return 2
    url, token = os.environ.get("WALLY_HELPER_URL", "").strip(), os.environ.get("WALLY_AI_HELPER_TOKEN", "").strip()
    if not url.startswith(("http://", "https://")):
        print("WALLY_HELPER_URL is not set (for example http://127.0.0.1:8080).", file=sys.stderr); return 2
    if not (token.isascii() and token.isprintable() and not any(c.isspace() for c in token)):
        print("WALLY_AI_HELPER_TOKEN has a space, line break or unusual character in it; re-enter it without any.", file=sys.stderr); return 2
    if len(token) < MIN_TOKEN:
        print(f"WALLY_AI_HELPER_TOKEN must be at least {MIN_TOKEN} characters. Make one with:\n"
              '  python3 -c "import secrets; print(secrets.token_urlsafe(32))"', file=sys.stderr); return 2
    claude = os.environ.get("CLAUDE_BIN", "").strip() or shutil.which("claude")
    if not claude:
        print("Claude Code was not found. Install it, or set CLAUDE_BIN to its full path.", file=sys.stderr); return 2
    guard = Guard(claude)
    problem = guard.ensure()
    if problem:
        print(f"Refusing to run: {problem}. Update Claude Code.", file=sys.stderr); return 2
    # SIGTERM becomes an exception, so run_job's cleanup stops Claude before the helper exits.
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
        signal.signal(sig, lambda *a: sys.exit(0))
    print("Wally AI helper running. Press Ctrl+C to stop.", flush=True)
    try:
        serve(Wally(url, token), claude, guard=guard)
    except KeyboardInterrupt:
        pass
    return 0

if __name__ == "__main__":
    sys.exit(main())
