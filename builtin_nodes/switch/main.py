from __future__ import annotations

import json
import re
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json, pick_path


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "no", "null", "none"}
    return bool(value)


def _compare(value: Any, operator: str, target: Any, case_sensitive: bool) -> bool:
    operator = str(operator or "truthy")
    if operator == "truthy":
        return _truthy(value)
    if operator == "falsy":
        return not _truthy(value)
    if operator == "exists":
        return value is not None
    if operator == "not_exists":
        return value is None
    if operator in {"equals", "not_equals"}:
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
        result = left == right
        return not result if operator == "not_equals" else result
    if operator == "contains":
        if isinstance(value, (list, tuple)):
            return any(str(target) in str(item) for item in value)
        left, right = str(value), str(target)
        if not case_sensitive:
            left, right = left.lower(), right.lower()
        return right in left
    if operator == "not_contains":
        return not _compare(value, "contains", target, case_sensitive)
    if operator == "starts_with":
        return str(value).lower().startswith(str(target).lower()) if not case_sensitive else str(value).startswith(str(target))
    if operator == "ends_with":
        return str(value).lower().endswith(str(target).lower()) if not case_sensitive else str(value).endswith(str(target))
    if operator == "regex":
        try:
            return re.search(str(target), str(value), 0 if case_sensitive else re.IGNORECASE) is not None
        except re.error as exc:
            raise ValueError(f"正则表达式不合法：{exc}") from exc
    if operator in {"gt", "gte", "lt", "lte"}:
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
    raise ValueError(f"未知判断方式：{operator}")


@register
class SwitchNode(BaseNode):
    type_name = "switch"
    display_name = "多级判断"
    description = "按顺序匹配多个条件（if / elif / else），只激活命中的分支。"
    category = "逻辑"
    icon = "⋔"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("case_1", "any", "分支 1"),
        PortSpec("case_2", "any", "分支 2"),
        PortSpec("case_3", "any", "分支 3"),
        PortSpec("case_4", "any", "分支 4"),
        PortSpec("else", "any", "否则"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "field": {"type": "string", "title": "取值路径", "default": ""},
            "cases": {"type": "string", "title": "分支条件", "format": "textarea", "default": "[]"},
            "case_sensitive": {"type": "boolean", "title": "区分大小写", "default": False},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        payload = inputs.get("input")
        field = str(self.params.get("field") or "").strip()
        value = pick_path(payload, field, payload) if field else payload
        cases = parse_json(self.params.get("cases"), [])
        if isinstance(cases, dict):
            cases = cases.get("cases", [])
        if not isinstance(cases, list):
            raise ValueError("cases 必须是 JSON 数组")
        cases = cases[:4]
        case_sensitive = bool(self.params.get("case_sensitive", False))
        matched_index = -1
        matched_label = ""
        for index, case in enumerate(cases):
            if not isinstance(case, dict):
                continue
            operator = str(case.get("operator") or "truthy")
            target = case.get("value", "")
            if _compare(value, operator, target, case_sensitive):
                matched_index = index
                matched_label = str(case.get("label") or f"分支 {index + 1}")
                break
        port = f"case_{matched_index + 1}" if matched_index >= 0 else "else"
        branch = matched_label or str(self.params.get("else_label") or "否则")
        context.log("", f"多级判断命中：{branch}（路径 {field or '整个输入'}）", "info")
        return {
            "branch": branch,
            "branch_index": matched_index + 1,
            "port": port,
            "value": value,
            "matched": matched_index >= 0,
            "_active_ports": [port],
        }
