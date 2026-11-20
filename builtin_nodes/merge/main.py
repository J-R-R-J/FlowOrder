from __future__ import annotations

from typing import Any

from backend.node_base import BaseNode, PortSpec, register


def _pairs(inputs: dict[str, Any]) -> list[tuple[str, Any]]:
    pairs = [(key, value) for key, value in inputs.items() if key != "input"]
    if "input" in inputs and not pairs:
        return [("input", inputs["input"])]
    return pairs


def _merge_object(
    pairs: list[tuple[str, Any]], include_key: bool
) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for key, value in pairs:
        if isinstance(value, dict):
            if include_key:
                merged[key] = value
            else:
                merged.update(value)
        else:
            merged[key] = value
    return merged


def _merge(
    mode: str, pairs: list[tuple[str, Any]], include_key: bool
) -> tuple[Any, list[Any]]:
    if mode == "last":
        merged = pairs[-1][1] if pairs else None
        return merged, [merged] if merged is not None else []
    if mode == "object":
        return _merge_object(pairs, include_key), list(pairs)
    items = [value for _, value in pairs]
    return items, items


@register
class MergeNode(BaseNode):
    type_name = "merge"
    cacheable = True
    display_name = "合并"
    description = "汇总多个上游输出。"
    category = "逻辑"
    icon = "⊕"
    input_ports = [PortSpec("input", "any", "输入（可多条）")]
    output_ports = [
        PortSpec("merged", "any", "合并结果"),
        PortSpec("items", "array", "数组"),
        PortSpec("count", "integer", "数量"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "title": "合并方式", "enum": ["array", "object", "last"], "default": "array"},
            "include_source_key": {"type": "boolean", "title": "保留上游节点名作为键", "default": True},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        pairs = _pairs(inputs)
        mode = str(self.params.get("mode") or "array")
        include_key = bool(self.params.get("include_source_key", True))
        merged, items = _merge(mode, pairs, include_key)
        context.log("", f"合并 {len(pairs)} 路上游", "info")
        return {"merged": merged, "items": items, "count": len(items)}
