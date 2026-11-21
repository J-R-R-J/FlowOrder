"""精简 JSON Schema 校验（供 output_parser / structured_generator 共用）。"""

from __future__ import annotations

from typing import Any

_TYPE_CHECKS = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "integer": int,
    "number": (int, float),
}


def _check_type(value: Any, expected: str, path: str, errors: list[str]) -> None:
    check = _TYPE_CHECKS.get(expected)
    if check is None:
        return
    if expected in {"integer", "number"} and isinstance(value, bool):
        errors.append(f"{path} 应为 {expected}")
        return
    if not isinstance(value, check):
        errors.append(f"{path} 应为 {expected}")


def _validate_object(
    value: dict, schema: dict, path: str, errors: list[str], depth: int
) -> None:
    for key in schema.get("required") or []:
        if isinstance(key, str) and key not in value:
            errors.append(f"{path}.{key} 缺失")
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return
    for key, child in properties.items():
        if key in value:
            _validate(value[key], child, f"{path}.{key}", errors, depth + 1)


def _validate_array(
    value: list, schema: dict, path: str, errors: list[str], depth: int
) -> None:
    items = schema.get("items")
    if not isinstance(items, dict):
        return
    for index, item in enumerate(value):
        _validate(item, items, f"{path}[{index}]", errors, depth + 1)


def _validate(value: Any, schema: Any, path: str, errors: list[str], depth: int = 0) -> None:
    if depth > 32 or not isinstance(schema, dict):
        return
    expected = schema.get("type")
    if isinstance(expected, str):
        _check_type(value, expected, path, errors)
    if expected == "object" and isinstance(value, dict):
        _validate_object(value, schema, path, errors, depth)
    if expected == "array" and isinstance(value, list):
        _validate_array(value, schema, path, errors, depth)


def validate(value: Any, schema: dict) -> list[str]:
    errors: list[str] = []
    _validate(value, schema, "$", errors)
    return errors
