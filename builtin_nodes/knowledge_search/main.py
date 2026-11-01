from __future__ import annotations

import json
from typing import Any

from backend.knowledge import search_documents
from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import render_template


def _input_text(inputs: dict[str, Any]) -> str:
    value = inputs.get("input")
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("text", "content", "message", "query", "result"):
            if key in value and isinstance(value[key], str):
                return value[key]
    return json.dumps(value, ensure_ascii=False) if value is not None else ""


@register
class KnowledgeSearchNode(BaseNode):
    type_name = "knowledge_search"
    display_name = "知识库检索"
    description = "在本地知识库中检索相关片段。"
    category = "知识"
    icon = "⌕"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("result", "array", "片段数组"),
        PortSpec("text", "string", "拼接文本"),
        PortSpec("count", "integer", "数量"),
        PortSpec("query", "string", "查询"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "collection": {"type": "string", "title": "知识库集合", "default": "default"},
            "query": {"type": "string", "title": "查询", "format": "textarea", "default": ""},
            "top_k": {"type": "integer", "title": "返回片段数", "default": 5},
            "min_score": {"type": "number", "title": "最低分数", "default": 0.0},
            "max_chars": {"type": "integer", "title": "单片段最大字符", "default": 1200},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        paths = services.get("paths")
        if paths is None:
            raise RuntimeError("知识库节点缺少数据目录服务")
        template = str(self.params.get("query") or "")
        query = render_template(template, inputs).strip() if template.strip() else ""
        if not query or ("{{" in template and query == template.strip()):
            query = _input_text(inputs).strip()
        collection = render_template(str(self.params.get("collection") or ""), inputs).strip()
        results = search_documents(
            paths,
            collection=collection,
            query=query,
            top_k=int(self.params.get("top_k") or 5),
            min_score=float(self.params.get("min_score") or 0.0),
            max_chars=int(self.params.get("max_chars") or 1200),
        )
        text = "\n\n---\n\n".join(
            f"{item['title']}\n{item['content']}" for item in results
        )
        context.log("", f"知识检索「{query[:40]}」→ {len(results)} 个片段", "info")
        return {
            "result": results,
            "text": text,
            "count": len(results),
            "query": query,
        }
