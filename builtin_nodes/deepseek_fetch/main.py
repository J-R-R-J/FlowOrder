from __future__ import annotations

from typing import Any

from backend.deepseek import api_key, fetch_url
from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import input_text, render_template
from backend.prompt_safety import sanitize_external


def _target_url(params: dict[str, Any], inputs: dict[str, Any]) -> str:
    template = str(params.get("url") or "").strip()
    if template:
        rendered = render_template(template, inputs).strip()
        if rendered:
            return rendered
    return input_text(inputs).strip()


@register
class DeepSeekFetchNode(BaseNode):
    type_name = "deepseek_fetch"
    display_name = "DeepSeek 网页抓取"
    description = "调用 DeepSeek Fetch 接口把网页转成 Markdown；URL 先过 SSRF 校验。"
    category = "网络"
    icon = "⇣"
    input_ports = [PortSpec("input", "any", "输入 / URL")]
    output_ports = [
        PortSpec("title", "string", "标题"),
        PortSpec("content", "string", "Markdown 正文"),
        PortSpec("status", "boolean", "成功"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "title": "URL（可留空用输入）", "default": ""},
            "api_key": {"type": "string", "title": "API Key（可留空用设置页）", "default": ""},
            "base_url": {"type": "string", "title": "API 基址", "default": "https://api.deepseek.com"},
            "timeout": {"type": "number", "title": "超时（秒）", "default": 60},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        secrets = services.get("secrets")
        if secrets is None:
            raise RuntimeError("DeepSeek 节点缺少密钥库服务")
        url = _target_url(self.params, inputs)
        if not url:
            raise ValueError("请填写 URL")
        key = api_key(secrets, str(self.params.get("api_key") or ""))
        data = fetch_url(
            url,
            key=key,
            base_url=str(self.params.get("base_url") or ""),
            timeout=float(self.params.get("timeout") or 60),
        )
        content = str(data.get("content") or data.get("markdown") or "")
        if len(content) > 10 * 1024 * 1024:
            content = content[: 10 * 1024 * 1024]
        content = sanitize_external(content)
        context.log("", f"DeepSeek Fetch {len(content)} 字符", "info")
        return {
            "title": str(data.get("title") or ""),
            "content": content,
            "status": True,
        }
