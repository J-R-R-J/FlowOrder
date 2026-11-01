from __future__ import annotations

import json
from typing import Any

from backend.node_base import BaseNode, PortSpec, register


@register
class LogNode(BaseNode):
    type_name = "log"
    display_name = "日志"
    description = "向运行日志写入一条消息，并原样透传输入。"
    category = "工具"
    icon = "≡"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [PortSpec("value", "any", "输出")]
    params_schema = {
        "type": "object",
        "properties": {
            "message": {
                "type": "string",
                "title": "日志内容",
                "default": "",
                "format": "textarea",
            },
            "level": {
                "type": "string",
                "title": "级别",
                "enum": ["debug", "info", "warning", "error"],
                "default": "info",
            },
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        value = inputs.get("input", inputs)
        message = str(self.params.get("message") or "").strip()
        if not message:
            try:
                message = json.dumps(value, ensure_ascii=False)[:2000]
            except (TypeError, ValueError):
                message = str(value)[:2000]
        level = str(self.params.get("level") or "info")
        context.log("", message, level)
        return {"value": value}

    def on_close(self) -> None:
        pass
