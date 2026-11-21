from __future__ import annotations

import json
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import extract_json, input_text, parse_json

_TYPE_CHECKS = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "integer": int,
    "number": (int, float),
}


def _check_type(value: Any, expected: str, path: str, errors: list[str]) -> None:
    check = _TYPE_CHECKS.get(expected)
    if check is None:
        return
    if expected in {"integer", "number"} and isinstance(value, bool):
        errors.append(f"{path} 应为 {expected}")
        return
    if not isinstance(value, check):
        errors.append(f"{path} 应为 {expected}")


def _validate_object(
    value: dict, schema: dict, path: str, errors: list[str], depth: int
) -> None:
    for key in schema.get("required") or []:
        if isinstance(key, str) and key not in value:
            errors.append(f"{path}.{key} 缺失")
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return
    for key, child in properties.items():
        if key in value:
            _validate(value[key], child, f"{path}.{key}", errors, depth + 1)


def _validate_array(
    value: list, schema: dict, path: str, errors: list[str], depth: int
) -> None:
    items = schema.get("items")
    if not isinstance(items, dict):
        return
    for index, item in enumerate(value):
        _validate(item, items, f"{path}[{index}]", errors, depth + 1)


def _validate(value: Any, schema: Any, path: str, errors: list[str], depth: int = 0) -> None:
    if depth > 32 or not isinstance(schema, dict):
        return
    expected = schema.get("type")
    if isinstance(expected, str):
        _check_type(value, expected, path, errors)
    if expected == "object" and isinstance(value, dict):
        _validate_object(value, schema, path, errors, depth)
    if expected == "array" and isinstance(value, list):
        _validate_array(value, schema, path, errors, depth)


def _parse_text(text: str, autofix: bool) -> tuple[Any, list[str]]:
    try:
        return json.loads(text), []
    except ValueError:
        if not autofix:
            return None, ["不是合法 JSON"]
        parsed = extract_json(text)
        if parsed is None:
            return None, ["无法从文本中提取 JSON"]
        return parsed, []


@register
class OutputParserNode(BaseNode):
    type_name = "output_parser"
    display_name = "结构化输出解析"
    description = "从模型回复中提取 JSON，按精简 JSON Schema 校验。"
    category = "AI 模型"
    icon = "{ }"
    input_ports = [PortSpec("input", "any", "文本 / 回复")]
    output_ports = [
        PortSpec("parsed", "any", "解析结果"),
        PortSpec("valid", "boolean", "有效"),
        PortSpec("errors", "array", "错误"),
        PortSpec("text", "string", "原始文本"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "schema": {
                "type": "string",
                "title": "JSON Schema（对象）",
                "format": "textarea",
                "default": '{"type":"object","required":[],"properties":{}}',
            },
            "autofix": {
                "type": "boolean",
                "title": "尝试从 Markdown/文本中提取 JSON",
                "default": True,
            },
            "strict": {
                "type": "boolean",
                "title": "存在校验错误时使节点失败",
                "default": False,
            },
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        raw = input_text(inputs)
        text = str(self.params.get("text") or raw or "").strip()
        if not text:
            raise ValueError("没有可解析的文本")
        schema = parse_json(self.params.get("schema"), {})
        if not isinstance(schema, dict):
            raise ValueError("schema 必须是 JSON 对象")
        parsed, errors = _parse_text(text, bool(self.params.get("autofix", True)))
        if not errors:
            _validate(parsed, schema, "$", errors)
        valid = not errors
        if not valid and bool(self.params.get("strict", False)):
            raise ValueError("；".join(errors[:5]))
        context.log(
            "",
            f"解析结构化输出：{'有效' if valid else errors[0]}",
            "info" if valid else "warning",
        )
        return {
            "parsed": parsed,
            "valid": valid,
            "errors": errors,
            "text": text,
        }
