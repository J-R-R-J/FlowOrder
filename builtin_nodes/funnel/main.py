from __future__ import annotations

from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return [value]


def _entry_fields(entry: Any) -> dict[str, Any]:
    if not isinstance(entry, dict):
        return {}
    nested = entry.get("fields")
    if isinstance(nested, dict):
        return {str(key): value for key, value in nested.items()}
    field_name = entry.get("field") or entry.get("name") or entry.get("key")
    if field_name:
        return {str(field_name): entry.get("value")}
    reserved = {"label", "data", "id"}
    return {str(key): value for key, value in entry.items() if key not in reserved}


@register
class FunnelNode(BaseNode):
    type_name = "funnel"
    display_name = "漏斗"
    description = "按条目汇总上游数据与字段；用户配置覆盖上游字段，空值不输出，数据与字段分端口输出。"
    category = "数据"
    icon = "▽"
    input_ports = [
        PortSpec("trigger", "any", "触发"),
        PortSpec("data", "any", "上游数据"),
        PortSpec("fields", "dict", "上游字段"),
    ]
    output_ports = [
        PortSpec("data", "array", "数据"),
        PortSpec("fields", "array", "字段"),
        PortSpec("count", "integer", "数量"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "title": "漏斗模式",
                "enum": ["concurrent", "sequential"],
                "default": "concurrent",
            },
            "entries": {
                "type": "string",
                "title": "漏斗条目（JSON 数组）",
                "description": "每个条目可写 {\"field\":\"temperature\",\"value\":0.7} 或 {\"fields\":{...}}；用户配置覆盖上游字段，空值不输出。",
                "format": "textarea",
                "default": "[]",
            },
            "inherit_fields": {
                "type": "boolean",
                "title": "继承上游字段",
                "description": "关闭后只使用漏斗条目里配置的字段。",
                "default": True,
            },
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        payload = inputs.get("data")
        if payload is None:
            payload = inputs.get("input")
        fields_raw = inputs.get("fields")
        if isinstance(payload, dict) and "data" in payload:
            if fields_raw is None and "fields" in payload:
                fields_raw = payload.get("fields")
            payload = payload.get("data")

        data_items = _as_list(payload)
        field_items = _as_list(fields_raw)
        entries = parse_json(self.params.get("entries"), [])
        if isinstance(entries, dict):
            entries = [entries]
        if not isinstance(entries, list):
            raise ValueError("漏斗条目必须是 JSON 数组")
        entries = [entry for entry in entries if isinstance(entry, dict)]

        count = max(len(data_items), len(entries), 1) if (data_items or entries) else 0
        if not data_items and not entries:
            return {"data": [], "fields": [], "count": 0}

        inherit = bool(self.params.get("inherit_fields", True))
        output_data: list[Any] = []
        output_fields: list[dict[str, Any]] = []
        for index in range(count):
            data = data_items[index] if index < len(data_items) else (data_items[-1] if data_items else None)
            base: dict[str, Any] = {}
            if inherit:
                if index < len(field_items) and isinstance(field_items[index], dict):
                    base = dict(field_items[index])
                elif len(field_items) == 1 and isinstance(field_items[0], dict):
                    base = dict(field_items[0])
            if index < len(entries):
                entry = entries[index]
            elif len(entries) == 1:
                entry = entries[0]
            else:
                entry = {}
            if "data" in entry and entry.get("data") is not None:
                data = entry.get("data")
            base.update(_entry_fields(entry))
            cleaned = {
                str(key): value
                for key, value in base.items()
                if value is not None and not (isinstance(value, str) and value == "")
            }
            output_data.append(data)
            output_fields.append(cleaned)

        context.log(
            "",
            f"漏斗（{self.params.get('mode') or 'concurrent'}）汇总 {len(output_data)} 条，字段分端口输出",
            "info",
        )
        return {"data": output_data, "fields": output_fields, "count": len(output_data)}
