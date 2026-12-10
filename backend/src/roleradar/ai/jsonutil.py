import json
import re
from typing import Any

_FENCE = re.compile(r"```(?:json|JSON)?\s*\n?(.*?)```", re.S)
_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "boolean": (bool,),
    "integer": (int,),
    "number": (int, float),
    "null": (type(None),),
}


def extract_json(text: str) -> dict[str, Any]:
    """Parse the first JSON object in model output, tolerating code fences and surrounding prose."""
    candidates = [m.group(1) for m in _FENCE.finditer(text)] + [text]
    for candidate in candidates:
        candidate = candidate.strip()
        try:
            value = json.loads(candidate)
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            pass
        for obj in _balanced_objects(candidate):
            try:
                value = json.loads(obj)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                return value
    raise ValueError("no JSON object found in model output")


def _balanced_objects(text: str):
    """Yield every balanced {...} slice in one pass, outermost (earliest start) first."""
    starts: list[int] = []
    spans: list[tuple[int, int]] = []
    in_string = escaped = False
    for i, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = bool(starts)
        elif ch == "{":
            starts.append(i)
        elif ch == "}" and starts:
            spans.append((starts.pop(), i + 1))
    for start, end in sorted(spans):
        yield text[start:end]


def schema_errors(value: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Minimal JSON-schema check (type, required, properties, items, enum) for repair prompts."""
    errors: list[str] = []
    types = schema.get("type")
    if types:
        allowed = [types] if isinstance(types, str) else types
        ok = any(
            isinstance(value, _JSON_TYPES[t]) and not (t in ("integer", "number") and isinstance(value, bool))
            for t in allowed
            if t in _JSON_TYPES
        )
        if not ok:
            return [f"{path}: expected {'/'.join(allowed)}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: must be one of {schema['enum']}")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing required key '{key}'")
        for key, sub in schema.get("properties", {}).items():
            if key in value:
                errors.extend(schema_errors(value[key], sub, f"{path}.{key}"))
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for idx, item in enumerate(value):
            errors.extend(schema_errors(item, schema["items"], f"{path}[{idx}]"))
    return errors
