"""条件判断共享逻辑：供 condition / switch / if_else 等节点复用。"""

from __future__ import annotations

import re
from typing import Any

from .node_utils import pick_path

OPERATORS = [
    "truthy",
    "falsy",
    "equals",
    "not_equals",
    "contains",
    "not_contains",
    "starts_with",
    "ends_with",
    "regex",
    "in",
    "not_in",
    "exists",
    "not_exists",
    "gt",
    "gte",
    "lt",
    "lte",
]


def truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "no", "null", "none"}
    return bool(value)


def _equals(value: Any, target: Any, case_sensitive: bool) -> bool:
    left, right = value, target
    if isinstance(left, (int, float)) and not isinstance(left, bool):
        try:
            left, right = float(left), float(target)
        except (TypeError, ValueError):
            pass
    elif isinstance(left, bool):
        right = str(target).strip().lower() in {"1", "true", "yes", "on"}
    elif isinstance(left, str):
        left, right = str(left), str(target)
        if not case_sensitive:
            left, right = left.lower(), right.lower()
    return left == right


def _contains(value: Any, target: Any, case_sensitive: bool) -> bool:
    if isinstance(value, (list, tuple)):
        return any(str(target) in str(item) for item in value)
    left, right = str(value), str(target)
    if not case_sensitive:
        left, right = left.lower(), right.lower()
    return right in left


def _starts_ends(value: Any, target: Any, operator: str, case_sensitive: bool) -> bool:
    left, right = str(value), str(target)
    if not case_sensitive:
        left, right = left.lower(), right.lower()
    return left.startswith(right) if operator == "starts_with" else left.endswith(right)


def _membership(value: Any, target: Any, case_sensitive: bool) -> bool:
    if isinstance(target, (list, tuple, set)):
        return any(_equals(value, item, case_sensitive) for item in target)
    return _contains(target, value, case_sensitive)


def _numeric_compare(value: Any, target: Any, operator: str) -> bool:
    try:
        left, right = float(value), float(target)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{operator} 比较要求两边都是数字") from exc
    return {
        "gt": left > right,
        "gte": left >= right,
        "lt": left < right,
        "lte": left <= right,
    }[operator]


def compare(value: Any, operator: str, target: Any, case_sensitive: bool = False) -> bool:
    """比较一个值；行为与旧版 switch 节点保持一致，并补充 in / empty 语义。"""
    operator = str(operator or "truthy")
    if operator == "truthy":
        return truthy(value)
    if operator == "falsy":
        return not truthy(value)
    if operator == "exists":
        return value is not None
    if operator == "not_exists":
        return value is None
    if operator in {"equals", "not_equals"}:
        matched = _equals(value, target, case_sensitive)
        return not matched if operator == "not_equals" else matched
    if operator == "contains":
        return _contains(value, target, case_sensitive)
    if operator == "not_contains":
        return not _contains(value, target, case_sensitive)
    if operator in {"starts_with", "ends_with"}:
        return _starts_ends(value, target, operator, case_sensitive)
    if operator == "regex":
        try:
            return re.search(str(target), str(value), 0 if case_sensitive else re.IGNORECASE) is not None
        except re.error as exc:
            raise ValueError(f"正则表达式不合法：{exc}") from exc
    if operator in {"in", "not_in"}:
        found = _membership(value, target, case_sensitive)
        return found if operator == "in" else not found
    if operator in {"gt", "gte", "lt", "lte"}:
        return _numeric_compare(value, target, operator)
    raise ValueError(f"未知判断方式：{operator}")


def resolve_value(payload: Any, field: str) -> Any:
    text = str(field or "").strip()
    return pick_path(payload, text, payload) if text else payload


def evaluate_conditions(
    payload: Any,
    conditions: Any,
    *,
    logic: str = "all",
    case_sensitive: bool = False,
) -> tuple[bool, list[dict[str, Any]]]:
    """计算条件组；空条件组视为使用整个输入的真值。"""
    if not isinstance(conditions, list) or not conditions:
        return truthy(payload), []
    results: list[dict[str, Any]] = []
    for item in conditions:
        if not isinstance(item, dict):
            continue
        field = str(item.get("field") or "")
        value = resolve_value(payload, field)
        operator = str(item.get("operator") or "truthy")
        target = item.get("value", "")
        matched = compare(value, operator, target, case_sensitive)
        results.append(
            {
                "field": field,
                "operator": operator,
                "value": value,
                "target": target,
                "matched": matched,
            }
        )
    if not results:
        return truthy(payload), []
    if str(logic or "all").lower() == "any":
        return any(item["matched"] for item in results), results
    return all(item["matched"] for item in results), results
