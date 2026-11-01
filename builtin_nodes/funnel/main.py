from __future__ import annotations

import re
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json

_MISSING = object()
_ENTRY_PORT = re.compile(r"^entry(\d+)_(data|fields)$")
_MAX_ENTRIES = 8


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return [value]


def _entry_fields(entry: Any) -> dict[str, Any]:
    """兼容旧版 {field, value}、直接键值和 {fields:{...}} 三种条目写法。"""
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


def _normalize_entries(raw: Any) -> list[dict[str, Any]]:
    entries = parse_json(raw, [])
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        raise ValueError("漏斗条目必须是 JSON 数组")
    output: list[dict[str, Any]] = []
    for entry in entries[:_MAX_ENTRIES]:
        if not isinstance(entry, dict):
            continue
        fields = entry.get("fields")
        if not isinstance(fields, dict):
            fields = _entry_fields(entry)
        output.append({str(key): value for key, value in fields.items()})
    return output


def _clean_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """空值不输出；False / 0 / 空对象等“有值”的内容保留。"""
    cleaned: dict[str, Any] = {}
    for key, value in (fields or {}).items():
        if value is None:
            continue
        if isinstance(value, str) and value == "":
            continue
        cleaned[str(key)] = value
    return cleaned


def _split_wrapper(value: Any) -> tuple[Any, dict[str, Any] | None]:
    """把 {data, fields} 形式的启动数据拆成数据与字段。"""
    if isinstance(value, dict) and "data" in value:
        return value.get("data"), (
            value.get("fields") if isinstance(value.get("fields"), dict) else None
        )
    return value, None


def _field_dict(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        nested = value.get("fields")
        if isinstance(nested, dict):
            return {str(key): item for key, item in nested.items()}
        return {str(key): item for key, item in value.items()}
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                return _field_dict(item)
    return None


@register
class FunnelNode(BaseNode):
    type_name = "funnel"
    display_name = "漏斗"
    description = "每个漏斗条目独立接收上游数据与字段；字段配置覆盖上游，空值不输出，数据与字段分端口输出。"
    category = "数据"
    icon = "▽"
    input_ports = [PortSpec("trigger", "any", "触发", multiple=False)]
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
                "description": "每个条目写作 {\"fields\":{...}}；条目在界面上用 + 增加，配置字段会覆盖上游同名字段，空值不输出。",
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
        entries = _normalize_entries(self.params.get("entries"))
        per_entry = any(_ENTRY_PORT.match(str(key)) for key in inputs)
        mode = str(self.params.get("mode") or "concurrent")

        # 顶部触发端口接的是 true/false 信号；明确收到 false 时不处理。
        if inputs.get("trigger") is False:
            context.log("", "漏斗收到 false 触发，未处理", "debug")
            return {"data": [], "fields": [], "count": 0}

        if per_entry:
            output = self._run_entries(inputs, entries, context)
        else:
            output = self._run_legacy(inputs, entries, context)

        context.log(
            "",
            f"漏斗（{mode}）汇总 {output['count']} 条，字段与数据分端口输出",
            "info",
        )
        return output

    # ------------------------------------------------------------------
    def _run_entries(
        self,
        inputs: dict[str, Any],
        entries: list[dict[str, Any]],
        context: Any,
    ) -> dict[str, Any]:
        inherit = bool(self.params.get("inherit_fields", True))
        output_data: list[Any] = []
        output_fields: list[dict[str, Any]] = []

        for index, configured in enumerate(entries, start=1):
            raw_data = inputs.get(f"entry{index}_data", _MISSING)
            raw_fields = inputs.get(f"entry{index}_fields", _MISSING)
            if raw_data is _MISSING and raw_fields is _MISSING:
                continue

            data = None if raw_data is _MISSING else raw_data
            data, wrapped_fields = _split_wrapper(data)

            upstream_fields = None
            if raw_fields is not _MISSING:
                upstream_fields = _field_dict(raw_fields)
            if upstream_fields is None and wrapped_fields is not None:
                upstream_fields = wrapped_fields

            base = dict(upstream_fields) if (inherit and upstream_fields) else {}
            # 用户配置覆盖上游同名字段。
            base.update(configured)
            fields = _clean_fields(base)
            if data is None:
                continue

            # 上游给列表时按条展开，但共用本条目的字段配置。
            for item in _as_list(data):
                output_data.append(item)
                output_fields.append(dict(fields))

        return {
            "data": output_data,
            "fields": output_fields,
            "count": len(output_data),
        }

    def _run_legacy(
        self,
        inputs: dict[str, Any],
        entries: list[dict[str, Any]],
        context: Any,
    ) -> dict[str, Any]:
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
        if not data_items and not entries:
            return {"data": [], "fields": [], "count": 0}

        count = max(len(data_items), len(entries), 1) if (data_items or entries) else 0
        inherit = bool(self.params.get("inherit_fields", True))
        output_data: list[Any] = []
        output_fields: list[dict[str, Any]] = []
        for index in range(count):
            data = data_items[index] if index < len(data_items) else (
                data_items[-1] if data_items else None
            )
            base: dict[str, Any] = {}
            if inherit:
                if index < len(field_items) and isinstance(field_items[index], dict):
                    base = dict(field_items[index])
                elif len(field_items) == 1 and isinstance(field_items[0], dict):
                    base = dict(field_items[0])
            if index < len(entries):
                configured = entries[index]
            elif len(entries) == 1:
                configured = entries[0]
            else:
                configured = {}
            base.update(configured)
            output_data.append(data)
            output_fields.append(_clean_fields(base))

        return {
            "data": output_data,
            "fields": output_fields,
            "count": len(output_data),
        }
