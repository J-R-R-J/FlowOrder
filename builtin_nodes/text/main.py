from __future__ import annotations

import html
import json
import re
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json, parse_list, render_template


def _plain_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("text", "content", "message", "result", "output"):
            if key in value:
                return _plain_text(value[key])
    return json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)


def _source_text(self: Any, inputs: dict[str, Any]) -> str:
    template = str(self.params.get("text") or "")
    if template.strip():
        rendered = render_template(template, inputs)
        if "{{" in template and rendered == template.strip():
            return _plain_text(inputs.get("text") if inputs.get("text") is not None else inputs.get("input"))
        return rendered
    return _plain_text(inputs.get("text") if inputs.get("text") is not None else inputs.get("input"))


def _op_simple(text: str, transform) -> tuple[str, list, Any]:
    return transform(text), [], None


def _op_replace(text, inputs, params, pattern, replacement, flags):
    if not pattern:
        return text, [], None
    if flags == 0:
        return text.replace(pattern, replacement), [], None
    return re.sub(re.escape(pattern), replacement, text, flags=flags), [], None


def _op_regex_replace(text, inputs, params, pattern, replacement, flags):
    if not pattern:
        raise ValueError("正则替换需要填写 pattern")
    try:
        return re.sub(pattern, replacement, text, flags=flags), [], None
    except re.error as exc:
        raise ValueError(f"正则表达式不合法：{exc}") from exc


def _op_regex_extract(text, inputs, params, pattern, replacement, flags):
    if not pattern:
        raise ValueError("正则抽取需要填写 pattern")
    try:
        found = re.findall(pattern, text, flags=flags)
    except re.error as exc:
        raise ValueError(f"正则表达式不合法：{exc}") from exc
    items = [item if not isinstance(item, tuple) else list(item) for item in found]
    rendered = "\n".join(
        " | ".join(str(part) for part in item) if isinstance(item, list) else str(item)
        for item in items
    )
    return rendered, items, None


def _op_split(text, inputs, params, pattern, replacement, flags):
    items = text.split(pattern) if pattern else text.split()
    items = [item.strip() for item in items if str(item).strip()]
    if bool(params.get("dedupe", True)):
        items = list(dict.fromkeys(items))
    return "\n".join(str(item) for item in items), items, None


def _op_join(text, inputs, params, pattern, replacement, flags):
    raw = inputs.get("items")
    if raw is None:
        raw = parse_json(text, None)
    if isinstance(raw, dict):
        raw = raw.get("items", [raw])
    items = parse_list(raw)
    separator = str(params.get("separator") or ", ")
    return separator.join(str(item) for item in items), items, None


def _op_substring(text, inputs, params, pattern, replacement, flags):
    start = int(params.get("start") or 0)
    raw_end = params.get("end")
    end = int(raw_end if raw_end is not None else -1)
    return (text[start:] if end < 0 else text[start:end]), [], None


def _op_strip_html(text, inputs, params, pattern, replacement, flags):
    text = re.sub(r"<script[\s\S]*?</script>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<style[\s\S]*?</style>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    return html.unescape(re.sub(r"[ \t\r\f\v]+", " ", text)).strip(), [], None


def _op_length(text, inputs, params, pattern, replacement, flags):
    size = len(text)
    return str(size), [size], None


def _op_json_pretty(text, inputs, params, pattern, replacement, flags):
    parsed = parse_json(text, None)
    if parsed is None:
        raise ValueError("输入不是合法 JSON")
    return json.dumps(parsed, ensure_ascii=False, indent=2), [], parsed


_OPS = {
    "trim": lambda text, *_: _op_simple(text, str.strip),
    "upper": lambda text, *_: _op_simple(text, str.upper),
    "lower": lambda text, *_: _op_simple(text, str.lower),
    "replace": _op_replace,
    "regex_replace": _op_regex_replace,
    "regex_extract": _op_regex_extract,
    "split": _op_split,
    "join": _op_join,
    "substring": _op_substring,
    "strip_html": _op_strip_html,
    "length": _op_length,
    "json_pretty": _op_json_pretty,
}


def _apply_operation(operation: str, text: str, inputs, params, pattern, replacement, flags):
    handler = _OPS.get(operation)
    if handler is None:
        raise ValueError(f"未知文本处理方式：{operation}")
    return handler(text, inputs, params, pattern, replacement, flags)


@register
class TextNode(BaseNode):
    type_name = "text"
    cacheable = True
    display_name = "文本处理"
    description = "对文本做拼接、分割、替换、正则抽取与截取。"
    category = "数据"
    icon = "T"
    input_ports = [PortSpec("input", "any", "输入"), PortSpec("text", "string", "文本")]
    output_ports = [
        PortSpec("text", "string", "文本"),
        PortSpec("items", "array", "数组"),
        PortSpec("count", "integer", "数量"),
        PortSpec("json", "any", "JSON"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "operation": {"type": "string", "title": "处理方式", "default": "trim"},
            "text": {"type": "string", "title": "输入文本 / 模板", "format": "textarea", "default": ""},
            "pattern": {"type": "string", "title": "查找 / 正则 / 分隔符", "default": ""},
            "replacement": {"type": "string", "title": "替换为", "default": ""},
            "separator": {"type": "string", "title": "连接分隔符", "default": ", "},
            "start": {"type": "integer", "title": "截取起点", "default": 0},
            "end": {"type": "integer", "title": "截取终点（-1 为末尾）", "default": -1},
            "max_chars": {"type": "integer", "title": "最大字符数（0 不限制）", "default": 0},
            "dedupe": {"type": "boolean", "title": "数组去重", "default": True},
            "case_sensitive": {"type": "boolean", "title": "区分大小写", "default": False},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        operation = str(self.params.get("operation") or "trim")
        text = _source_text(self, inputs)
        flags = 0 if bool(self.params.get("case_sensitive", False)) else re.IGNORECASE
        text, items, parsed = _apply_operation(
            operation,
            text,
            inputs,
            self.params,
            str(self.params.get("pattern") or ""),
            str(self.params.get("replacement") or ""),
            flags,
        )
        max_chars = int(self.params.get("max_chars") or 0)
        if max_chars > 0 and len(text) > max_chars:
            text = text[:max_chars] + "…"
        if not items:
            items = [text] if text else []
        context.log("", f"文本 {operation} → {len(text)} 字", "debug")
        return {
            "text": text,
            "items": items,
            "count": len(items),
            "json": parsed,
        }
