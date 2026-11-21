from __future__ import annotations

from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import input_text, render_template


def _doc_text(item: Any) -> str:
    if isinstance(item, dict):
        for key in ("text", "content", "page_content"):
            if isinstance(item.get(key), str):
                return item[key].strip()
        return ""
    return str(item or "").strip()


def _collect(documents: list[Any], dedupe: bool, max_chars: int) -> tuple[str, int]:
    parts: list[str] = []
    seen: set[str] = set()
    for item in documents:
        text = _doc_text(item)
        if not text:
            continue
        key = text[:500].lower()
        if dedupe and key in seen:
            continue
        seen.add(key)
        parts.append(text)
    context = "\n\n---\n\n".join(parts)
    if max_chars > 0 and len(context) > max_chars:
        context = context[:max_chars] + "…（已截断）"
    return context, len(parts)


@register
class ContextInjectorNode(BaseNode):
    type_name = "context_injector"
    display_name = "上下文注入"
    description = "把检索文档去重、截断并按模板拼进 system/user 消息。"
    category = "知识库"
    icon = "⇥"
    input_ports = [
        PortSpec("documents", "array", "文档数组"),
        PortSpec("input", "any", "用户问题"),
    ]
    output_ports = [
        PortSpec("messages", "array", "消息数组"),
        PortSpec("context_text", "string", "上下文"),
        PortSpec("count", "integer", "文档数"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "template": {
                "type": "string",
                "title": "提示词模板",
                "format": "textarea",
                "default": "参考资料：\n{{context}}\n\n问题：{{input}}",
            },
            "role": {
                "type": "string",
                "title": "消息角色",
                "enum": ["user", "system"],
                "default": "user",
            },
            "max_chars": {
                "type": "integer",
                "title": "上下文最大字符数",
                "default": 20000,
            },
            "dedupe": {"type": "boolean", "title": "按内容去重", "default": True},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        documents = inputs.get("documents")
        if not isinstance(documents, list):
            documents = []
        max_chars = max(0, min(1_000_000, int(self.params.get("max_chars") or 0)))
        context_text, count = _collect(
            documents, bool(self.params.get("dedupe", True)), max_chars
        )
        question = input_text(inputs).strip()
        template = self.params.get("template")
        template = str(template) if template is not None else "{{context}}"
        rendered = render_template(
            template,
            {**inputs, "context": context_text, "input": question},
        ).strip()
        if not rendered:
            raise ValueError("模板渲染结果为空")
        role = "system" if str(self.params.get("role") or "user") == "system" else "user"
        context.log("", f"注入 {count} 篇文档，共 {len(context_text)} 字符", "info")
        return {
            "messages": [{"role": role, "content": rendered}],
            "context_text": context_text,
            "count": count,
        }
