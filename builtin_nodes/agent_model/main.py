from __future__ import annotations

import base64
import json
import mimetypes
from pathlib import Path
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import extract_json, parse_json, pick_path, render_template, resolve_model


def _default_input(inputs: dict[str, Any]) -> str:
    payload = inputs.get("input")
    if payload is None:
        return ""
    if isinstance(payload, str):
        return payload
    return json.dumps(payload, ensure_ascii=False)


def _prepare_prompt(params: dict[str, Any], inputs: dict[str, Any], batch: bool) -> str:
    raw_prompt = str(params.get("prompt") or "")
    if batch and raw_prompt.strip() in {"", "{{input.text}}", "{{input}}"}:
        raw_prompt = "{{item}}"
    prompt = render_template(raw_prompt, inputs)
    return prompt if prompt.strip() else _default_input(inputs).strip()


def _history_raw(inputs: dict[str, Any]) -> list[Any]:
    raw = inputs.get("history")
    if isinstance(raw, dict):
        raw = raw.get("messages")
    if isinstance(raw, list) and raw and isinstance(raw[0], list):
        raw = [item for group in raw for item in group]
    if raw is None:
        payload = inputs.get("input")
        if isinstance(payload, dict):
            raw = payload.get("messages")
    if raw is None:
        raw = inputs.get("messages")
    return raw if isinstance(raw, list) else []


