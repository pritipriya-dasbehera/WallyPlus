"""Tests with a fake `claude` program and a fake Wally. The real Claude Code is never run."""
import json
import os
import signal
import stat
import sys
import threading
import http.client
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import claude_helper as h

FAKE = '''#!{py}
import json, os, sys
if "--version" in sys.argv:
    print(os.environ.get("FAKE_VERSION", "1.0.0 (Claude Code)")); sys.exit(0)
if sys.argv[1:3] == ["auth", "status"]:
    # like the real one, this prints account details (invented here); the helper must not log them
    auth = os.environ.get("FAKE_AUTH", "plan")
    out = {{"plan": {{"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty"}},
           "token": {{"loggedIn": True, "authMethod": "oauth_token", "apiProvider": "firstParty"}},
           "apikey": {{"loggedIn": True, "authMethod": "api_key", "apiProvider": "firstParty"}},
           "console": {{"loggedIn": True, "authMethod": "console", "apiProvider": "firstParty"}},
           "cloud": {{"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "bedrock"}},
           "none": {{"loggedIn": False}}}}
    if auth == "garbage": print("not json"); sys.exit(0)
    if auth == "crash": sys.exit(3)
    print(json.dumps({{**out[auth], "email": "someone@example.invalid", "orgName": "Invented Org"}})); sys.exit(0)
if "--help" in sys.argv:
    print("Options:\\n" + "\\n".join("  " + f + "   Description. See also --bare" for f in {flags!r} if f not in os.environ.get("FAKE_HIDE", "").split(",")))
    for f in os.environ.get("FAKE_HIDE", "").split(","):
        if f: print(" " * 40 + f + " is only mentioned on a wrapped description line")
    sys.exit(0)
mode = os.environ.get("FAKE_MODE", "ok")
open(os.environ["FAKE_LOG"], "w").write(json.dumps({{"argv": sys.argv[1:], "env": sorted(os.environ), "cwd": os.getcwd(),
    "cwd_files": os.listdir("."), "stdin": sys.stdin.read(), "pid": os.getpid()}}))
if mode == "ok": print(json.dumps({{"type": "result", "is_error": False, "result": "", "structured_output": {{"n": 1}}}}))
elif mode == "text": print(json.dumps({{"is_error": False, "result": "```json\\n{{\\"n\\": 2}}\\n```"}}))
elif mode == "signed_out": print(json.dumps({{"is_error": True, "result": "Not logged in. Please run /login"}})); sys.exit(1)
elif mode == "limit": print(json.dumps({{"is_error": True, "result": "Claude usage limit reached. Your limit will reset at 5pm"}})); sys.exit(1)
elif mode == "garbage": print("not json")
elif mode == "leave_child":
    import subprocess
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    open(os.environ["FAKE_LOG"] + ".child", "w").write(str(child.pid))
    print(json.dumps({{"is_error": False, "result": "", "structured_output": {{"n": 1}}}}))
elif mode == "hang":
    import subprocess, time
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    open(os.environ["FAKE_LOG"] + ".child", "w").write(str(child.pid))
    time.sleep(60)
'''

