from __future__ import annotations

import json
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json, render_template
from backend.util import now_iso


def _input_value(inputs: dict[str, Any]) -> Any:
    value = inputs.get("input")
    if isinstance(value, dict):
        for key in ("text", "content", "message", "result"):
            if key in value:
                return value[key]
    return value


@register
class ReplyNode(BaseNode):
    type_name = "reply"
    display_name = "直接回复"
    description = "把文本直接推送到运行界面。"
    category = "基础"
    icon = "➤"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("message", "any", "回复内容"),
        PortSpec("format", "string", "格式"),
        PortSpec("delivered", "boolean", "已推送"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "message": {"type": "string", "title": "回复内容", "format": "textarea", "default": "{{input}}"},
            "format": {"type": "string", "title": "格式", "enum": ["text", "json"], "default": "text"},
            "level": {"type": "string", "title": "级别", "enum": ["info", "success", "warning"], "default": "info"},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        fmt = str(self.params.get("format") or "text")
        template = str(self.params.get("message") or "")
        raw = render_template(template, inputs).strip() if template.strip() else ""
        if not raw or ("{{" in template and raw == template.strip()):
            value = _input_value(inputs)
            raw = (
                json.dumps(value, ensure_ascii=False)
                if isinstance(value, (dict, list))
                else str(value or "")
            )
        if fmt == "json":
            payload = parse_json(raw, None)
            if payload is None:
                raise ValueError("回复内容不是合法 JSON")
            message: Any = payload
            text = json.dumps(payload, ensure_ascii=False)
        else:
            message = raw
            text = raw
        level = str(self.params.get("level") or "info")
        delivered = False
        broadcaster = getattr(context, "broadcaster", None)
        if broadcaster is not None and hasattr(broadcaster, "broadcast_threadsafe"):
            broadcaster.broadcast_threadsafe(
                {
                    "type": "direct_reply",
                    "run_id": getattr(context, "run_id", ""),
                    "node_id": "",
                    "message": text[:2000],
                    "format": fmt,
                    "level": level,
                    "ts": now_iso(),
                }
            )
            delivered = True
        context.log("", f"直接回复：{text[:500]}", level if level != "success" else "info")
        return {"message": message, "format": fmt, "delivered": delivered}
