from __future__ import annotations

from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import input_text, parse_json, render_template


def _texts(params: dict[str, Any], inputs: dict[str, Any]) -> list[str]:
    raw = render_template(str(params.get("text") or "{{input}}"), inputs).strip()
    if not raw:
        raw = input_text(inputs).strip()
    if not raw:
        value = inputs.get("input")
        if isinstance(value, list):
            return [str(item) for item in value if str(item).strip()]
        return []
    maybe = parse_json(raw, None)
    if isinstance(maybe, list):
        return [str(item) for item in maybe]
    return [raw]


@register
class EmbeddingNode(BaseNode):
    type_name = "embedding"
    display_name = "文本向量化"
    description = "调用 OpenAI 兼容 /embeddings 接口，把单个或批量文本转成向量。"
    category = "AI 模型"
    icon = "∿"
    input_ports = [PortSpec("input", "any", "文本 / 文本数组")]
    output_ports = [
        PortSpec("embedding", "vector", "向量"),
        PortSpec("vectors", "array", "批量向量"),
        PortSpec("dimensions_actual", "integer", "实际维度"),
        PortSpec("usage", "dict", "用量"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "provider": {"type": "string", "title": "提供商", "default": "deepseek"},
            "model": {"type": "string", "title": "Embedding 模型", "default": ""},
            "text": {"type": "string", "title": "文本（可留空用输入）", "format": "textarea", "default": ""},
            "dimensions": {"type": "integer", "title": "目标维度（可选）", "default": 0},
            "timeout": {"type": "number", "title": "超时（秒）", "default": 60},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        from backend.providers import embedding

        services = getattr(context, "services", {}) or {}
        config = services.get("config")
        secrets = services.get("secrets")
        if config is None or secrets is None:
            raise RuntimeError("向量化节点缺少运行服务")
        texts = _texts(self.params, inputs)
        if not texts:
            raise ValueError("向量化文本为空")
        provider = str(self.params.get("provider") or "deepseek")
        model = str(self.params.get("model") or "").strip()
        if not model:
            raise ValueError("请填写 embedding 模型")
        result = embedding(
            provider,
            model,
            texts,
            config,
            secrets,
            dimensions=int(self.params.get("dimensions") or 0) or None,
            timeout=float(self.params.get("timeout") or 60),
        )
        vectors = result["vectors"]
        context.log("", f"Embedding {len(vectors)} 条 × {result['dimensions']} 维", "info")
        return {
            "embedding": vectors[0] if len(vectors) == 1 else vectors,
            "vectors": vectors,
            "dimensions_actual": result["dimensions"],
            "usage": result.get("usage") or {},
        }
