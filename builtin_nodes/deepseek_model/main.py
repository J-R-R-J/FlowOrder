from __future__ import annotations

from typing import Any

from backend.deepseek import api_key, model_chat
from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import input_text, render_template


def _prompt(params: dict[str, Any], inputs: dict[str, Any]) -> str:
    template = str(params.get("prompt") or "{{input}}")
    prompt = render_template(template, inputs).strip()
    if not prompt:
        prompt = input_text(inputs).strip()
    if not prompt:
        raise ValueError("提示词为空")
    return prompt


def _parse_response(data: dict[str, Any], fallback_model: str) -> tuple[str, str, dict, str]:
    choices = data.get("choices") if isinstance(data.get("choices"), list) else []
    message = choices[0].get("message") if choices and isinstance(choices[0], dict) else {}
    if not isinstance(message, dict):
        message = {}
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    content = str(message.get("content") or "")
    reasoning = str(message.get("reasoning_content") or message.get("reasoning") or "")
    if not content and not reasoning:
        raise RuntimeError("DeepSeek 返回了空内容")
    return content, reasoning, usage, str(data.get("model") or fallback_model)


@register
class DeepSeekModelNode(BaseNode):
    type_name = "deepseek_model"
    display_name = "DeepSeek 对话"
    description = "调用 DeepSeek chat / reasoner，支持模型、温度、最大 Token 与总 Token 预算。"
    category = "AI 模型"
    icon = "✦"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("content", "string", "回复"),
        PortSpec("reasoning", "string", "思考内容"),
        PortSpec("usage", "dict", "用量"),
        PortSpec("model", "string", "模型"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "model": {"type": "string", "title": "模型", "default": "deepseek-chat"},
            "prompt": {"type": "string", "title": "提示词", "format": "textarea", "default": "{{input}}"},
            "api_key": {"type": "string", "title": "API Key（可留空用设置页）", "default": ""},
            "base_url": {"type": "string", "title": "API 基址", "default": "https://api.deepseek.com"},
            "temperature": {"type": "number", "title": "温度", "default": 0.7},
            "max_tokens": {"type": "integer", "title": "最大 Token", "default": 2048},
            "max_total_tokens": {"type": "integer", "title": "总 Token 预算", "default": 50000},
            "timeout": {"type": "number", "title": "超时（秒）", "default": 60},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        secrets = services.get("secrets")
        if secrets is None:
            raise RuntimeError("DeepSeek 节点缺少密钥库服务")
        prompt = _prompt(self.params, inputs)
        key = api_key(secrets, str(self.params.get("api_key") or ""))
        model = str(self.params.get("model") or "deepseek-chat")
        data = model_chat(
            prompt,
            key=key,
            model=model,
            base_url=str(self.params.get("base_url") or ""),
            temperature=max(0.0, min(2.0, float(self.params.get("temperature", 0.7)))),
            max_tokens=max(1, min(65536, int(self.params.get("max_tokens") or 2048))),
            timeout=float(self.params.get("timeout") or 60),
        )
        content, reasoning, usage, actual_model = _parse_response(data, model)
        total = int(usage.get("total_tokens") or 0)
        budget = max(1000, int(self.params.get("max_total_tokens") or 50000))
        if total > budget:
            raise RuntimeError(f"DeepSeek Token 用量 {total} 超过预算 {budget}")
        context.log("", f"DeepSeek {model} → {total} tokens", "info")
        return {
            "content": content,
            "reasoning": reasoning,
            "usage": usage,
            "model": actual_model,
        }
