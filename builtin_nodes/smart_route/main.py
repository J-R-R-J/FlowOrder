from __future__ import annotations

import json
import re
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import render_template


def _text_of(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("text", "content", "message", "prompt"):
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                return item
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _extract_json(text: str) -> Any:
    try:
        return json.loads(text)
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


def _parse_candidates(raw: Any, default_provider: str) -> list[dict[str, str]]:
    items: list[Any] = []
    if isinstance(raw, str):
        items = [line for line in raw.splitlines()]
    elif isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        items = raw.get("models") or raw.get("items") or []
        if not isinstance(items, list):
            items = [items]
    result: list[dict[str, str]] = []
    for item in items:
        if isinstance(item, dict):
            provider = str(item.get("provider") or default_provider).strip()
            model = str(item.get("model") or item.get("name") or "").strip()
            label = str(item.get("label") or model or provider).strip()
        else:
            text = str(item or "").strip()
            if not text:
                continue
            provider = default_provider
            model = text
            if ":" in text:
                head, tail = text.split(":", 1)
                if head.strip() in {"deepseek", "kimi", "qwen", "glm", "volcengine", "openai", "ollama"}:
                    provider, model = head.strip(), tail.strip()
            label = model
        if model:
            result.append({"provider": provider, "model": model, "label": label})
    return result


@register
class SmartRouteNode(BaseNode):
    type_name = "smart_route"
    display_name = "智能路由"
    description = "用本地 Ollama 轻量模型判断请求复杂度，在本地与云端模型之间分发；本地故障时自动降级。"
    category = "AI 模型"
    icon = "⇄"
    input_ports = [
        PortSpec("input", "any", "输入"),
        PortSpec("prompt", "string", "提示词"),
        PortSpec("models", "any", "候选模型"),
        PortSpec("history", "array", "对话历史"),
    ]
    output_ports = [
        PortSpec("text", "string", "文本"),
        PortSpec("json", "any", "JSON"),
        PortSpec("decision", "dict", "路由决策"),
        PortSpec("usage", "dict", "用量"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "candidates": {
                "type": "string",
                "title": "候选模型（每行一个）",
                "format": "textarea",
                "default": "",
                "description": "格式：provider:model，例如 ollama:qwen2.5:3b / deepseek:deepseek-chat。按从轻到强排序。",
            },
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
            "use_local_router": {"type": "boolean", "title": "优先用本地模型做判断", "default": True},
            "router_model": {
                "type": "string",
                "title": "本地判断模型",
                "default": "",
                "description": "留空使用设置中的「本地路由模型」；本地不可用时自动改用规则。",
            },
            "fallback_provider": {"type": "string", "title": "兜底提供商", "default": ""},
            "fallback_model": {"type": "string", "title": "兜底模型", "default": ""},
            "temperature": {"type": "number", "title": "温度", "default": 0.4, "minimum": 0, "maximum": 2},
            "max_tokens": {"type": "integer", "title": "最大输出 Token", "default": 2048, "minimum": 1, "maximum": 65536},
            "response_format": {
                "type": "string",
                "title": "输出格式",
                "enum": ["text", "json"],
                "default": "text",
            },
            "timeout": {"type": "number", "title": "调用超时（秒）", "default": 120},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        config = services.get("config")
        secrets = services.get("secrets")
        if config is None or secrets is None:
            raise RuntimeError("智能路由缺少运行服务（config/secrets）")

        prompt = render_template(str(self.params.get("prompt") or "{{input.text}}"), inputs).strip()
        if not prompt:
            prompt = _text_of(inputs.get("input")).strip()
        if not prompt:
            raise ValueError("提示词为空：请填写用户提示词，或连接上游输出")

        default_provider, default_model = self._defaults(config)
        candidates = self._candidates(inputs, default_provider, default_model)
        decision = self._decide(prompt, candidates, config, secrets, context)
        context.log(
            "",
            f"路由到 {decision['provider']} / {decision['model']}（{decision['reason']}）",
            "info",
        )
        messages = self._build_messages(inputs, prompt)
        attempts = self._attempts(decision, candidates, default_provider, default_model)
        chosen, result = self._invoke(attempts, messages, config, secrets, context)
        if chosen is not decision:
            decision = {**decision, "fallback": True}
        parsed = _extract_json(result["text"]) if self.params.get("response_format") == "json" else None
        return {
            "text": result["text"],
            "json": parsed,
            "decision": {**decision, "actual_provider": result["provider"], "actual_model": result["model"]},
            "usage": result["usage"],
            "provider": result["provider"],
            "model": result["model"],
            "elapsed_ms": result["elapsed_ms"],
        }

    def _defaults(self, config: Any) -> tuple[str, str]:
        default_provider = str(config.agent.default_provider or "deepseek")
        default_model = str(config.agent.default_model or "").strip()
        if not default_model:
            try:
                from backend.providers import get_provider

                models = get_provider(default_provider).models
                default_model = models[0] if models else ""
            except ValueError:
                default_model = ""
        return default_provider, default_model

    def _candidates(self, inputs, default_provider: str, default_model: str) -> list[dict[str, str]]:
        candidates = _parse_candidates(inputs.get("models"), default_provider)
        if not candidates:
            candidates = _parse_candidates(str(self.params.get("candidates") or ""), default_provider)
        if not candidates:
            candidates = [
                {
                    "provider": default_provider,
                    "model": default_model,
                    "label": default_model or default_provider,
                }
            ]
        candidates = [item for item in candidates if item.get("model")]
        if not candidates:
            raise ValueError("没有可用的候选模型，请填写候选列表或设置默认模型")
        return candidates

    def _build_messages(self, inputs, prompt: str) -> list[dict[str, Any]]:
        system_prompt = render_template(str(self.params.get("system_prompt") or ""), inputs)
        history = inputs.get("history") if isinstance(inputs.get("history"), list) else []
        messages = []
        if system_prompt.strip():
            messages.append({"role": "system", "content": system_prompt.strip()})
        if history:
            messages.extend(item for item in history if isinstance(item, dict))
        messages.append({"role": "user", "content": prompt})
        return messages

    def _attempts(self, decision, candidates, default_provider: str, default_model: str):
        attempts: list[dict[str, str]] = [decision]
        fallback_provider = str(self.params.get("fallback_provider") or "").strip()
        fallback_model = str(self.params.get("fallback_model") or "").strip()
        if fallback_provider and fallback_model:
            attempts.append({"provider": fallback_provider, "model": fallback_model, "reason": "兜底"})
        if default_provider and default_model:
            attempts.append(
                {"provider": default_provider, "model": default_model, "reason": "默认模型兜底"}
            )
        for item in candidates:
            attempts.append({**item, "reason": "候选兜底"})
        return attempts

    def _invoke(self, attempts, messages, config, secrets, context):
        from backend.providers import ProviderError, chat

        seen: set[tuple[str, str]] = set()
        last_error: Exception | None = None
        for item in attempts:
            key = (item["provider"], item["model"])
            if key in seen:
                continue
            seen.add(key)
            try:
                result = chat(
                    provider_id=item["provider"],
                    model=item["model"],
                    messages=messages,
                    config=config,
                    store=secrets,
                    temperature=float(self.params.get("temperature", 0.4)),
                    max_tokens=int(self.params.get("max_tokens") or config.agent.max_output_tokens),
                    reasoning_effort="auto",
                    response_format=str(self.params.get("response_format") or "text"),
                    timeout=float(self.params.get("timeout") or config.network.request_timeout),
                )
            except (ProviderError, ValueError, RuntimeError) as exc:
                last_error = exc
                context.log(
                    "",
                    f"{item['provider']} / {item['model']} 调用失败，尝试下一个：{exc}",
                    "warning",
                )
                continue
            return item, result
        raise RuntimeError(f"所有候选模型都调用失败：{last_error}")

    def _decide(self, prompt: str, candidates: list[dict[str, str]], config: Any, secrets: Any, context: Any) -> dict[str, Any]:
        if bool(self.params.get("use_local_router", True)):
            local = self._local_decide(prompt, candidates, config, secrets, context)
            if local is not None:
                return local
        return self._rule_decide(prompt, candidates)

    def _local_decide(self, prompt: str, candidates: list[dict[str, str]], config: Any, secrets: Any, context: Any) -> dict[str, Any] | None:
        from backend.providers import ProviderError, chat, list_models

        model = str(self.params.get("router_model") or config.agent.ollama_router_model or "").strip()
        if not model:
            context.log("", "未配置本地路由模型，改用规则判断", "debug")
            return None
        try:
            available = list_models(
                provider_id="ollama",
                config=config,
                store=secrets,
                timeout=min(3.0, float(config.agent.router_timeout)),
            )
            names = {str(name).lower() for name in available.get("models", [])}
            if names and model.lower() not in names:
                context.log("", f"本地模型 {model} 不在 Ollama 列表中，改用规则判断", "warning")
                return None
        except (ProviderError, ValueError, RuntimeError) as exc:
            context.log("", f"Ollama 健康检查失败，改用规则判断：{exc}", "debug")
            return None

        options = "\n".join(f"{index + 1}. {item['provider']} / {item['model']}" for index, item in enumerate(candidates))
        router_prompt = (
            "你是一个模型路由器。根据任务复杂度，从下列模型中选择最合适的一个。"
            "只输出一个数字编号，不要解释。\n"
            f"任务：{prompt[:2000]}\n\n候选：\n{options}"
        )
        try:
            result = chat(
                provider_id="ollama",
                model=model,
                messages=[{"role": "user", "content": router_prompt}],
                config=config,
                store=secrets,
                temperature=0.0,
                max_tokens=8,
                timeout=float(config.agent.router_timeout),
            )
        except (ProviderError, ValueError, RuntimeError) as exc:
            context.log("", f"本地路由判断失败，改用规则：{exc}", "warning")
            return None
        match = re.search(r"\d+", result["text"])
        if not match:
            context.log("", "本地路由没有返回编号，改用规则", "warning")
            return None
        index = int(match.group()) - 1
        if index < 0 or index >= len(candidates):
            context.log("", "本地路由返回的编号越界，改用规则", "warning")
            return None
        chosen = candidates[index]
        return {
            "provider": chosen["provider"],
            "model": chosen["model"],
            "mode": "local",
            "reason": f"本地 {model} 判断",
            "candidates": len(candidates),
        }

    @staticmethod
    def _rule_decide(prompt: str, candidates: list[dict[str, str]]) -> dict[str, Any]:
        text = prompt.lower()
        complex_markers = (
            "代码", "推理", "证明", "架构", "分析", "数学", "算法", "debug", "重构",
            "code", "reason", "analyze", "architecture", "plan", "step by step",
        )
        score = 0
        if len(prompt) > 600:
            score += 1
        if len(prompt) > 2000:
            score += 1
        if "```" in prompt:
            score += 1
        if any(marker in text for marker in complex_markers):
            score += 1
        if score >= 3:
            index = len(candidates) - 1
            reason = "规则：高复杂度"
        elif score == 2 and len(candidates) > 2:
            index = len(candidates) // 2
            reason = "规则：中等复杂度"
        else:
            index = 0
            reason = "规则：轻量请求"
        chosen = candidates[index]
        return {
            "provider": chosen["provider"],
            "model": chosen["model"],
            "mode": "rule",
            "reason": reason,
            "candidates": len(candidates),
        }

    def on_close(self) -> None:
        pass
