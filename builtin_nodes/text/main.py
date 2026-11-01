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


@register
class TextNode(BaseNode):
    type_name = "text"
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
        pattern = str(self.params.get("pattern") or "")
        replacement = str(self.params.get("replacement") or "")
        flags = 0 if bool(self.params.get("case_sensitive", False)) else re.IGNORECASE
        items: list[Any] = []
        parsed: Any = None

        if operation == "trim":
            text = text.strip()
        elif operation == "upper":
            text = text.upper()
        elif operation == "lower":
            text = text.lower()
        elif operation == "replace":
            if pattern:
                text = (
                    text.replace(pattern, replacement)
                    if flags == 0
                    else re.sub(re.escape(pattern), replacement, text, flags=flags)
                )
        elif operation == "regex_replace":
            if not pattern:
                raise ValueError("正则替换需要填写 pattern")
            try:
                text = re.sub(pattern, replacement, text, flags=flags)
            except re.error as exc:
                raise ValueError(f"正则表达式不合法：{exc}") from exc
        elif operation == "regex_extract":
            if not pattern:
                raise ValueError("正则抽取需要填写 pattern")
            try:
                found = re.findall(pattern, text, flags=flags)
            except re.error as exc:
                raise ValueError(f"正则表达式不合法：{exc}") from exc
            items = [item if not isinstance(item, tuple) else list(item) for item in found]
            text = "\n".join(
                " | ".join(str(part) for part in item) if isinstance(item, list) else str(item)
                for item in items
            )
        elif operation == "split":
            if pattern:
                items = text.split(pattern)
            else:
                items = text.split()
            items = [item.strip() for item in items if str(item).strip()]
            if bool(self.params.get("dedupe", True)):
                items = list(dict.fromkeys(items))
            text = "\n".join(str(item) for item in items)
        elif operation == "join":
            raw = inputs.get("items")
            if raw is None:
                raw = parse_json(text, None)
            if isinstance(raw, dict):
                raw = raw.get("items", [raw])
            items = parse_list(raw)
            text = str(self.params.get("separator") or ", ").join(str(item) for item in items)
        elif operation == "substring":
            start = int(self.params.get("start") or 0)
            end = int(self.params.get("end") if self.params.get("end") is not None else -1)
            text = text[start:] if end < 0 else text[start:end]
        elif operation == "strip_html":
            text = re.sub(r"<script[\s\S]*?</script>", "", text, flags=re.IGNORECASE)
            text = re.sub(r"<style[\s\S]*?</style>", "", text, flags=re.IGNORECASE)
            text = re.sub(r"<[^>]+>", " ", text)
            text = html.unescape(re.sub(r"[ \t\r\f\v]+", " ", text)).strip()
        elif operation == "length":
            items = [len(text)]
            text = str(len(text))
        elif operation == "json_pretty":
            parsed = parse_json(text, None)
            if parsed is None:
                raise ValueError("输入不是合法 JSON")
            text = json.dumps(parsed, ensure_ascii=False, indent=2)
        else:
            raise ValueError(f"未知文本处理方式：{operation}")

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
