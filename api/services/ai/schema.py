"""A small JSON Schema checker, enough for the schemas Wally sends (no outside package)."""
import copy
import math

from .errors import AIError

# Everything the checker understands. Any other keyword raises, so a limit can never be silently ignored.
KEYWORDS = {"type", "enum", "properties", "required", "additionalProperties", "items", "minItems", "maxItems",
            "minLength", "maxLength", "minimum", "maximum", "description", "title", "default"}
# Limits the Claude API (and OpenAI strict mode) refuse. They stay in our own check, not in the request.
UNSUPPORTED_BY_API = {"minimum", "maximum", "minLength", "maxLength", "maxItems"}

def validate_schema(schema, path="$"):
    """Raise ValueError (a bug in Wally's own schema, not in an answer) for keywords we would ignore."""
    if not isinstance(schema, dict): raise ValueError(f"{path}: a schema must be an object")
    for k in schema:
        if k not in KEYWORDS: raise ValueError(f"{path}: unsupported schema keyword {k!r}")
    for k, sub in schema.get("properties", {}).items(): validate_schema(sub, f"{path}.{k}")
    if "items" in schema: validate_schema(schema["items"], f"{path}[]")

def _nullable(sub: dict) -> dict:
    sub = dict(sub)
    t = sub.get("type")
    if t is not None:
        types = list(t) if isinstance(t, list) else [t]
        if "null" not in types: sub["type"] = types + ["null"]
    if "enum" in sub and None not in sub["enum"]: sub["enum"] = list(sub["enum"]) + [None]
    return sub

def drop_nulls(value, schema: dict):
    """Remove null values the model gave for optional fields (see for_api). A null for a required field,
    or where the schema itself allows null, is kept so the check can judge it."""
    if isinstance(value, dict) and isinstance(schema.get("properties"), dict):
        required, out = set(schema.get("required", [])), {}
        for k, v in value.items():
            sub = schema["properties"].get(k)
            if v is None and k not in required and sub is not None and "null" not in _types(sub): continue
            out[k] = drop_nulls(v, sub) if isinstance(sub, dict) else v
        return out
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        return [drop_nulls(v, schema["items"]) for v in value]
    return value

def _types(sub: dict) -> list:
    t = sub.get("type")
    return list(t) if isinstance(t, list) else ([t] if t else [])

def for_api(schema: dict, all_required: bool = False) -> dict:
    """A copy the providers' structured-output modes accept: limits they refuse are removed (minItems
    only when above 1), every object gets additionalProperties:false. `all_required` is for OpenAI strict
    mode, which wants every property listed. The answer is still checked against the ORIGINAL schema."""
    validate_schema(schema)
    def walk(node):
        node = {k: v for k, v in node.items() if k not in UNSUPPORTED_BY_API}
        if node.get("minItems", 0) > 1: del node["minItems"]
        if "properties" in node:
            node["properties"] = {k: walk(v) for k, v in node["properties"].items()}
            node["additionalProperties"] = False
            if all_required:
                # OpenAI strict mode wants every property listed. Optional ones may be null, so the model
                # is not forced to invent a value; drop_nulls removes those nulls before the real check.
                optional = set(node["properties"]) - set(node.get("required", []))
                for k in optional: node["properties"][k] = _nullable(node["properties"][k])
                node["required"] = list(node["properties"])
        elif node.get("type") == "object":
            node["additionalProperties"] = False
        if "items" in node: node["items"] = walk(node["items"])
        return node
    return walk(copy.deepcopy(schema))

def _type_ok(value, t) -> bool:
    if t == "object": return isinstance(value, dict)
    if t == "array": return isinstance(value, list)
    if t == "string": return isinstance(value, str)
    if t == "boolean": return isinstance(value, bool)
    if t == "integer": return isinstance(value, int) and not isinstance(value, bool)
    if t == "number": return isinstance(value, (int, float)) and not isinstance(value, bool)
    if t == "null": return value is None
    return True

def problems(value, schema: dict, path: str = "$") -> list[str]:
    """Every way `value` breaks `schema`. Supports type, enum, properties, required,
    additionalProperties (false), items, minItems/maxItems, minLength/maxLength, minimum/maximum."""
    out: list[str] = []
    t = schema.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        if not any(_type_ok(value, x) for x in types):
            return [f"{path}: wrong type"]
    if "enum" in schema and value not in schema["enum"]:
        out.append(f"{path}: not an allowed value")
    if isinstance(value, float) and not math.isfinite(value):
        return [f"{path}: not a finite number"]
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value: out.append(f"{path}.{key}: missing")
        for key, sub in value.items():
            if key in props: out += problems(sub, props[key], f"{path}.{key}")
            elif schema.get("additionalProperties") is False: out.append(f"{path}: unexpected key")  # never echo the model's key names
    elif isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]: out.append(f"{path}: too few items")
        if "maxItems" in schema and len(value) > schema["maxItems"]: out.append(f"{path}: too many items")
        if "items" in schema:
            for i, sub in enumerate(value): out += problems(sub, schema["items"], f"{path}[{i}]")
    elif isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]: out.append(f"{path}: too short")
        if "maxLength" in schema and len(value) > schema["maxLength"]: out.append(f"{path}: too long")
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]: out.append(f"{path}: too small")
        if "maximum" in schema and value > schema["maximum"]: out.append(f"{path}: too large")
    return out

def check(value, schema: dict):
    """Return `value` if it fits, else raise AIError('bad_answer') naming the paths (never the values)."""
    validate_schema(schema)
    try:
        found = problems(value, schema)
    except RecursionError:
        raise AIError("bad_answer", "the answer is nested too deeply")
    if found:
        raise AIError("bad_answer", "; ".join(found[:5]))
    return value
