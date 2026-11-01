from __future__ import annotations

import json
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json, pick_path, render_template


def _default_input(inputs: dict[str, Any]) -> str:
    payload = inputs.get("input")
    if payload is None:
        return ""
    if isinstance(payload, str):
        return payload
    return json.dumps(payload, ensure_ascii=False)


def _extract_json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        pass
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        try:
            return json.loads("\n".join(lines).strip())
        except ValueError:
            pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        end = text.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except ValueError:
                continue
    return None


@register
class AgentModelNode(BaseNode):
    type_name = "agent_model"
    display_name = "模型调用"
    description = "调用 OpenAI 兼容大模型；支持提示词、思考强度、JSON 输出与逐项批处理。"
    category = "AI 模型"
    icon = "✦"
    input_ports = [
        PortSpec("input", "any", "输入"),
        PortSpec("prompt", "string", "提示词"),
    ]
    output_ports = [
        PortSpec("text", "string", "文本"),
        PortSpec("json", "any", "JSON"),
        PortSpec("usage", "dict", "用量"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "provider": {
                "type": "string",
                "title": "模型提供商",
                "enum": ["deepseek", "kimi", "qwen", "glm", "volcengine", "openai"],
                "default": "deepseek",
            },
            "model": {"type": "string", "title": "模型 / 接入点", "default": ""},
            "system_prompt": {
                "type": "string",
                "title": "系统提示词",
                "format": "textarea",
                "default": "你是一个严谨的工作流助手。只输出用户要求的内容。",
            },
            "prompt": {
                "type": "string",
                "title": "用户提示词",
                "format": "textarea",
                "default": "{{input.text}}",
            },
            "temperature": {"type": "number", "title": "温度", "default": 0.7},
            "max_tokens": {"type": "integer", "title": "最大输出 Token", "default": 2048},
            "reasoning_effort": {
                "type": "string",
                "title": "思考强度",
                "enum": ["auto", "minimal", "low", "medium", "high"],
                "default": "auto",
            },
            "response_format": {
                "type": "string",
                "title": "输出格式",
                "enum": ["text", "json"],
                "default": "text",
            },
            "use_history": {"type": "boolean", "title": "使用上游 messages 作为对话历史", "default": False},
            "batch": {"type": "boolean", "title": "批量模式（逐项调用）", "default": False},
            "batch_field": {"type": "string", "title": "批量数组路径", "default": "items"},
            "timeout": {"type": "number", "title": "超时（秒）", "default": 120},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        from backend.providers import PROVIDER_BY_ID, chat, get_provider

        services = getattr(context, "services", {}) or {}
        config = services.get("config")
        secrets = services.get("secrets")
        if config is None or secrets is None:
            raise RuntimeError("模型节点缺少运行服务（config/secrets）")

        provider_id = str(self.params.get("provider") or config.agent.default_provider or "deepseek")
        provider = get_provider(provider_id)
        model = str(self.params.get("model") or "").strip()
        if not model:
            default_model = config.agent.default_model.strip()
            if default_model and config.agent.default_provider != provider.id:
                default_model = ""
            model = default_model or (provider.models[0] if provider.models else "")
        if not model:
            raise ValueError("请填写模型名称")

        system_prompt = render_template(str(self.params.get("system_prompt") or ""), inputs)
        raw_prompt = str(self.params.get("prompt") or "")
        if bool(self.params.get("batch", False)) and raw_prompt.strip() in {"", "{{input.text}}", "{{input}}"}:
            raw_prompt = "{{item}}"
        prompt = render_template(raw_prompt, inputs)
        if not prompt.strip():
            prompt = _default_input(inputs).strip()
        if not prompt:
            raise ValueError("提示词为空：请填写用户提示词，或连接上游输出")

        temperature = float(self.params.get("temperature", 0.7))
        max_tokens = int(self.params.get("max_tokens") or config.agent.max_output_tokens)
        reasoning = str(self.params.get("reasoning_effort") or "auto")
        response_format = str(self.params.get("response_format") or "text")
        timeout = float(self.params.get("timeout") or config.network.request_timeout)
        batch = bool(self.params.get("batch", False))
        history = self._history(inputs) if self.params.get("use_history", False) else []

        if not batch:
            result = chat(
                provider_id=provider_id,
                model=model,
                messages=self._messages(system_prompt, prompt, history),
                config=config,
                store=secrets,
                temperature=temperature,
                max_tokens=max_tokens,
                reasoning_effort=reasoning,
                response_format=response_format,
                timeout=timeout,
            )
            parsed = _extract_json(result["text"]) if response_format == "json" else None
            context.log(
                "",
                f"{provider.name} · {result['model']} → {result['elapsed_ms']} ms"
                + (f"，{len(result['text'])} 字" if result["text"] else ""),
                "info",
            )
            return {
                "text": result["text"],
                "json": parsed,
                "reasoning": result["reasoning"],
                "usage": result["usage"],
                "provider": result["provider"],
                "model": result["model"],
                "elapsed_ms": result["elapsed_ms"],
            }

        raw_items = pick_path(inputs, str(self.params.get("batch_field") or "items"))
        if raw_items is None:
            raw_items = inputs.get("input")
        if isinstance(raw_items, dict):
            raw_items = raw_items.get("items", [raw_items])
        if not isinstance(raw_items, list):
            raw_items = [raw_items]
        if len(raw_items) > 50:
            raise ValueError("批量模式单次最多 50 项，请先在上游过滤")
        results = []
        for index, item in enumerate(raw_items):
            context.check_cancelled()
            item_prompt = render_template(str(self.params.get("prompt") or "{{item}}"), inputs, item)
            result = chat(
                provider_id=provider_id,
                model=model,
                messages=self._messages(system_prompt, item_prompt, history),
                config=config,
                store=secrets,
                temperature=temperature,
                max_tokens=max_tokens,
                reasoning_effort=reasoning,
                response_format=response_format,
                timeout=timeout,
            )
            parsed = _extract_json(result["text"]) if response_format == "json" else None
            results.append(
                {
                    "index": index,
                    "text": result["text"],
                    "json": parsed,
                    "usage": result["usage"],
                }
            )
            context.log("", f"批量 {index + 1}/{len(raw_items)} 完成", "debug")
        return {
            "text": "\n\n".join(item["text"] for item in results),
            "json": [item["json"] for item in results],
            "items": results,
            "count": len(results),
            "provider": provider_id,
            "model": model,
        }

    @staticmethod
    def _history(inputs: dict[str, Any]) -> list[dict[str, Any]]:
        raw = None
        payload = inputs.get("input")
        if isinstance(payload, dict):
            raw = payload.get("messages")
        if raw is None:
            raw = inputs.get("messages")
        if not isinstance(raw, list):
            return []
        history: list[dict[str, Any]] = []
        for item in raw[-40:]:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "user")
            content = item.get("content")
            if isinstance(content, list):
                content = "\n".join(str(part.get("text", part)) if isinstance(part, dict) else str(part) for part in content)
            if content is None:
                continue
            if role not in {"system", "user", "assistant", "tool"}:
                role = "user"
            history.append({"role": role, "content": str(content)})
        return history

    @staticmethod
    def _messages(
        system_prompt: str,
        prompt: str,
        history: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [dict(item) for item in (history or [])]
        if system_prompt.strip():
            if messages and messages[0].get("role") == "system":
                messages[0] = {"role": "system", "content": system_prompt.strip()}
            else:
                messages.insert(0, {"role": "system", "content": system_prompt.strip()})
        if prompt.strip():
            messages.append({"role": "user", "content": prompt.strip()})
        return messages
