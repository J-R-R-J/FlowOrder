from __future__ import annotations

import json
import re
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_list, pick_path


def _match(value: Any, operator: str, target: Any) -> bool:
    if operator == "truthy":
        if isinstance(value, str):
            return value.strip().lower() not in {"", "0", "false", "no", "null", "none"}
        return bool(value)
    if operator == "exists":
        return value is not None
    if operator in {"equals", "not_equals"}:
        result = str(value) == str(target)
        return not result if operator == "not_equals" else result
    if operator in {"contains", "not_contains"}:
        result = str(target).lower() in str(value).lower()
        return not result if operator == "not_contains" else result
    if operator == "regex":
        try:
            return re.search(str(target), str(value), re.IGNORECASE) is not None
        except re.error as exc:
            raise ValueError(f"正则表达式不合法：{exc}") from exc
    if operator in {"gt", "lt"}:
        try:
            left, right = float(value), float(target)
        except (TypeError, ValueError) as exc:
            raise ValueError("gt/lt 要求两边是数字") from exc
        return left > right if operator == "gt" else left < right
    raise ValueError(f"未知条件：{operator}")


@register
class FilterNode(BaseNode):
    type_name = "filter"
    cacheable = True
    display_name = "过滤 / 去重"
    description = "按条件筛选数组、按字段去重并可限制数量。"
    category = "逻辑"
    icon = "⌁"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("items", "array", "结果"),
        PortSpec("count", "integer", "数量"),
        PortSpec("text", "string", "文本"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "field": {"type": "string", "title": "数组路径", "default": "items"},
            "item_field": {"type": "string", "title": "每项取值字段", "default": ""},
            "operator": {"type": "string", "title": "条件", "enum": ["truthy", "equals", "not_equals", "contains", "not_contains", "regex", "gt", "lt", "exists"], "default": "truthy"},
            "value": {"type": "string", "title": "比较值", "default": ""},
            "dedupe_field": {"type": "string", "title": "去重字段", "default": ""},
            "limit": {"type": "integer", "title": "最多保留", "default": 50},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        payload = inputs.get("input")
        field = str(self.params.get("field") or "").strip()
        raw = pick_path(inputs, field, None) if field else payload
        if raw is None:
            raw = payload
        items = parse_list(raw)
        item_field = str(self.params.get("item_field") or "").strip()
        operator = str(self.params.get("operator") or "truthy")
        target = self.params.get("value", "")
        kept = []
        seen: set[str] = set()
        dedupe_field = str(self.params.get("dedupe_field") or "").strip()
        for item in items:
            value = pick_path(item, item_field, None) if item_field else item
            if not _match(value, operator, target):
                continue
            if dedupe_field:
                key = str(pick_path(item, dedupe_field, value))
                if key in seen:
                    continue
                seen.add(key)
            kept.append(item)
            if len(kept) >= int(self.params.get("limit") or 50):
                break
        text = "\n".join(
            json.dumps(item, ensure_ascii=False) if isinstance(item, (dict, list)) else str(item)
            for item in kept
        )
        context.log("", f"过滤后保留 {len(kept)}/{len(items)} 项", "info")
        return {"items": kept, "count": len(kept), "text": text}
