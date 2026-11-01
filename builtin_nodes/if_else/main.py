from __future__ import annotations

from typing import Any

from backend.conditions import evaluate_conditions
from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json


@register
class IfElseNode(BaseNode):
    type_name = "if_else"
    display_name = "条件分支（True / False）"
    description = "按条件组判断，只激活 true 或 false 分支。"
    category = "逻辑"
    icon = "⑂"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("true", "any", "True"),
        PortSpec("false", "any", "False"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "field": {"type": "string", "title": "取值路径", "default": ""},
            "conditions": {"type": "string", "title": "条件组", "format": "textarea", "default": "[]"},
            "logic": {"type": "string", "title": "组合方式", "enum": ["all", "any"], "default": "all"},
            "operator": {"type": "string", "title": "单条件判断方式", "default": "truthy"},
            "value": {"type": "string", "title": "单条件比较值", "default": ""},
            "case_sensitive": {"type": "boolean", "title": "区分大小写", "default": False},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        payload = inputs.get("input", inputs)
        raw_conditions = parse_json(self.params.get("conditions"), [])
        if isinstance(raw_conditions, dict):
            raw_conditions = (
                raw_conditions.get("conditions", [])
                if "conditions" in raw_conditions
                else [raw_conditions]
            )
        if not isinstance(raw_conditions, list):
            raise ValueError("conditions 必须是 JSON 数组")
        conditions = [item for item in raw_conditions if isinstance(item, dict)]
        if not conditions:
            conditions = [
                {
                    "field": str(self.params.get("field") or ""),
                    "operator": str(self.params.get("operator") or "truthy"),
                    "value": self.params.get("value", ""),
                }
            ]
        matched, results = evaluate_conditions(
            payload,
            conditions,
            logic=str(self.params.get("logic") or "all"),
            case_sensitive=bool(self.params.get("case_sensitive", False)),
        )
        port = "true" if matched else "false"
        value = results[0]["value"] if len(results) == 1 else payload
        context.log(
            "",
            f"条件分支 → {port.upper()}（{len(results)} 个条件，{self.params.get('logic') or 'all'}）",
            "info",
        )
        return {
            "result": matched,
            "value": value,
            "branch": port,
            "port": port,
            "conditions": results,
            "_active_ports": [port],
        }