@pytest.fixture(autouse=True)
def private_work_folder(tmp_path, monkeypatch):
    """Every test uses its own work folder, so none can create one in the real home folder."""
    monkeypatch.setenv("WALLY_HELPER_WORK", str(tmp_path / "work"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

@pytest.fixture
def fake(tmp_path, monkeypatch):
    p = tmp_path / "claude"
    p.write_text(FAKE.format(py=sys.executable, flags=list(h.REQUIRED_FLAGS)))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    # the fake is steered through variables, which the allowlist would otherwise remove
    monkeypatch.setattr(h, "ENV_ALLOW", h.ENV_ALLOW + ("FAKE_LOG", "FAKE_MODE", "FAKE_HIDE", "FAKE_VERSION", "FAKE_AUTH"))
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log.json"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    for k in ("CLAUDE_MODEL", "CLAUDE_EFFORT"):   # the machine's own settings must not change what the tests expect
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("WALLY_AI_HELPER_TOKEN", "t" * 40)
    monkeypatch.setenv("WALLY_HELPER_WORK", str(tmp_path / "work"))
    return p

SCHEMA = {"type": "object", "properties": {"n": {"type": "integer"}}}
JOB = {"id": "j1", "prompt": "Categorise: <data>Coffee</data>", "schema": SCHEMA, "timeout": 20}


def test_exact_arguments_and_no_tools(fake, tmp_path):
    out, err = h.run_job(JOB, str(fake))
    assert (out, err) == ({"n": 1}, "")
    rec = json.loads((tmp_path / "log.json").read_text())
    a = rec["argv"]
    assert a == ["-p", "--model", "haiku", "--effort", "high", "--output-format", "json", "--json-schema", json.dumps(SCHEMA), "--tools", "",
                 "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--permission-mode", "dontAsk",
                 "--no-session-persistence", "--safe-mode", "--restricted", "--settings", '{"disableAllHooks":true}', "--disable-slash-commands"]
    assert "--bare" not in a and "--dangerously-skip-permissions" not in a
    assert set(a) >= {f for f in h.REQUIRED_FLAGS if f != "--print"}
    assert a[a.index("--tools") + 1] == ""
    assert JOB["prompt"] not in " ".join(a)       # prompt is on stdin only
    assert rec["stdin"] == JOB["prompt"]

def test_model_and_effort_default_and_override(fake, tmp_path, monkeypatch):
    assert "--model" in h.REQUIRED_FLAGS and "--effort" in h.REQUIRED_FLAGS
    assert h.model_and_effort({}) == ("haiku", "high")
    assert h.model_and_effort({"CLAUDE_MODEL": "sonnet", "CLAUDE_EFFORT": "Low"}) == ("sonnet", "low")
    # a value that does not look right is ignored, so nothing stray reaches the command line
    assert h.model_and_effort({"CLAUDE_MODEL": "x --tools Bash", "CLAUDE_EFFORT": "ludicrous"}) == ("haiku", "high")
    monkeypatch.setenv("CLAUDE_MODEL", "opus"); monkeypatch.setenv("CLAUDE_EFFORT", "max")
    h.run_job(JOB, str(fake))
    a = json.loads((tmp_path / "log.json").read_text())["argv"]
    assert a[a.index("--model") + 1] == "opus" and a[a.index("--effort") + 1] == "max"

def test_clean_environment_and_empty_folder(fake, tmp_path, monkeypatch):
    for k in ("ANTHROPIC_FOO", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "AWS_SECRET_ACCESS_KEY", "SOME_OTHER_KEY", "OPENAI_API_KEY"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/somewhere"); monkeypatch.setenv("LC_ALL", "C")
    h.run_job(JOB, str(fake))
    rec = json.loads((tmp_path / "log.json").read_text())
    assert set(rec["env"]) <= {k for k in os.environ if k in h.ENV_ALLOW or k.startswith("LC_")} | {"PWD", "SHLVL", "_", "LC_CTYPE"}
    for k in ("ANTHROPIC_API_KEY", "WALLY_AI_HELPER_TOKEN", "ANTHROPIC_FOO", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK",
              "AWS_SECRET_ACCESS_KEY", "SOME_OTHER_KEY", "OPENAI_API_KEY"):
        assert k not in rec["env"]
    assert "CLAUDE_CONFIG_DIR" in rec["env"] and "LC_ALL" in rec["env"] and "PATH" in rec["env"]
    assert rec["cwd_files"] == []
    assert rec["cwd"].startswith(str(tmp_path / "work"))   # not the shared /tmp
    assert not os.path.exists(rec["cwd"])         # removed afterwards
    assert os.environ["ANTHROPIC_API_KEY"]        # the helper's own environment is untouched

def test_result_in_text_and_failures(fake, monkeypatch):
    for mode, want in [("text", ({"n": 2}, "")), ("signed_out", (None, "signed_out")),
                       ("limit", (None, "limit")), ("garbage", (None, "failed"))]:
        monkeypatch.setenv("FAKE_MODE", mode)
        assert h.run_job(JOB, str(fake)) == want

def test_timeout_and_cancel(fake, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "hang")
    t = time.monotonic()
    assert h.run_job({**JOB, "timeout": 5}, str(fake), cancel_every=1) == (None, "timeout")
    assert time.monotonic() - t < 15
    t = time.monotonic()
    assert h.run_job(JOB, str(fake), is_cancelled=lambda: True, cancel_every=1) == (None, "cancelled")
    assert time.monotonic() - t < 10

def test_a_flag_on_a_wrapped_description_line_is_not_a_definition(fake, monkeypatch):
    monkeypatch.setenv("FAKE_HIDE", "--restricted")
    assert h.option_names(" " * 40 + "--restricted is only mentioned") == set()
    assert "--restricted" in h.check_flags(str(fake))
    real = "  --tools <tools...>                    Built-in tools to make available: \"\" for\n" + " " * 40 + "--safe-mode and --restricted"
    assert h.option_names(real) == {"--tools"}

def test_flag_check_needs_a_definition_not_a_mention(monkeypatch):
    helptext = "Options:\n  -p, --print   Print. Also works with --safe-mode and --restricted\n  --tools <t>   Tools (see --settings)\n"
    assert h.option_names(helptext) == {"--print", "--tools"}
    assert h.option_names("  --allowedTools, --allowed-tools <tools...>  x") == {"--allowedTools", "--allowed-tools"}

def test_guard_rechecks_when_version_changes(fake, monkeypatch):
    g = h.Guard(str(fake))
    assert g.ensure() == ""
    monkeypatch.setenv("FAKE_HIDE", "--restricted")
    assert g.ensure() == ""                      # same version: not rechecked
    monkeypatch.setenv("FAKE_VERSION", "2.0.0")
    assert "--restricted" in g.ensure()

def test_refuses_when_a_restricting_flag_is_missing(fake, monkeypatch):
    assert h.check_flags(str(fake)) == ""
    for flag in ("--tools", "--safe-mode", "--restricted", "--settings", "--disable-slash-commands"):
        monkeypatch.setenv("FAKE_HIDE", flag)
        assert flag in h.check_flags(str(fake))
    assert h.check_flags("/nonexistent/claude")

def test_read_output_never_passes_claude_text_on():
    out, err = h.read_output(json.dumps({"is_error": True, "result": "secret text sk-123"}), 1)
    assert out is None and err == "failed"

def test_dotenv_real_env_wins(tmp_path):
    p = tmp_path / ".env"; p.write_text("# c\nA=1\nB='two'\n")
    env = {"A": "keep"}
    h.load_dotenv(str(p), env)
    assert env == {"A": "keep", "B": "two"}
    h.load_dotenv(str(tmp_path / "missing"), env)

class FakeWally:
    """Serves the three endpoints and records what it was sent."""
    def __init__(self, jobs, token="x" * 40, cancelled=False, fail_first=0):
        self.jobs, self.token, self.cancelled, self.fail_first = list(jobs), token, cancelled, fail_first
        self.results, self.auth, self.hits = [], [], 0
        outer = self
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def _auth(self):
                outer.auth.append(self.headers.get("Authorization"))
                if self.headers.get("Authorization") != f"Bearer {outer.token}":
                    self.send_response(401); self.end_headers(); return False
                return True
            def _send(self, code, body=None):
                self.send_response(code); self.send_header("Content-Type", "application/json"); self.end_headers()
                if body is not None: self.wfile.write(json.dumps(body).encode())
            def do_GET(self):
                if not self._auth(): return
                outer.hits += 1
                if outer.hits <= outer.fail_first: return self._send(503)
                if self.path == "/api/ai/helper/next":
                    return self._send(200, outer.jobs.pop(0)) if outer.jobs else self._send(204)
                if self.path.startswith("/api/ai/helper/"): return self._send(200, {"cancelled": outer.cancelled})
                self._send(404)
            def do_POST(self):
                if not self._auth(): return
                n = int(self.headers.get("Content-Length", 0))
                outer.results.append((self.path, json.loads(self.rfile.read(n))))
                self._send(200, {})
        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
    def close(self): self.srv.shutdown(); self.srv.server_close()

@pytest.fixture
def wally():
    made = []
    def make(*a, **k):
        w = FakeWally(*a, **k); made.append(w); return w
    yield make
    for w in made: w.close()

def test_serve_posts_result(fake, wally):
    w = wally([JOB])
    h.serve(h.Wally(w.url, "x" * 40), str(fake), once=True, log=lambda m: None)
    assert w.results == [("/api/ai/helper/j1/result", {"ok": True, "output": {"n": 1}})]
    assert set(w.auth) == {"Bearer " + "x" * 40}

def test_serve_posts_error_code(fake, wally, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "signed_out")
    w = wally([JOB])
    h.serve(h.Wally(w.url, "x" * 40), str(fake), once=True, log=lambda m: None)
    assert w.results == [("/api/ai/helper/j1/result", {"ok": False, "error": "signed_out"})]

def test_no_job_is_quiet(fake, wally):
    w = wally([])
    h.serve(h.Wally(w.url, "x" * 40), str(fake), once=True, log=lambda m: None)
    assert w.results == []

def test_cancelled_job_posts_nothing(fake, wally, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "hang")
    monkeypatch.setattr(h, "CANCEL_EVERY", 1)
    w = wally([JOB], cancelled=True)
    h.serve(h.Wally(w.url, "x" * 40), str(fake), once=True, log=lambda m: None)
    assert w.results == []

def test_retries_with_growing_waits(wally):
    w = wally([], fail_first=10**6)
    waits = []
    # keep the loop going by letting serve stop after a few failures
    def sleep(s):
        waits.append(s)
        if len(waits) >= 4: raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        h.serve(h.Wally(w.url, "x" * 40), "unused", sleep=sleep, log=lambda m: None)
    base = [int(x) for x in waits]
    assert base == [1, 2, 4, 8]

def test_unreachable_wally_retries(monkeypatch):
    waits = []
    def sleep(s):
        waits.append(s)
        if len(waits) >= 3: raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        h.serve(h.Wally("http://127.0.0.1:1", "x" * 40), "unused", sleep=sleep, log=lambda m: None)
    assert [int(x) for x in waits] == [1, 2, 4]

def test_wrong_token_is_reported_not_crashed(wally):
    w = wally([JOB], token="y" * 40)
    msgs = []
    h.serve(h.Wally(w.url, "x" * 40), "unused", once=True, log=msgs.append)
    assert any("token was refused" in m for m in msgs)
    assert w.results == []

def test_redirects_are_not_followed(tmp_path):
    from http.server import BaseHTTPRequestHandler as B
    seen = []
    class Evil(B):
        def log_message(self, *a): pass
        def do_GET(self): seen.append(self.headers.get("Authorization")); self.send_response(200); self.end_headers()
    evil = HTTPServer(("127.0.0.1", 0), Evil)
    threading.Thread(target=evil.serve_forever, daemon=True).start()
    class Redir(B):
        def log_message(self, *a): pass
        def do_GET(self): self.send_response(302); self.send_header("Location", f"http://127.0.0.1:{evil.server_port}/"); self.end_headers()
    r = HTTPServer(("127.0.0.1", 0), Redir)
    threading.Thread(target=r.serve_forever, daemon=True).start()
    with pytest.raises(Exception):
        h.Wally(f"http://127.0.0.1:{r.server_port}", "x" * 40).next()
    assert seen == []
    r.shutdown(); evil.shutdown()

def test_main_refuses_short_token_and_bad_url(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(h, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("WALLY_HELPER_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("WALLY_AI_HELPER_TOKEN", "short")
    if hasattr(os, "geteuid") and os.geteuid() == 0: pytest.skip("root")
    assert h.main() == 2
    err = capsys.readouterr().err
    assert "32 characters" in err and "short" not in err.replace("32 characters", "").replace("shortest", "")
    monkeypatch.setenv("WALLY_HELPER_URL", "")
    assert h.main() == 2


@pytest.mark.parametrize("text,want", [
    ("You've hit your session limit \u00b7 resets 3:45pm", "limit"),
    ("You\u2019ve hit your weekly limit \u00b7 resets Mon 9am", "limit"),
    ("You've hit your monthly spend limit", "limit"),
    ("5-hour limit reached \u2219 resets 3pm", "limit"),
    ("Claude usage limit reached. Your limit will reset at 5pm", "limit"),
    ("API Error: 429 rate_limit_error", "limit"),
    ("You're out of extra usage", "limit"),
    ("Not logged in \u00b7 Please run /login", "signed_out"),
    ("Invalid API key", "signed_out"),
    ("OAuth token has expired", "signed_out"),
    ("Login reached its time limit \u00b7 Please run /login", "signed_out"),
    ("Login expired", "signed_out"),
    ("Context limit reached", "failed"),
    ("prompt is too long: context limit exceeded", "failed"),
    ("something odd happened", "failed"),
    ("", "failed"),
])
def test_classify_documented_texts(text, want):
    assert h.classify(text) == want

def pid_alive(pid):
    try: os.kill(pid, 0)
    except OSError: return False
    # a zombie still answers signal 0; check /proc state
    try: return open(f"/proc/{pid}/stat").read().split(")")[-1].split()[0] != "Z"
    except OSError: return False

def wait_dead(pid, secs=5):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if not pid_alive(pid): return True
        time.sleep(0.1)
    return False

@pytest.mark.parametrize("how", [KeyboardInterrupt, SystemExit])
def test_interrupt_stops_claude_and_its_children(fake, tmp_path, monkeypatch, how):
    monkeypatch.setenv("FAKE_MODE", "hang")
    def interrupt():
        raise how()
    with pytest.raises(how):
        h.run_job(JOB, str(fake), is_cancelled=interrupt, cancel_every=1)
    rec = json.loads((tmp_path / "log.json").read_text())
    child = int((tmp_path / "log.json.child").read_text())
    assert wait_dead(rec["pid"]) and wait_dead(child)

def test_timeout_also_stops_children(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "hang")
    assert h.run_job({**JOB, "timeout": 5}, str(fake), cancel_every=1) == (None, "timeout")
    assert wait_dead(int((tmp_path / "log.json.child").read_text()))

def test_sigterm_stops_the_helper_and_claude(fake, tmp_path, wally):
    import subprocess
    w = wally([JOB])
    wrapper = tmp_path / "claude-wrapper"   # the real helper strips FAKE_* from Claude's environment
    wrapper.write_text(f'#!/bin/sh\nFAKE_MODE=hang FAKE_LOG={tmp_path / "log.json"} exec {fake} "$@"\n')
    wrapper.chmod(0o755)
    env = {**os.environ, "CLAUDE_BIN": str(wrapper), "WALLY_HELPER_URL": w.url,
           "WALLY_AI_HELPER_TOKEN": "x" * 40, "WALLY_HELPER_WORK": str(tmp_path / "work")}
    if hasattr(os, "geteuid") and os.geteuid() == 0: pytest.skip("root")
    p = subprocess.Popen([sys.executable, h.__file__], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    end = time.monotonic() + 15
    while time.monotonic() < end and not (tmp_path / "log.json.child").exists(): time.sleep(0.1)
    assert (tmp_path / "log.json.child").exists()
    p.send_signal(signal.SIGTERM)
    p.wait(timeout=15)
    assert wait_dead(int((tmp_path / "log.json.child").read_text()))

@pytest.mark.parametrize("body", [None, [], "x", 5, {"cancelled": "yes"}, {"cancelled": 1}, {}])
def test_malformed_cancel_answers_mean_not_cancelled(body, monkeypatch):
    w = h.Wally("http://x", "t")
    monkeypatch.setattr(w, "call", lambda *a, **k: (200, body))
    assert w.cancelled("j1") is False

def test_cancel_check_survives_protocol_errors(monkeypatch):
    w = h.Wally("http://x", "t")
    for exc in (http.client.BadStatusLine("x"), http.client.IncompleteRead(b""), ValueError("x"), OSError("x")):
        monkeypatch.setattr(w, "call", lambda *a, _e=exc, **k: (_ for _ in ()).throw(_e))
        assert w.cancelled("j1") is False

def test_unknown_job_counts_as_cancelled(wally):
    w = wally([])
    assert h.Wally(w.url, "x" * 40).cancelled("nope") is False  # fake answers 200 with cancelled=false
    class NotFound(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self): self.send_response(404); self.end_headers()
    srv = HTTPServer(("127.0.0.1", 0), NotFound)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try: assert h.Wally(f"http://127.0.0.1:{srv.server_port}", "t").cancelled("j") is True
    finally: srv.shutdown()

@pytest.mark.parametrize("job", [
    None, [], "x", {}, {"id": "../x", "prompt": "p", "schema": {}}, {"id": "a b", "prompt": "p", "schema": {}},
    {"id": "j", "prompt": 5, "schema": {}}, {"id": "j", "prompt": "", "schema": {}}, {"id": "j", "prompt": "p", "schema": []},
    {"id": "j", "prompt": "p", "schema": {"x": float("nan")}}, {"id": "j", "prompt": "p", "schema": {}, "timeout": "soon"},
    {"id": "j", "prompt": "p", "schema": {}, "timeout": float("inf")}, {"id": "j", "prompt": "p", "schema": {}, "timeout": True},
])
def test_malformed_jobs_are_rejected(job):
    assert h.valid_job(job)

def test_serve_survives_malformed_jobs_and_reports_when_it_can(fake, wally):
    w = wally([{"id": "bad", "prompt": 5, "schema": {}}, "junk"])
    msgs = []
    h.serve(h.Wally(w.url, "x" * 40), str(fake), once=True, log=msgs.append)
    assert w.results == [("/api/ai/helper/bad/result", {"ok": False, "error": "failed"})]
    h.serve(h.Wally(w.url, "x" * 40), str(fake), once=True, log=msgs.append)  # the "junk" job: nothing to report to
    assert len(w.results) == 1

def test_missing_claude_program_reports_failed(wally):
    w = wally([JOB])
    h.serve(h.Wally(w.url, "x" * 40), "/nonexistent/claude", once=True, log=lambda m: None)
    assert w.results == [("/api/ai/helper/j1/result", {"ok": False, "error": "failed"})]

def test_result_post_is_retried_with_growing_waits():
    calls, waits = [], []
    class W:
        def result(self, *a, **k):
            calls.append(1)
            if len(calls) < 4: raise OSError("down")
    assert h.deliver(W(), "j", True, {"n": 1}, None, sleep=waits.append, log=lambda m: None)
    assert len(calls) == 4 and waits == [1, 2, 4]

def test_result_post_gives_up_and_does_not_retry_refusals():
    waits = []
    class Down:
        def result(self, *a, **k): raise OSError("down")
    assert not h.deliver(Down(), "j", True, {}, None, sleep=waits.append, log=lambda m: None)
    assert waits == [1, 2, 4, 8, 16]
    import urllib.error
    class Gone:
        n = 0
        def result(self, *a, **k):
            Gone.n += 1; raise urllib.error.HTTPError("u", 404, "nf", {}, None)
    waits.clear()
    assert not h.deliver(Gone(), "j", True, {}, None, sleep=waits.append, log=lambda m: None)
    assert Gone.n == 1 and waits == []

def test_not_a_number_answers_are_rejected():
    for text in ('{"n": NaN}', '{"n": Infinity}', '{"n": -Infinity}'):
        assert h.read_output(json.dumps({"is_error": False, "result": text}), 0) == (None, "failed")
    assert h.read_output('{"is_error": false, "structured_output": {"n": NaN}}', 0) == (None, "failed")

def test_deeply_nested_output_does_not_crash():
    assert h.read_output("[" * 100000, 0) == (None, "failed")
    assert h.read_output(json.dumps({"is_error": False, "result": "{" * 100000}), 0) == (None, "failed")

def test_env_example_values_are_all_empty():
    for line in (Path(__file__).parent / ".env.example").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            assert line.split("=", 1)[1].strip() == "", line


@pytest.mark.parametrize("auth,want", [("plan", ""), ("token", ""), ("apikey", "signed_out"), ("console", "signed_out"),
                                       ("cloud", "signed_out"), ("none", "signed_out"), ("garbage", "failed"), ("crash", "failed")])
def test_login_check(fake, monkeypatch, auth, want):
    monkeypatch.setenv("FAKE_AUTH", auth)
    assert h.check_login(str(fake)) == want
    assert h.check_login("/nonexistent/claude") == "failed"

@pytest.mark.parametrize("method", ["claudeai", "claude_ai", "ClaudeAI"])
def test_undocumented_login_names_are_not_a_plan_login(monkeypatch, method):
    monkeypatch.setattr(h, "_run_claude", lambda *a: json.dumps({"loggedIn": True, "authMethod": method, "apiProvider": "firstParty"}))
    assert h.check_login("claude") == "signed_out"

def test_jobs_run_only_with_a_plan_login_and_account_details_are_never_logged(fake, wally, monkeypatch):
    msgs = []
    for auth, code in (("plan", None), ("apikey", "signed_out"), ("none", "signed_out"), ("crash", "failed")):
        monkeypatch.setenv("FAKE_AUTH", auth)
        w = wally([JOB])
        h.serve(h.Wally(w.url, "x" * 40), str(fake), once=True, log=msgs.append, guard=h.Guard(str(fake)))
        want = {"ok": True, "output": {"n": 1}} if code is None else {"ok": False, "error": code}
        assert w.results == [("/api/ai/helper/j1/result", want)], auth
    joined = " ".join(msgs)
    assert "someone@example" not in joined and "Invented Org" not in joined and "claude.ai" not in joined

def test_a_normal_finish_does_not_leave_a_child_running(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "leave_child")
    assert h.run_job(JOB, str(fake)) == ({"n": 1}, "")
    assert wait_dead(int((tmp_path / "log.json.child").read_text()))

@pytest.mark.parametrize("sig", [signal.SIGHUP, signal.SIGQUIT, signal.SIGINT])
def test_other_signals_also_stop_claude(fake, tmp_path, wally, sig):
    import subprocess
    w = wally([JOB])
    wrapper = tmp_path / "claude-wrapper"
    wrapper.write_text(f'#!/bin/sh\nFAKE_MODE=hang FAKE_LOG={tmp_path / "log.json"} exec {fake} "$@"\n')
    wrapper.chmod(0o755)
    env = {**os.environ, "CLAUDE_BIN": str(wrapper), "WALLY_HELPER_URL": w.url, "WALLY_AI_HELPER_TOKEN": "x" * 40,
           "WALLY_HELPER_WORK": str(tmp_path / "work")}
    if hasattr(os, "geteuid") and os.geteuid() == 0: pytest.skip("root")
    p = subprocess.Popen([sys.executable, h.__file__], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    end = time.monotonic() + 15
    while time.monotonic() < end and not (tmp_path / "log.json.child").exists(): time.sleep(0.1)
    assert (tmp_path / "log.json.child").exists()
    p.send_signal(sig)
    p.wait(timeout=15)
    assert wait_dead(int((tmp_path / "log.json.child").read_text()))

@pytest.mark.parametrize("bad", ["a b" + "x" * 40, "k\u00e9y" + "x" * 40, "tab\t" + "x" * 40, "line\nbreak" + "x" * 40])
def test_main_refuses_a_token_with_odd_characters(monkeypatch, capsys, bad):
    monkeypatch.setattr(h, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("WALLY_HELPER_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("WALLY_AI_HELPER_TOKEN", bad)
    if hasattr(os, "geteuid") and os.geteuid() == 0: pytest.skip("root")
    assert h.main() == 2
    assert "unusual character" in capsys.readouterr().err

def test_no_test_touches_the_real_home_folder(tmp_path):
    assert os.environ["WALLY_HELPER_WORK"].startswith(str(tmp_path))
    assert h.work_base().startswith(str(tmp_path))
