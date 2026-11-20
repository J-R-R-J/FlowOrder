from __future__ import annotations

from typing import Any

from backend.conditions import compare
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


@register
class ConditionNode(BaseNode):
    type_name = "condition"
    cacheable = True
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
        result = compare(value, operator, target, case_sensitive)
        context.log("", f"条件判断 {operator} → {result}", "info")
        return {"result": bool(result), "value": value}

    def on_close(self) -> None:
        pass