def _history_item(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    role = str(item.get("role") or "user")
    content = item.get("content")
    if isinstance(content, list):
        content = "\n".join(
            str(part.get("text", part)) if isinstance(part, dict) else str(part)
            for part in content
        )
    if content is None:
        return None
    if role not in {"system", "user", "assistant", "tool"}:
        role = "user"
    return {"role": role, "content": str(content)}


def _attachment_refs(inputs: dict[str, Any]) -> list[dict[str, Any]]:
    raw = inputs.get("files")
    if raw is None:
        payload = inputs.get("input")
        if isinstance(payload, dict):
            raw = payload.get("files") or payload.get("file")
    if raw is None:
        return []
    refs = raw if isinstance(raw, list) else [raw]
    cleaned: list[dict[str, Any]] = []
    for ref in refs:
        if isinstance(ref, dict) and isinstance(ref.get("file"), dict):
            ref = ref["file"]
        if isinstance(ref, dict):
            cleaned.append(ref)
    return cleaned


def _attachment_path(
    ref: dict[str, Any], root: Path, context: Any
) -> Path | None:
    raw_path = str(ref.get("path") or ref.get("absolute_path") or "").strip()
    if not raw_path:
        return None
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = (root / path).resolve()
    if not path.exists() or not path.is_file():
        context.log("", f"附件不存在：{path}", "warning")
        return None
    return path


def _attachment_item(
    ref: dict[str, Any], path: Path, context: Any
) -> dict[str, Any] | None:
    size = path.stat().st_size
    if size > 25 * 1024 * 1024:
        context.log("", f"附件过大，已跳过：{path.name}（{size} 字节）", "warning")
        return None
    mime = str(
        ref.get("mime")
        or mimetypes.guess_type(path.name)[0]
        or "application/octet-stream"
    )
    is_text = bool(ref.get("is_text")) or mime.startswith("text/") or mime in {
        "application/json",
        "application/xml",
        "application/javascript",
    }
    if mime.startswith("image/"):
        data = base64.b64encode(path.read_bytes()).decode("ascii")
        return {
            "name": path.name,
            "mime": mime,
            "size": size,
            "kind": "image",
            "url": f"data:{mime};base64,{data}",
        }
    if is_text:
        text = path.read_text(encoding="utf-8", errors="replace")
        if len(text) > 200_000:
            text = text[:200_000] + "\n…（附件文本已截断）"
        return {
            "name": path.name,
            "mime": mime,
            "size": size,
            "kind": "text",
            "text": text,
        }
    return {"name": path.name, "mime": mime, "size": size, "kind": "binary"}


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
        PortSpec("files", "any", "文件"),
        PortSpec("history", "array", "对话历史"),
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
            "temperature": {"type": "number", "title": "温度", "default": 0.7, "minimum": 0, "maximum": 2},
            "max_tokens": {"type": "integer", "title": "最大输出 Token", "default": 2048, "minimum": 1, "maximum": 65536},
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
            "use_history": {"type": "boolean", "title": "使用上游 messages / history 作为对话历史", "default": False},
            "batch": {"type": "boolean", "title": "批量模式（逐项调用）", "default": False},
            "batch_field": {"type": "string", "title": "批量数组路径", "default": "items"},
            "timeout": {"type": "number", "title": "超时（秒）", "default": 120},
        },
    }

    def _resolve(self, services: dict[str, Any]):
        from backend.providers import get_provider

        config = services.get("config")
        secrets = services.get("secrets")
        if config is None or secrets is None:
            raise RuntimeError("模型节点缺少运行服务（config/secrets）")
        provider_id = str(
            self.params.get("provider") or config.agent.default_provider or "deepseek"
        )
        provider = get_provider(provider_id)
        return provider_id, resolve_model(self.params, config, provider), provider, config, secrets

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        provider_id, model, provider, config, secrets = self._resolve(services)
        batch = bool(self.params.get("batch", False))
        prompt = _prepare_prompt(self.params, inputs, batch)
        attachments = self._attachments(inputs, services, context)
        if not prompt and not attachments:
            raise ValueError("提示词为空：请填写用户提示词，或连接上游输出")

        settings = self._settings(config)
        history = self._history(inputs) if self.params.get("use_history", False) else []
        user_content, attachment_meta = self._user_content(prompt, attachments)
        system_prompt = render_template(str(self.params.get("system_prompt") or ""), inputs)

        if not batch:
            return self._run_single(
                provider_id,
                model,
                provider,
                config,
                secrets,
                settings,
                system_prompt,
                user_content,
                history,
                attachment_meta,
                context,
            )
        return self._run_batch(
            provider_id,
            model,
            config,
            secrets,
            settings,
            system_prompt,
            attachments,
            history,
            inputs,
            attachment_meta,
            context,
        )

    def _run_single(
        self,
        provider_id,
        model,
        provider,
        config,
        secrets,
        settings,
        system_prompt,
        user_content,
        history,
        attachment_meta,
        context,
    ) -> dict[str, Any]:
        result = self._call(
            provider_id,
            model,
            self._messages(system_prompt, user_content, history),
            config,
            secrets,
            settings,
        )
        return self._single(result, settings, provider, attachment_meta, context)

    def _run_batch(
        self,
        provider_id,
        model,
        config,
        secrets,
        settings,
        system_prompt,
        attachments,
        history,
        inputs,
        attachment_meta,
        context,
    ) -> dict[str, Any]:
        raw_items = self._batch_items(inputs)
        results = []
        for index, item in enumerate(raw_items):
            context.check_cancelled()
            item_prompt = render_template(
                str(self.params.get("prompt") or "{{item}}"), inputs, item
            )
            item_content, _ = self._user_content(item_prompt, attachments)
            result = self._call(
                provider_id,
                model,
                self._messages(system_prompt, item_content, history),
                config,
                secrets,
                settings,
            )
            parsed = (
                extract_json(result["text"])
                if settings["response_format"] == "json"
                else None
            )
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
            "attachments": attachment_meta,
        }

    def _settings(self, config: Any) -> dict[str, Any]:
        return {
            "temperature": max(0.0, min(2.0, float(self.params.get("temperature", 0.7)))),
            "max_tokens": max(
                1,
                min(65536, int(self.params.get("max_tokens") or config.agent.max_output_tokens)),
            ),
            "reasoning_effort": str(self.params.get("reasoning_effort") or "auto"),
            "response_format": str(self.params.get("response_format") or "text"),
            "timeout": float(self.params.get("timeout") or config.network.request_timeout),
        }

    @staticmethod
    def _call(provider_id, model, messages, config, secrets, settings):
        from backend.providers import chat

        return chat(
            provider_id=provider_id,
            model=model,
            messages=messages,
            config=config,
            store=secrets,
            **settings,
        )

    @staticmethod
    def _single(result, settings, provider, attachment_meta, context) -> dict[str, Any]:
        parsed = extract_json(result["text"]) if settings["response_format"] == "json" else None
        context.log(
            "",
            f"{provider.name} · {result['model']} → {result['elapsed_ms']} ms"
            + (f"，{len(result['text'])} 字" if result["text"] else "")
            + (f"，{len(attachment_meta)} 个附件" if attachment_meta else ""),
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
            "attachments": attachment_meta,
        }

    def _batch_items(self, inputs: dict[str, Any]) -> list[Any]:
        raw_items = pick_path(inputs, str(self.params.get("batch_field") or "items"))
        if raw_items is None:
            raw_items = inputs.get("input")
        if isinstance(raw_items, dict):
            raw_items = raw_items.get("items", [raw_items])
        if not isinstance(raw_items, list):
            raw_items = [raw_items]
        if len(raw_items) > 50:
            raise ValueError("批量模式单次最多 50 项，请先在上游过滤")
        return raw_items

    @staticmethod
    def _history(inputs: dict[str, Any]) -> list[dict[str, Any]]:
        items = (_history_item(item) for item in _history_raw(inputs)[-40:])
        return [item for item in items if item is not None]

    @staticmethod
    def _messages(
        system_prompt: str,
        prompt: Any,
        history: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [dict(item) for item in (history or [])]
        if system_prompt.strip():
            if messages and messages[0].get("role") == "system":
                messages[0] = {"role": "system", "content": system_prompt.strip()}
            else:
                messages.insert(0, {"role": "system", "content": system_prompt.strip()})
        if isinstance(prompt, str):
            if prompt.strip():
                messages.append({"role": "user", "content": prompt.strip()})
        elif prompt:
            messages.append({"role": "user", "content": prompt})
        return messages

    @staticmethod
    def _attachments(
        inputs: dict[str, Any],
        services: dict[str, Any],
        context: Any,
    ) -> list[dict[str, Any]]:
        refs = _attachment_refs(inputs)
        if not refs:
            return []
        paths = services.get("paths")
        if paths is None:
            raise RuntimeError("模型节点读取附件需要数据目录服务")
        attachments: list[dict[str, Any]] = []
        for ref in refs:
            path = _attachment_path(ref, paths.root, context)
            if path is None:
                continue
            item = _attachment_item(ref, path, context)
            if item is not None:
                attachments.append(item)
        return attachments

    @staticmethod
    def _user_content(
        prompt: str,
        attachments: list[dict[str, Any]],
    ) -> tuple[Any, list[dict[str, Any]]]:
        if not attachments:
            return prompt, []
        meta: list[dict[str, Any]] = []
        text_blocks: list[str] = []
        image_parts: list[dict[str, Any]] = []
        for attachment in attachments:
            meta.append(
                {
                    "name": attachment.get("name"),
                    "mime": attachment.get("mime"),
                    "size": attachment.get("size"),
                    "kind": attachment.get("kind"),
                }
            )
            if attachment["kind"] == "text":
                text_blocks.append(
                    f"\\n\\n--- 文件：{attachment['name']} ---\\n{attachment['text']}"
                )
            elif attachment["kind"] == "binary":
                text_blocks.append(
                    f"\\n\\n[附件：{attachment['name']}（{attachment['mime']}，"
                    f"{attachment['size']} 字节）无法内联为文本或图片]"
                )
            elif attachment["kind"] == "image":
                image_parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": attachment["url"]},
                    }
                )
        combined = prompt + "".join(text_blocks)
        if not image_parts:
            return combined, meta
        content: list[dict[str, Any]] = []
        if combined.strip():
            content.append({"type": "text", "text": combined})
        content.extend(image_parts)
        return content, meta
