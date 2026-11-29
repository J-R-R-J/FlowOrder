from __future__ import annotations

from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import input_text, render_template, resolve_provider
from backend.pricing import estimate_cost

_ROLES = {"system", "user", "assistant"}


def _message_content(content: Any) -> str:
    if isinstance(content, list):
        return "".join(
            str(part.get("text") or "") if isinstance(part, dict) else str(part)
            for part in content
        )
    return str(content or "")


def _clean_messages(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        return []
    messages: list[dict[str, str]] = []
    for item in raw[:100]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().lower()
        if role not in _ROLES:
            continue
        messages.append(
            {"role": role, "content": _message_content(item.get("content"))[:100_000]}
        )
    return messages


def _system_text(params: dict[str, Any], inputs: dict[str, Any]) -> str:
    override = str(inputs.get("system") or "").strip()
    if override:
        return override
    return render_template(str(params.get("system_prompt") or ""), inputs).strip()


def _merge_system(
    messages: list[dict[str, str]], override: str, system: str
) -> list[dict[str, str]]:
    if override:
        return [
            {"role": "system", "content": override},
            *[item for item in messages if item.get("role") != "system"],
        ]
    if system and not any(item.get("role") == "system" for item in messages):
        return [{"role": "system", "content": system}, *messages]
    return messages


def _build_messages(params: dict[str, Any], inputs: dict[str, Any]) -> list[dict[str, str]]:
    messages = _clean_messages(inputs.get("messages"))
    override = str(inputs.get("system") or "").strip()
    system = _system_text(params, inputs)
    if messages:
        return _merge_system(messages, override, system)
    prompt = render_template(str(params.get("prompt") or "{{input}}"), inputs).strip()
    if prompt == "{{input}}":
        prompt = input_text(inputs).strip()
    if not prompt:
        prompt = input_text(inputs).strip()
    if not prompt:
        raise ValueError("提示词为空")
    built: list[dict[str, str]] = []
    if system:
        built.append({"role": "system", "content": system})
    built.append({"role": "user", "content": prompt})
    return built


@register
class ChatLLMNode(BaseNode):
    type_name = "chat_llm"
    display_name = "对话大模型"
    description = "通用 Chat Completion：接收 messages 或提示词，输出文本、用量与结束原因。"
    category = "AI 模型"
    icon = "◈"
    input_ports = [
        PortSpec("messages", "array", "消息数组"),
        PortSpec("input", "any", "输入 / 提示词"),
        PortSpec("system", "string", "系统提示词 / 技能"),
    ]
    output_ports = [
        PortSpec("text", "string", "回复"),
        PortSpec("usage", "dict", "用量"),
        PortSpec("finish_reason", "string", "结束原因"),
        PortSpec("model", "string", "模型"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "provider": {"type": "string", "title": "提供商（留空用默认）", "default": ""},
            "model": {"type": "string", "title": "模型（留空用默认）", "default": ""},
            "system_prompt": {
                "type": "string",
                "title": "系统提示词",
                "format": "textarea",
                "default": "",
            },
            "prompt": {
                "type": "string",
                "title": "用户提示词",
                "format": "textarea",
                "default": "{{input}}",
            },
            "temperature": {"type": "number", "title": "温度", "default": 0.7},
            "max_tokens": {"type": "integer", "title": "最大 Token", "default": 1024},
            "json_mode": {"type": "boolean", "title": "JSON 输出模式", "default": False},
        },
    }

    def _chat_setup(self, context: Any):
        from backend.providers import get_provider

        services = getattr(context, "services", {}) or {}
        config = services.get("config")
        secrets = services.get("secrets")
        if config is None or secrets is None:
            raise RuntimeError("对话节点缺少模型服务")
        provider_id, provider, model = resolve_provider(self.params, config)
        return config, secrets, provider_id, provider, model

    def _invoke(self, config, secrets, provider_id, model, messages):
        from backend.providers import chat

        return chat(
            provider_id=provider_id,
            model=model,
            messages=messages,
            config=config,
            store=secrets,
            temperature=max(0.0, min(2.0, float(self.params.get("temperature", 0.7)))),
            max_tokens=max(1, min(65536, int(self.params.get("max_tokens") or 1024))),
            reasoning_effort="auto",
            response_format="json" if bool(self.params.get("json_mode")) else "text",
            timeout=float(config.network.request_timeout),
        )

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        config, secrets, provider_id, provider, model = self._chat_setup(context)
        messages = _build_messages(self.params, inputs)
        result = self._invoke(config, secrets, provider_id, model, messages)
        usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
        usage = dict(usage)
        cost = estimate_cost(provider_id, model, usage)
        if cost is not None:
            usage["cost_usd"] = cost
        context.log("", f"对话完成：{len(result.get('text') or '')} 字符", "info")
        return {
            "text": result.get("text") or "",
            "usage": usage,
            "finish_reason": result.get("finish_reason") or "",
            "model": result.get("model") or model,
        }
