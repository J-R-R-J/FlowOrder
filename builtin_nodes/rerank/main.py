from __future__ import annotations

import re
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import input_text

_WORD = re.compile(r"[a-z0-9_]+")
_CJK = re.compile(r"[\u4e00-\u9fff]")


def _terms(text: str) -> set[str]:
    lowered = text.lower()
    terms = set(_WORD.findall(lowered))
    terms.update(_CJK.findall(lowered))
    return terms


def fill_score(query: str, text: str, phrase_bonus: float = 0.5) -> float:
    query_terms = _terms(query)
    if not query_terms:
        return 0.0
    document_terms = _terms(text)
    overlap = len(query_terms & document_terms) / len(query_terms)
    phrase = phrase_bonus if query.strip().lower() in text.lower() else 0.0
    return round(overlap + phrase, 4)


def _score_documents(
    query: str, documents: list[Any], bonus: float
) -> list[tuple[float, dict[str, Any]]]:
    scored: list[tuple[float, dict[str, Any]]] = []
    for index, item in enumerate(documents):
        if isinstance(item, dict):
            text = str(item.get("text") or item.get("content") or "")
            document = dict(item)
        else:
            text = str(item)
            document = {"text": text}
        metadata = dict(document.get("metadata") or {})
        metadata.setdefault("source_index", index)
        document["metadata"] = metadata
        scored.append((fill_score(query, text, bonus), document))
    return scored


def _select(
    scored: list[tuple[float, dict[str, Any]]], top_k: int
) -> list[tuple[float, dict[str, Any]]]:
    rated = sorted(scored, key=lambda pair: (-pair[0], pair[1]["metadata"]["source_index"]))
    if top_k <= 0:
        return rated
    return rated[:top_k]


@register
class RerankNode(BaseNode):
    type_name = "rerank"
    display_name = "检索重排序"
    description = "用查询词对候选文档做本地词面重排，输出排序文档与分数。"
    category = "知识库"
    icon = "↕"
    input_ports = [
        PortSpec("query", "string", "查询"),
        PortSpec("documents", "array", "候选文档"),
    ]
    output_ports = [
        PortSpec("ranked_documents", "array", "排序文档"),
        PortSpec("scores", "array", "分数"),
        PortSpec("count", "integer", "数量"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "title": "查询（可留空用输入）", "default": ""},
            "top_k": {"type": "integer", "title": "保留前 K 条（0 全部）", "default": 5},
            "phrase_bonus": {
                "type": "number",
                "title": "完整短语加分",
                "default": 0.5,
            },
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        query = str(self.params.get("query") or inputs.get("query") or input_text(inputs)).strip()
        if not query:
            raise ValueError("请填写查询")
        documents = inputs.get("documents")
        if not isinstance(documents, list) or not documents:
            raise ValueError("需要 documents 数组")
        bonus = max(0.0, min(10.0, float(self.params.get("phrase_bonus") or 0.5)))
        scored = _score_documents(query, documents, bonus)
        top_k = max(0, min(len(scored), int(self.params.get("top_k") or 0)))
        selected = _select(scored, top_k)
        ranked = []
        for score, document in selected:
            item = dict(document)
            item["score"] = score
            ranked.append(item)
        context.log("", f"重排 {len(documents)} 篇文档", "info")
        return {
            "ranked_documents": ranked,
            "scores": [score for score, _ in selected],
            "count": len(ranked),
        }
