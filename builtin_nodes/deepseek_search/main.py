from __future__ import annotations

from typing import Any

from backend.deepseek import api_key, search_web
from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import input_text, render_template
from backend.prompt_safety import sanitize_external


def _list_of(data: dict[str, Any]) -> list[Any]:
    for key in ("results", "data", "items"):
        value = data.get(key)
        if isinstance(value, list):
            return value
    return []


def _pick(item: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = item.get(key)
        if value:
            return value
    return ""


def _normalize(item: Any) -> dict[str, Any]:
    if isinstance(item, str):
        return {"title": sanitize_external(item[:300]), "url": "", "snippet": sanitize_external(item)}
    if not isinstance(item, dict):
        return {"title": "", "url": "", "snippet": ""}
    return {
        "title": sanitize_external(str(_pick(item, ("title", "name")))[:300]),
        "url": str(_pick(item, ("url", "link")))[:2000],
        "snippet": sanitize_external(
            str(_pick(item, ("snippet", "content", "description")))[:2000]
        ),
        "score": item.get("score"),
    }


def _query(params: dict[str, Any], inputs: dict[str, Any]) -> str:
    template = str(params.get("query") or "").strip()
    if template:
        rendered = render_template(template, inputs).strip()
        if rendered:
            return rendered
    raw = inputs.get("query")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return input_text(inputs).strip()


@register
class DeepSeekSearchNode(BaseNode):
    type_name = "deepseek_search"
    display_name = "DeepSeek 网页搜索"
    description = "调用 DeepSeek Search 检索网页，输出标题/链接/摘要。"
    category = "网络"
    icon = "⌕"
    input_ports = [
        PortSpec("query", "string", "查询"),
        PortSpec("input", "any", "查询 / 输入"),
    ]
    output_ports = [
        PortSpec("results", "array", "搜索结果"),
        PortSpec("count", "integer", "数量"),
        PortSpec("raw", "dict", "原始响应"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "title": "查询（可留空用输入）", "default": ""},
            "api_key": {"type": "string", "title": "API Key（可留空用设置页）", "default": ""},
            "base_url": {"type": "string", "title": "API 基址", "default": "https://api.deepseek.com"},
            "max_results": {"type": "integer", "title": "最大结果数", "default": 10},
            "timeout": {"type": "number", "title": "超时（秒）", "default": 60},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        secrets = services.get("secrets")
        if secrets is None:
            raise RuntimeError("DeepSeek 节点缺少密钥库服务")
        query = _query(self.params, inputs)
        if not 1 <= len(query) <= 2000:
            raise ValueError("查询长度必须在 1..2000 字符之间")
        key = api_key(secrets, str(self.params.get("api_key") or ""))
        data = search_web(
            query,
            key=key,
            base_url=str(self.params.get("base_url") or ""),
            max_results=max(1, min(50, int(self.params.get("max_results") or 10))),
            timeout=float(self.params.get("timeout") or 60),
        )
        results = [_normalize(item) for item in _list_of(data)]
        context.log("", f"DeepSeek 搜索 {len(results)} 条", "info")
        return {"results": results, "count": len(results), "raw": data}
