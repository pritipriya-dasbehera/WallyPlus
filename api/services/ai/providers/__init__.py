"""Providers share one interface: `complete(prompt, schema) -> dict`, raising AIError."""
import json
import re

from ..errors import AIError
from ..schema import check, drop_nulls

def _no_constant(name):
    raise ValueError("NaN and infinity are not allowed")

class Provider:
    name = ""
    def complete(self, prompt: str, schema: dict, check_schema: dict | None = None) -> dict:
        """`schema` is what the model is asked for; the answer is checked against `check_schema` when given (a looser one,
        so one bad value does not lose the whole answer: Wally checks each value itself)."""
        raise NotImplementedError
    def ping(self) -> None:
        """Test connection: a fixed tiny request that holds no household data."""
        self.complete("Reply with the JSON object {\"ok\": true}.",
                      {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]})

_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.S | re.I)

def parse_json(text) -> dict:
    """Read a JSON object from model text. Local models often add prose or code fences."""
    if not isinstance(text, str) or not text.strip():
        raise AIError("bad_answer", "empty answer")
    s = text.strip()
    m = _FENCE.match(s)
    if m: s = m.group(1)
    try:
        value = json.loads(s, parse_constant=_no_constant)
    except RecursionError:
        raise AIError("bad_answer", "the answer is nested too deeply")
    except ValueError:
        # Take the outermost {...} if the model wrapped the JSON in words.
        a, b = s.find("{"), s.rfind("}")
        if a < 0 or b <= a:
            raise AIError("bad_answer", "the answer was not JSON")
        try:
            value = json.loads(s[a:b + 1], parse_constant=_no_constant)
        except (ValueError, RecursionError):
            raise AIError("bad_answer", "the answer was not JSON")
    if not isinstance(value, dict):
        raise AIError("bad_answer", "the answer was not a JSON object")
    return value

def finish(text, schema: dict, nullable_optionals: bool = False) -> dict:
    value = parse_json(text)
    if nullable_optionals: value = drop_nulls(value, schema)
    return check(value, schema)
