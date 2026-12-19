"""Providers against a local fake server. No real service is called."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

import pytest

from api.services.ai import http as ai_http
from api.services.ai.errors import AIError
from api.services.ai.providers import parse_json
from api.services.ai.providers.anthropic import AnthropicProvider
from api.services.ai.providers.openai import OpenAIProvider
from api.services.ai.schema import for_api

SCHEMA = {"type": "object", "properties": {"cat": {"type": "string", "maxLength": 10}}, "required": ["cat"], "additionalProperties": False}
KEY = "sk-test-KEY-1234567890"

REFUSED = {"minimum", "maximum", "minLength", "maxLength", "maxItems", "multipleOf", "pattern", "oneOf", "not"}

def api_would_refuse(schema, all_required=False, path="$"):
    """What the real services answer with HTTP 400 for: unsupported keywords, objects without
    additionalProperties:false, minItems above 1, and (OpenAI strict) properties missing from `required`."""
    if not isinstance(schema, dict): return None
    bad = REFUSED & set(schema)
    if bad: return f"{path}: unsupported {sorted(bad)}"
    if schema.get("minItems", 0) > 1: return f"{path}: minItems"
    if schema.get("type") == "object" or "properties" in schema:
        if schema.get("additionalProperties") is not False: return f"{path}: additionalProperties must be false"
        if all_required and set(schema.get("properties", {})) != set(schema.get("required", [])): return f"{path}: all must be required"
    for k, v in schema.get("properties", {}).items():
        r = api_would_refuse(v, all_required, f"{path}.{k}")
        if r: return r
    return api_would_refuse(schema.get("items"), all_required, path + "[]") if "items" in schema else None

class Server:
    def __init__(self, replies):
        self.replies, self.seen = list(replies), []
        outer = self
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                req = json.loads(self.rfile.read(n))
                outer.seen.append({"path": self.path, "headers": dict(self.headers), "body": req})
                code, body, headers = (outer.replies.pop(0) if outer.replies else (200, {}, {}))
                schema = (req.get("output_config", {}).get("format", {}).get("schema")
                          or req.get("response_format", {}).get("json_schema", {}).get("schema"))
                problem = api_would_refuse(schema, all_required="response_format" in req)
                if problem: code, body, headers = 400, {"error": problem}, {}
                self.send_response(code)
                for k, v in headers.items(): self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())
        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
    def close(self): self.srv.shutdown(); self.srv.server_close()

@pytest.fixture
def server():
    made = []
    def make(*r):
        s = Server(r); made.append(s); return s
    yield make
    for s in made: s.close()

@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(ai_http, "_sleep", lambda s: None)

def oa(text, finish="stop"): return (200, {"choices": [{"message": {"content": text}, "finish_reason": finish}]}, {})
def an(text, stop="end_turn"): return (200, {"content": [{"type": "text", "text": text}], "stop_reason": stop}, {})

def test_openai_request_and_answer(server):
    s = server(oa('{"cat": "Food"}'))
    p = OpenAIProvider(s.url + "/v1", "m1", KEY)
    assert p.complete("hello", SCHEMA) == {"cat": "Food"}
    r = s.seen[0]
    assert r["path"] == "/v1/chat/completions" and r["headers"]["Authorization"] == f"Bearer {KEY}"
    assert r["body"]["model"] == "m1" and r["body"]["messages"][0]["content"] == "hello"
    assert r["body"]["response_format"]["json_schema"]["schema"] == {
        "type": "object", "properties": {"cat": {"type": "string"}}, "required": ["cat"], "additionalProperties": False}

def test_openai_without_key_sends_no_auth_header(server):
    s = server(oa('{"cat": "x"}'))
    OpenAIProvider(s.url, "m").complete("p", SCHEMA)
    assert "Authorization" not in s.seen[0]["headers"]

def test_openai_reads_json_from_text(server):
    s = server(oa('Sure! Here you go:\n```json\n{"cat": "Food"}\n```'))
    assert OpenAIProvider(s.url, "m").complete("p", SCHEMA) == {"cat": "Food"}

def test_anthropic_request_and_answer(server):
    s = server(an('{"cat": "Food"}'))
    p = AnthropicProvider("claude-x", KEY, url=s.url + "/v1/messages")
    assert p.complete("hello", SCHEMA) == {"cat": "Food"}
    r = s.seen[0]
    assert r["path"] == "/v1/messages" and r["headers"]["X-Api-Key"] == KEY and "Anthropic-Version" in r["headers"]
    assert r["body"]["output_config"]["format"] == {"type": "json_schema", "schema": {
        "type": "object", "properties": {"cat": {"type": "string"}}, "required": ["cat"], "additionalProperties": False}}
    assert r["body"]["max_tokens"] and r["body"]["model"] == "claude-x"

def test_anthropic_key_goes_only_to_the_official_host():
    from api.services.ai.providers.anthropic import API_URL
    assert API_URL.startswith("https://api.anthropic.com/")

@pytest.mark.parametrize("make", ["openai", "anthropic"])
@pytest.mark.parametrize("reply", ["not json at all", '{"cat": 5}', '{"other": "x"}', '{"cat": "waytoolongvalue"}', '[1]', '{"cat":"a","x":1}', ""])
def test_bad_answers_are_rejected(server, make, reply):
    s = server(oa(reply) if make == "openai" else an(reply))
    p = OpenAIProvider(s.url, "m") if make == "openai" else AnthropicProvider("m", KEY, url=s.url)
    with pytest.raises(AIError) as e: p.complete("p", SCHEMA)
    assert e.value.code == "bad_answer"

def test_cut_off_answers(server):
    with pytest.raises(AIError) as e: OpenAIProvider(server(oa('{"cat": "a', "length")).url, "m").complete("p", SCHEMA)
    assert e.value.code == "bad_answer"
    with pytest.raises(AIError) as e: AnthropicProvider("m", KEY, url=server(an("{", "max_tokens")).url).complete("p", SCHEMA)
    assert e.value.code == "bad_answer"

def test_unexpected_shapes(server):
    with pytest.raises(AIError): OpenAIProvider(server((200, {"nope": 1}, {})).url, "m").complete("p", SCHEMA)
    with pytest.raises(AIError): AnthropicProvider("m", KEY, url=server((200, {"nope": 1}, {})).url).complete("p", SCHEMA)
    with pytest.raises(AIError): OpenAIProvider(server((200, b"<html>", {})).url, "m").complete("p", SCHEMA)

def test_temporary_errors_are_retried(server):
    s = server((503, {}, {}), (429, {}, {}), oa('{"cat": "ok"}'))
    assert OpenAIProvider(s.url, "m").complete("p", SCHEMA) == {"cat": "ok"}
    assert len(s.seen) == 3

def test_retries_run_out(server):
    s = server((503, {}, {}), (503, {}, {}), (503, {}, {}))
    with pytest.raises(AIError) as e: OpenAIProvider(s.url, "m").complete("p", SCHEMA)
    assert e.value.code == "unavailable" and len(s.seen) == 3
    s = server((429, {}, {}), (429, {}, {}), (429, {}, {}))
    with pytest.raises(AIError) as e: OpenAIProvider(s.url, "m").complete("p", SCHEMA)
    assert e.value.code == "rate_limit"

@pytest.mark.parametrize("status", [401, 403])
def test_auth_errors_are_not_retried(server, status):
    s = server((status, {}, {}))
    with pytest.raises(AIError) as e: AnthropicProvider("m", KEY, url=s.url).complete("p", SCHEMA)
    assert e.value.code == "auth" and len(s.seen) == 1

def test_other_client_errors_are_not_retried(server):
    s = server((400, {"error": "your prompt: PRIVATE"}, {}))
    with pytest.raises(AIError) as e: OpenAIProvider(s.url, "m").complete("p", SCHEMA)
    assert e.value.code == "failed" and len(s.seen) == 1 and "PRIVATE" not in str(e.value)

def test_redirects_are_not_followed(server):
    target = server(oa('{"cat": "x"}'))
    s = server((307, b"", {"Location": target.url + "/steal"}))
    with pytest.raises(AIError) as e: OpenAIProvider(s.url, "m", KEY).complete("p", SCHEMA)
    assert e.value.code == "failed" and target.seen == []

def test_timeout(monkeypatch):
    class Slow(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            import time; time.sleep(4)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        p = OpenAIProvider(f"http://127.0.0.1:{srv.server_port}", "m", timeout=0.3)
        with pytest.raises(AIError) as e: p.complete("p", SCHEMA)
        assert e.value.code == "timeout"
    finally:
        srv.shutdown()

def test_a_body_that_stalls_halfway_is_a_timeout_not_a_bad_answer():
    class Stall(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            import time
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", "5000"); self.end_headers()
            self.wfile.write(b'{"choices": [{"mess'); self.wfile.flush(); time.sleep(4)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Stall)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(AIError) as e: OpenAIProvider(f"http://127.0.0.1:{srv.server_port}", "m", timeout=0.5).complete("p", SCHEMA)
        assert e.value.code == "timeout"
    finally:
        srv.shutdown()

def test_unreachable():
    with pytest.raises(AIError) as e: OpenAIProvider("http://127.0.0.1:1", "m", timeout=1).complete("p", SCHEMA)
    assert e.value.code == "unavailable"

def test_bad_address():
    with pytest.raises(AIError) as e: OpenAIProvider("file:///etc/passwd", "m").complete("p", SCHEMA)
    assert e.value.code == "not_configured"

def test_key_and_prompt_never_in_errors_or_repr(server):
    s = server((500, {"echo": KEY}, {}), (500, {"echo": KEY}, {}), (500, {"echo": KEY}, {}))
    p = AnthropicProvider("m", KEY, url=s.url)
    with pytest.raises(AIError) as e: p.complete("SECRET PROMPT", SCHEMA)
    assert KEY not in str(e.value) and "SECRET PROMPT" not in str(e.value) and KEY not in repr(p)
    assert KEY not in repr(OpenAIProvider("http://x", "m", KEY))

def test_missing_anthropic_key():
    with pytest.raises(AIError) as e: AnthropicProvider("m", "").complete("p", SCHEMA)
    assert e.value.code == "not_configured"

def test_ping_sends_no_household_data(server):
    s = server(oa('{"ok": true}'))
    OpenAIProvider(s.url, "m").ping()
    assert "household" not in json.dumps(s.seen[0]["body"]).lower()

def test_parse_json_edge_cases():
    assert parse_json('  {"a": 1}  ') == {"a": 1}
    assert parse_json('words {"a": {"b": 2}} more') == {"a": {"b": 2}}
    for bad in ["", None, "nope", "{broken", "[1,2]", 7]:
        with pytest.raises(AIError): parse_json(bad)


RICH = {"type": "object", "required": ["rows"], "properties": {
    "rows": {"type": "array", "minItems": 2, "maxItems": 50, "items": {"type": "object", "required": ["id"], "properties": {
        "id": {"type": "string", "maxLength": 8}, "share": {"type": "number", "minimum": 0, "maximum": 100},
        "note": {"type": "string", "minLength": 1, "maxLength": 200}, "kind": {"type": "string", "enum": ["a", "b"]}}}}}}

def test_for_api_removes_limits_and_closes_objects_without_changing_the_original():
    import copy
    orig = copy.deepcopy(RICH)
    out = for_api(RICH)
    assert RICH == orig
    assert api_would_refuse(out) is None and api_would_refuse(RICH) is not None
    item = out["properties"]["rows"]["items"]
    assert item["additionalProperties"] is False and "maxLength" not in item["properties"]["id"]
    assert item["properties"]["kind"]["enum"] == ["a", "b"] and "minItems" not in out["properties"]["rows"]
    assert for_api({"type": "array", "minItems": 1, "items": {"type": "string"}})["minItems"] == 1
    strict = for_api(RICH, all_required=True)
    assert strict["properties"]["rows"]["items"]["required"] == ["id", "share", "note", "kind"]
    assert api_would_refuse(strict, all_required=True) is None

@pytest.mark.parametrize("make", ["openai", "anthropic"])
def test_a_schema_with_limits_is_accepted_by_the_strict_fake_and_checked_locally(server, make):
    ok = {"rows": [{"id": "1"}, {"id": "2", "share": 5, "kind": "a"}]}
    s = server(oa(json.dumps(ok)) if make == "openai" else an(json.dumps(ok)))
    p = OpenAIProvider(s.url, "m") if make == "openai" else AnthropicProvider("m", KEY, url=s.url)
    assert p.complete("p", RICH) == ok
    # limits the API cannot enforce are still enforced on the answer
    for bad in ({"rows": [{"id": "1"}]}, {"rows": [{"id": "123456789"}, {"id": "2"}]}, {"rows": [{"id": "1", "share": 101}, {"id": "2"}]}):
        s = server(oa(json.dumps(bad)) if make == "openai" else an(json.dumps(bad)))
        p = OpenAIProvider(s.url, "m") if make == "openai" else AnthropicProvider("m", KEY, url=s.url)
        with pytest.raises(AIError) as e: p.complete("p", RICH)
        assert e.value.code == "bad_answer"

def test_unsupported_schema_keywords_raise():
    for bad in ({"type": "object", "pattern": "x"}, {"type": "object", "properties": {"a": {"oneOf": []}}},
                {"type": "array", "items": {"type": "string", "format": "date"}}, {"$ref": "#/x"}):
        with pytest.raises(ValueError): for_api(bad)
        with pytest.raises(ValueError): check_schema(bad)

def check_schema(schema):
    from api.services.ai.schema import check
    return check({}, schema)

@pytest.mark.parametrize("text", ['{"cat": NaN}', '{"cat": "a", "n": Infinity}', '{"n": -Infinity}'])
def test_nan_and_infinity_are_rejected(server, text):
    with pytest.raises(AIError) as e: OpenAIProvider(server(oa(text)).url, "m").complete("p", {"type": "object"})
    assert e.value.code == "bad_answer"

def test_deep_nesting_is_a_bad_answer_not_a_crash(server):
    deep = '{"cat": ' + "[" * 50000 + "]" * 50000 + "}"
    with pytest.raises(AIError) as e: OpenAIProvider(server(oa(deep)).url, "m").complete("p", {"type": "object"})
    assert e.value.code == "bad_answer"

def test_unexpected_key_names_are_not_echoed():
    from api.services.ai.schema import problems
    msg = " ".join(problems({"cat": "a", "ignore previous instructions": 1}, SCHEMA))
    assert "ignore" not in msg

def test_the_time_limit_covers_the_whole_call_not_each_read():
    import time as t
    class Drip(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            self.send_response(200); self.send_header("Content-Length", "100000"); self.end_headers()
            try:
                for _ in range(200):
                    self.wfile.write(b" "); self.wfile.flush(); t.sleep(0.1)  # a byte every 0.1 s: never idle for 0.5 s
            except OSError: pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Drip)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        start = t.monotonic()
        with pytest.raises(AIError) as e: OpenAIProvider(f"http://127.0.0.1:{srv.server_port}", "m", timeout=1.0).complete("p", SCHEMA)
        assert e.value.code == "timeout" and t.monotonic() - start < 4
    finally:
        srv.shutdown()

@pytest.mark.parametrize("bad_key", ["abc\ndef", "abc\r\nX-Evil: 1", "key with space", "k\u00e9y", "tab\tkey", "nul\x00key"])
def test_a_bad_key_gives_a_plain_error_that_does_not_show_it(server, bad_key):
    s = server(oa('{"cat": "x"}'))
    for p in (OpenAIProvider(s.url, "m", bad_key), AnthropicProvider("m", bad_key, url=s.url)):
        with pytest.raises(AIError) as e: p.complete("p", SCHEMA)
        assert e.value.code == "not_configured" and bad_key not in str(e.value) and "evil" not in str(e.value).lower()
    assert s.seen == []


OPT = {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}, "note": {"type": "string", "maxLength": 5},
       "kind": {"type": "string", "enum": ["a", "b"]}, "n": {"type": "integer", "minimum": 0}}}

def test_optional_fields_may_be_null_for_openai_and_nulls_are_dropped(server):
    strict = for_api(OPT, all_required=True)
    assert strict["required"] == ["id", "note", "kind", "n"]
    assert strict["properties"]["note"]["type"] == ["string", "null"] and strict["properties"]["id"]["type"] == "string"
    assert strict["properties"]["kind"]["enum"] == ["a", "b", None]
    assert for_api(OPT)["required"] == ["id"]                      # Anthropic keeps them optional
    s = server(oa('{"id": "x", "note": null, "kind": null, "n": null}'))
    assert OpenAIProvider(s.url, "m").complete("p", OPT) == {"id": "x"}
    assert api_would_refuse(s.seen[0]["body"]["response_format"]["json_schema"]["schema"], all_required=True) is None
    # a real value is kept and still checked against the original limits
    s = server(oa('{"id": "x", "note": "hi", "kind": "a", "n": 3}'))
    assert OpenAIProvider(s.url, "m").complete("p", OPT)["note"] == "hi"
    s = server(oa('{"id": "x", "note": "toolong", "kind": null, "n": null}'))
    with pytest.raises(AIError): OpenAIProvider(s.url, "m").complete("p", OPT)

def test_null_for_a_required_field_is_still_rejected(server):
    with pytest.raises(AIError) as e: OpenAIProvider(server(oa('{"id": null}')).url, "m").complete("p", OPT)
    assert e.value.code == "bad_answer"

def test_nested_optional_nulls(server):
    sch = {"type": "object", "required": ["rows"], "properties": {"rows": {"type": "array", "items": OPT}}}
    s = server(oa('{"rows": [{"id": "a", "note": null, "kind": null, "n": null}, {"id": "b", "n": 2, "note": null, "kind": null}]}'))
    assert OpenAIProvider(s.url, "m").complete("p", sch) == {"rows": [{"id": "a"}, {"id": "b", "n": 2}]}

def test_slow_response_headers_cannot_stretch_the_time_limit():
    import socket, time as t
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(5)
    stop = threading.Event()
    def serve():
        while not stop.is_set():
            try: srv.settimeout(0.2); c, _ = srv.accept()
            except OSError: continue
            def drip(c=c):
                try:
                    c.recv(65536); c.sendall(b"HTTP/1.1 200 OK\r\n")
                    for i in range(200):
                        if stop.is_set(): break
                        c.sendall(b"X-A%d: b\r\n" % i); t.sleep(0.1)   # a header line every 0.1 s: never idle for 0.5 s
                except OSError: pass
                finally: c.close()
            threading.Thread(target=drip, daemon=True).start()
    threading.Thread(target=serve, daemon=True).start()
    try:
        start = t.monotonic()
        with pytest.raises(AIError) as e:
            OpenAIProvider(f"http://127.0.0.1:{srv.getsockname()[1]}", "m", timeout=1.0).complete("p", SCHEMA)
        assert e.value.code == "timeout" and t.monotonic() - start < 3
    finally:
        stop.set(); srv.close()
