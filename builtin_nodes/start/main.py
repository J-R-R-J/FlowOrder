from __future__ import annotations

import json
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json


@register
class StartNode(BaseNode):
    type_name = "start"
    display_name = "开始"
    description = "流程入口。可以携带一份启动数据。"
    category = "基础"
    icon = "▶"
    input_ports = []
    output_ports = [PortSpec("trigger", "any", "触发")]
    params_schema = {
        "type": "object",
        "properties": {
            "payload": {
                "type": "string",
                "title": "启动数据",
                "description": "可留空；若填写 JSON 会自动解析。",
                "default": "",
                "format": "textarea",
            }
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        raw = str(self.params.get("payload") or "").strip()
        payload: Any = raw
        if raw:
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = raw
        declared = parse_json(self.params.get("variables"), {})
        if isinstance(declared, dict):
            context.variables.update(declared)
        context.log("", "流程开始", "info")
        return {"trigger": payload, "payload": payload, "variables": dict(context.variables)}

    def on_close(self) -> None:
        pass
