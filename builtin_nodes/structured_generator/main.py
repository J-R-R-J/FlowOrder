from __future__ import annotations

from typing import Any

from backend.json_schema import validate
from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import extract_json, input_text, parse_json, render_template, resolve_provider


def _messages(system: str, prompt: str, feedback: list[str] | None = None) -> list[dict[str, str]]:
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
    ]
    if feedback:
        messages.append(
            {"role": "user", "content": "上次输出不符合 Schema：" + "；".join(feedback[:8])}
        )
    return messages


def _parse_output(text: str, schema: dict[str, Any]) -> tuple[Any, list[str]]:
    parsed = extract_json(text)
    if not isinstance(parsed, (dict, list)):
        return parsed, ["输出不是 JSON 对象/数组"]
    return parsed, validate(parsed, schema)


@register
class StructuredGeneratorNode(BaseNode):
    type_name = "structured_generator"
    display_name = "结构化生成"
    description = "按 JSON Schema 生成结构，校验失败自动纠正重试。"
    category = "AI 模型"
    icon = "{}"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("parsed", "any", "解析结果"),
        PortSpec("valid", "boolean", "有效"),
        PortSpec("errors", "array", "错误"),
        PortSpec("usage", "dict", "用量"),
        PortSpec("text", "string", "最终文本"),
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
                "default": "你只输出符合给定 JSON Schema 的 JSON，不要解释。",
            },
            "prompt": {
                "type": "string",
                "title": "提示词",
                "format": "textarea",
                "default": "{{input}}",
            },
            "schema": {
                "type": "string",
                "title": "JSON Schema",
                "format": "textarea",
                "default": '{\n  "type": "object",\n  "required": [],\n  "properties": {}\n}',
            },
            "max_retries": {
                "type": "integer",
                "title": "校验失败重试次数",
                "default": 1,
            },
            "temperature": {"type": "number", "title": "温度", "default": 0.2},
            "max_tokens": {"type": "integer", "title": "最大 Token", "default": 1024},
        },
    }

    def _schema(self, inputs: dict[str, Any]):
        schema = parse_json(self.params.get("schema"), {})
        if not isinstance(schema, dict):
            raise ValueError("schema 必须是 JSON 对象")
        prompt = render_template(str(self.params.get("prompt") or "{{input}}"), inputs).strip()
        if prompt == "{{input}}":
            prompt = input_text(inputs).strip()
        if not prompt:
            prompt = input_text(inputs).strip()
        if not prompt:
            raise ValueError("提示词为空")
        system = render_template(
            str(self.params.get("system_prompt") or ""), inputs
        ).strip() or "你只输出 JSON。"
        return schema, system, prompt

    def _provider(self, config: Any) -> tuple[str, str]:
        provider_id, _provider, model = resolve_provider(self.params, config)
        return provider_id, model

    def _setup(self, inputs: dict[str, Any], services: dict[str, Any]):
        config = services.get("config")
        secrets = services.get("secrets")
        if config is None or secrets is None:
            raise RuntimeError("结构化生成节点缺少模型服务")
        schema, system, prompt = self._schema(inputs)
        provider_id, model = self._provider(config)
        return config, secrets, schema, system, prompt, provider_id, model

    def _invoke(self, config, secrets, provider_id, model, messages):
        from backend.providers import chat

        return chat(
            provider_id=provider_id,
            model=model,
            messages=messages,
            config=config,
            store=secrets,
            temperature=max(0.0, min(2.0, float(self.params.get("temperature", 0.2)))),
            max_tokens=max(1, min(65536, int(self.params.get("max_tokens") or 1024))),
            reasoning_effort="auto",
            response_format="json",
            timeout=float(config.network.request_timeout),
        )

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        config, secrets, schema, system, prompt, provider_id, model = self._setup(
            inputs, getattr(context, "services", {}) or {}
        )
        messages = _messages(system, prompt)
        attempts = max(1, min(3, int(self.params.get("max_retries") or 0) + 1))
        parsed: Any = None
        errors: list[str] = []
        result: dict[str, Any] = {}
        for attempt in range(1, attempts + 1):
            context.check_cancelled()
            result = self._invoke(config, secrets, provider_id, model, messages)
            text = str(result.get("text") or "")
            parsed, errors = _parse_output(text, schema)
            if not errors:
                context.log("", f"结构化生成成功（第 {attempt} 次）", "info")
                return {
                    "parsed": parsed,
                    "valid": True,
                    "errors": [],
                    "usage": result.get("usage") or {},
                    "text": text,
                }
            messages = _messages(system, prompt, errors)
            context.log("", f"结构化校验失败（第 {attempt} 次）：{errors[0]}", "warning")
        return {
            "parsed": parsed,
            "valid": False,
            "errors": errors,
            "usage": result.get("usage") or {},
            "text": result.get("text") or "",
        }
