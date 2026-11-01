from __future__ import annotations

from typing import Any

from backend.conditions import compare as _compare
from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json, pick_path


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
