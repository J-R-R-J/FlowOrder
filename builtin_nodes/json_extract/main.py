from __future__ import annotations

import json
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json, pick_path


def _payload(inputs: dict[str, Any], params: dict[str, Any]) -> Any:
    payload = inputs.get("input")
    raw_extra = str(params.get("json_text") or "").strip()
    if raw_extra:
        return parse_json(raw_extra, payload)
    if isinstance(payload, str) and payload.strip()[:1] in "[{":
        return parse_json(payload, payload)
    return payload


def _render_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)


@register
class JsonExtractNode(BaseNode):
    type_name = "json_extract"
    cacheable = True
    display_name = "字段提取"
    description = "从 JSON / 上游对象中按点路径取值。"
    category = "数据"
    icon = "｛｝"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("value", "any", "值"),
        PortSpec("text", "string", "文本"),
        PortSpec("found", "boolean", "是否存在"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "title": "点路径", "default": ""},
            "default": {"type": "string", "title": "默认值", "default": ""},
            "json_text": {"type": "string", "title": "额外 JSON", "format": "textarea", "default": ""},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        payload = _payload(inputs, self.params)
        path = str(self.params.get("path") or "").strip()
        value = pick_path(payload, path, None) if path else payload
        found = value is not None
        if not found:
            value = self.params.get("default", "")
        text = _render_text(value)
        context.log("", f"提取 {path or '输入'} → {'命中' if found else '使用默认值'}", "info")
        return {"value": value, "text": text, "found": found}
