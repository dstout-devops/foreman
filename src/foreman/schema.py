"""A small JSON Schema validator: the subset foreman's own schemas use, with no dependencies.

Supported: type, required, properties, additionalProperties (bool or schema), enum, items, pattern, minLength,
minimum, removed ({key: what to do instead}: names a key foreman used to accept), and $ref to "#/$defs/x" (same file) or "<schema-id>#/$defs/x" (another file in schemas/).
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from importlib.resources import files

_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
}


@lru_cache(maxsize=None)
def load(schema_id: str) -> dict:
    return json.loads(files("foreman").joinpath("schemas", f"{schema_id}.json").read_text(encoding="utf-8"))


def _resolve(ref: str, current: str) -> tuple[dict, str]:
    doc_id, _, pointer = ref.partition("#")
    doc_id = doc_id or current
    node = load(doc_id)
    for part in [p for p in pointer.split("/") if p]:
        node = node[part]
    return node, doc_id


def _type_ok(value, expected: str) -> bool:
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    py = _TYPES[expected]
    if expected != "boolean" and isinstance(value, bool):
        return False
    return isinstance(value, py)


def _check(value, schema: dict, doc_id: str, path: str, errors: list[str]) -> None:
    if "$ref" in schema:
        target, target_doc = _resolve(schema["$ref"], doc_id)
        _check(value, target, target_doc, path, errors)
        return
    where = path or "(top)"
    expected = schema.get("type")
    if expected and not _type_ok(value, expected):
        errors.append(f"{where}: expected {expected}, got {type(value).__name__}")
        return
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{where}: {value!r} is not one of {schema['enum']}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{where}: must not be empty")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{where}: {value!r} does not match {schema['pattern']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and "minimum" in schema:
        if value < schema["minimum"]:
            errors.append(f"{where}: {value} is below {schema['minimum']}")
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            _check(item, schema["items"], doc_id, f"{path}[{i}]", errors)
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{where}: missing required key {key!r}")
        props = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            sub = f"{path}.{key}" if path else key
            if key in props:
                _check(item, props[key], doc_id, sub, errors)
            elif key in schema.get("removed", {}):
                errors.append(f"{where}: {key!r} was removed: {schema['removed'][key]}")
            elif extra is False:
                errors.append(f"{where}: unknown key {key!r}")
            elif isinstance(extra, dict):
                _check(item, extra, doc_id, sub, errors)


def validate(value, schema_id: str) -> list[str]:
    """Return a list of errors (empty when valid)."""
    errors: list[str] = []
    _check(value, load(schema_id), schema_id, "", errors)
    return errors
