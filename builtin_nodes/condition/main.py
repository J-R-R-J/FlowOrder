from __future__ import annotations

import re
from typing import Any

from backend.node_base import BaseNode, PortSpec, register


def _pick(value: Any, path: str) -> Any:
    current = value
    for part in [item for item in path.split(".") if item]:
        if isinstance(current, dict):
            if part not in current:
                return None
            current = current[part]
        elif isinstance(current, (list, tuple)) and part.isdigit():
            index = int(part)
            if index >= len(current):
                return None
            current = current[index]
        else:
            return None
    return current


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "no", "null", "none"}
    return bool(value)


@register
class ConditionNode(BaseNode):
    type_name = "condition"
    display_name = "条件判断"
    description = "对上游数据做一次判断，输出布尔结果与原始值。"
    category = "逻辑"
    icon = "◇"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("result", "boolean", "结果"),
        PortSpec("value", "any", "原始值"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "field": {"type": "string", "title": "取值路径", "default": ""},
            "operator": {
                "type": "string",
                "title": "判断方式",
                "enum": ["truthy", "equals", "not_equals", "contains", "regex", "gt", "lt"],
                "default": "truthy",
            },
            "value": {"type": "string", "title": "比较值", "default": ""},
            "case_sensitive": {
                "type": "boolean",
                "title": "区分大小写",
                "default": False,
            },
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        payload = inputs.get("input")
        if payload is None:
            payload = next(iter(inputs.values()), None)
        field = str(self.params.get("field") or "").strip()
        value = _pick(payload, field) if field else payload

        operator = str(self.params.get("operator") or "truthy")
        target = str(self.params.get("value") or "")
        case_sensitive = bool(self.params.get("case_sensitive", False))

        if operator == "truthy":
            result = _truthy(value)
        elif operator in {"equals", "not_equals"}:
            left, right = self._compare_values(value, target, case_sensitive)
            result = left == right
            if operator == "not_equals":
                result = not result
        elif operator == "contains":
            if isinstance(value, (list, tuple)):
                result = any(str(target) in str(item) for item in value)
            else:
                haystack = str(value)
                needle = target
                if not case_sensitive:
                    haystack, needle = haystack.lower(), needle.lower()
                result = needle in haystack
        elif operator == "regex":
            flags = 0 if case_sensitive else re.IGNORECASE
            try:
                result = re.search(target, str(value), flags) is not None
            except re.error as exc:
                raise ValueError(f"正则表达式不合法：{exc}") from exc
        elif operator in {"gt", "lt"}:
            try:
                left_number = float(value)
                right_number = float(target)
            except (TypeError, ValueError) as exc:
                raise ValueError("gt/lt 比较要求两边都是数字") from exc
            result = left_number > right_number if operator == "gt" else left_number < right_number
        else:
            raise ValueError(f"未知判断方式：{operator}")

        context.log("", f"条件判断 {operator} → {result}", "info")
        return {"result": bool(result), "value": value}

    @staticmethod
    def _compare_values(value: Any, target: str, case_sensitive: bool) -> tuple[Any, Any]:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                return float(value), float(target)
            except ValueError:
                return value, target
        if isinstance(value, bool):
            return value, target.strip().lower() in {"1", "true", "yes", "on"}
        left, right = str(value), str(target)
        if not case_sensitive:
            left, right = left.lower(), right.lower()
        return left, right

    def on_close(self) -> None:
        pass
