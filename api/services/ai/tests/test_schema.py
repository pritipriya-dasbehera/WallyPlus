import pytest
from api.services.ai.errors import AIError
from api.services.ai.schema import check, problems

S = {"type": "object", "required": ["rows"], "additionalProperties": False, "properties": {"rows": {
    "type": "array", "maxItems": 2, "items": {"type": "object", "required": ["id"], "properties": {
        "id": {"type": "string"}, "n": {"type": "integer", "minimum": 0, "maximum": 9},
        "c": {"type": "string", "enum": ["a", "b"]}, "t": {"type": "string", "maxLength": 3}}}}}}

def test_valid():
    assert check({"rows": [{"id": "1", "n": 3, "c": "a", "t": "abc"}]}, S)

@pytest.mark.parametrize("v", [
    [], {}, {"rows": {}}, {"rows": [{}]}, {"rows": [{"id": 1}]}, {"rows": [{"id": "1", "n": True}]},
    {"rows": [{"id": "1", "n": 1.5}]}, {"rows": [{"id": "1", "n": -1}]}, {"rows": [{"id": "1", "n": 10}]},
    {"rows": [{"id": "1", "c": "z"}]}, {"rows": [{"id": "1", "t": "abcd"}]},
    {"rows": [{"id": "1"}] * 3}, {"rows": [], "extra": 1},
])
def test_invalid(v):
    with pytest.raises(AIError) as e: check(v, S)
    assert e.value.code == "bad_answer"

def test_messages_name_paths_not_values():
    msg = problems({"rows": [{"id": "1", "c": "SECRET"}]}, S)
    assert msg and "SECRET" not in " ".join(msg)

def test_non_finite_numbers_fail_limits():
    S2 = {"type": "number", "minimum": 0, "maximum": 10}
    for v in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(AIError): check(v, S2)
    assert check(5.5, S2) == 5.5

def test_unknown_keywords_raise_instead_of_being_ignored():
    for bad in ({"type": "string", "pattern": "x"}, {"oneOf": []}, {"type": "object", "properties": {"a": {"format": "date"}}}):
        with pytest.raises(ValueError): check("x", bad)
