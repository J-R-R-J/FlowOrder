from __future__ import annotations

import json
from typing import Any

from backend.knowledge import write_document
from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json, render_template


def _input_text(inputs: dict[str, Any]) -> str:
    value = inputs.get("input")
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("text", "content", "message", "result"):
            if key in value and isinstance(value[key], str):
                return value[key]
    return json.dumps(value, ensure_ascii=False) if value is not None else ""


@register
class KnowledgeWriteNode(BaseNode):
    type_name = "knowledge_write"
    display_name = "知识库写入"
    description = "把文本写入本地知识库 collection。"
    category = "知识"
    icon = "✚"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("id", "string", "文档 ID"),
        PortSpec("title", "string", "标题"),
        PortSpec("collection", "string", "集合"),
        PortSpec("path", "string", "相对路径"),
        PortSpec("bytes", "integer", "字节数"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "collection": {"type": "string", "title": "知识库集合", "default": "default"},
            "title": {"type": "string", "title": "标题", "default": "{{input.title}}"},
            "content": {"type": "string", "title": "内容", "format": "textarea", "default": "{{input}}"},
            "metadata": {"type": "string", "title": "元数据", "format": "textarea", "default": "{}"},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        paths = services.get("paths")
        if paths is None:
            raise RuntimeError("知识库节点缺少数据目录服务")
        template = str(self.params.get("content") or "")
        content = render_template(template, inputs).strip() if template.strip() else ""
        if not template.strip() or ("{{" in template and content == template.strip()):
            fallback = _input_text(inputs).strip()
            if fallback and (not content or content == template.strip()):
                content = fallback
        if not content:
            raise ValueError("知识内容为空")
        title_template = str(self.params.get("title") or "")
        title = render_template(title_template, inputs).strip()
        if not title or ("{{" in title_template and title == title_template.strip()):
            title = "未命名文档"
        collection = render_template(str(self.params.get("collection") or "default"), inputs).strip() or "default"
        raw_meta = render_template(str(self.params.get("metadata") or "{}"), inputs)
        metadata = parse_json(raw_meta, {})
        if not isinstance(metadata, dict):
            raise ValueError("元数据必须是 JSON 对象")
        result = write_document(
            paths,
            collection=collection,
            title=title,
            content=content,
            metadata=metadata,
        )
        context.log("", f"知识写入 {result['collection']}/{result['title']}（{result['bytes']} 字节）", "info")
        return result
