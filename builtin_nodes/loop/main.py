from __future__ import annotations

import json
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json, parse_list, pick_path, render_template


@register
class LoopNode(BaseNode):
    type_name = "loop"
    display_name = "循环 / 遍历"
    description = "把数组逐项提取、模板化或分块，输出可批处理的 items。"
    category = "逻辑"
    icon = "↻"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("items", "array", "结果数组"),
        PortSpec("text", "string", "拼接文本"),
        PortSpec("count", "integer", "数量"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "source": {"type": "string", "title": "数组来源", "enum": ["input", "json", "field"], "default": "input"},
            "items": {"type": "string", "title": "JSON 数组", "format": "textarea", "default": "[]"},
            "field": {"type": "string", "title": "数组路径 / 每项字段", "default": ""},
            "mode": {"type": "string", "title": "处理方式", "enum": ["collect", "template", "chunk"], "default": "collect"},
            "template": {"type": "string", "title": "逐项模板", "format": "textarea", "default": "{{item}}"},
            "chunk_size": {"type": "integer", "title": "分块大小", "default": 5},
            "max_items": {"type": "integer", "title": "最大项数", "default": 100},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        source = str(self.params.get("source") or "input")
        if source == "json":
            raw = parse_json(self.params.get("items"), [])
        elif source == "field":
            field = str(self.params.get("field") or "").strip()
            if field.startswith("input."):
                raw = pick_path(inputs, field, None)
            elif field.startswith("inputs."):
                raw = pick_path(inputs, field[7:], None)
            else:
                raw = pick_path(inputs.get("input"), field, None)
                if raw is None:
                    raw = pick_path(inputs, field, [])
            if raw is None:
                raw = []
        else:
            raw = inputs.get("input")
            field = str(self.params.get("field") or "").strip()
            if field and not field.startswith(("input.", "inputs.")):
                raw = pick_path(raw, field, raw)
            elif field.startswith("input."):
                raw = pick_path(inputs, field, raw)
        items = parse_list(raw)
        max_items = int(self.params.get("max_items") or 100)
        truncated = len(items) > max_items
        items = items[:max_items]
        mode = str(self.params.get("mode") or "collect")
        if mode == "template":
            template = str(self.params.get("template") or "{{item}}")
            results: list[Any] = [render_template(template, inputs, item) for item in items]
        elif mode == "chunk":
            size = max(1, int(self.params.get("chunk_size") or 5))
            results = [items[index : index + size] for index in range(0, len(items), size)]
        else:
            results = items
        text = "\n".join(
            json.dumps(item, ensure_ascii=False) if isinstance(item, (dict, list)) else str(item)
            for item in results
        )
        context.log(
            "",
            f"循环 {len(results)} 项" + ("（已截断）" if truncated else ""),
            "info",
        )
        return {
            "items": results,
            "text": text,
            "count": len(results),
            "truncated": truncated,
        }
