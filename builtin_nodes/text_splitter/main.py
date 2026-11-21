from __future__ import annotations

from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import input_text, render_template


def _text_of(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("text", "content", "page_content"):
            if isinstance(value.get(key), str):
                return value[key]
        return ""
    return "" if value is None else str(value)


def _documents(inputs: dict[str, Any]) -> list[dict[str, Any]]:
    raw = inputs.get("documents")
    if isinstance(raw, list):
        docs = []
        for index, item in enumerate(raw):
            metadata = dict(item.get("metadata") or {}) if isinstance(item, dict) else {}
            metadata.setdefault("source_index", index)
            docs.append({"text": _text_of(item), "metadata": metadata})
        return [item for item in docs if item["text"].strip()]
    text = _text_of(inputs.get("input"))
    return [{"text": text, "metadata": {}}] if text.strip() else []


def _cut_point(text: str, start: int, size: int) -> int:
    end = min(len(text), start + size)
    if end >= len(text):
        return end
    window = text[start:end]
    for mark, extra in (("\n\n", 2), ("\n", 1), ("。", 1), (". ", 2)):
        cut = window.rfind(mark)
        if cut >= size // 2:
            return start + cut + extra
    return end


def split_text(text: str, size: int, overlap: int) -> list[str]:
    """按长度切分，并优先在段落/句子边界断开。"""
    size = max(1, size)
    overlap = max(0, min(overlap, size - 1))
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = _cut_point(text, start, size)
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return chunks


def chunk_documents(
    documents: list[dict[str, Any]], size: int, overlap: int
) -> list[dict[str, Any]]:
    chunks: list[dict[str, Any]] = []
    for document_index, document in enumerate(documents):
        for part in split_text(document["text"], size, overlap):
            metadata = dict(document.get("metadata") or {})
            metadata["document_index"] = document_index
            metadata["chunk_index"] = len(chunks)
            chunks.append(
                {
                    "id": f"chunk-{document_index}-{metadata['chunk_index']}",
                    "text": part,
                    "metadata": metadata,
                }
            )
    return chunks


@register
class TextSplitterNode(BaseNode):
    type_name = "text_splitter"
    display_name = "文本切分"
    description = "把长文本或文档数组切成带重叠的片段，保留来源元数据。"
    category = "数据"
    icon = "✂"
    input_ports = [
        PortSpec("input", "any", "文本 / 文档"),
        PortSpec("documents", "array", "文档数组"),
    ]
    output_ports = [
        PortSpec("chunks", "array", "片段"),
        PortSpec("count", "integer", "片段数"),
        PortSpec("text", "string", "拼接文本"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "title": "文本（可留空用输入）",
                "format": "textarea",
                "default": "",
            },
            "chunk_size": {"type": "integer", "title": "片段长度（字符）", "default": 800},
            "overlap": {"type": "integer", "title": "重叠长度（字符）", "default": 80},
            "separator": {"type": "string", "title": "拼接分隔符", "default": "\n\n"},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        template = str(self.params.get("text") or "")
        if template.strip():
            documents = [
                {
                    "text": render_template(template, inputs),
                    "metadata": {"source": "params"},
                }
            ]
        else:
            documents = _documents(inputs)
        if not documents:
            text = input_text(inputs).strip()
            documents = [{"text": text, "metadata": {}}] if text else []
        size = max(1, min(100_000, int(self.params.get("chunk_size") or 800)))
        overlap = max(0, int(self.params.get("overlap") or 0))
        chunks = chunk_documents(documents, size, overlap)
        context.log("", f"切分 {len(documents)} 篇文档为 {len(chunks)} 段", "info")
        separator = str(self.params.get("separator") or "\n\n")
        return {
            "chunks": chunks,
            "count": len(chunks),
            "text": separator.join(item["text"] for item in chunks),
        }
