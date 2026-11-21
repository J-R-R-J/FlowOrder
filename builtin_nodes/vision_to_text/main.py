from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import input_text, render_template, resolve_provider
from backend.safe_path import SafePathError, read_bytes

_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def _image_path(params: dict[str, Any], inputs: dict[str, Any]) -> str:
    raw = inputs.get("image")
    if isinstance(raw, dict):
        raw = raw.get("path") or raw.get("absolute_path")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    configured = str(params.get("image") or "").strip()
    if configured:
        return configured
    value = inputs.get("input")
    if isinstance(value, str):
        return value.strip()
    return ""


def _mime(data: bytes) -> str:
    for magic, mime in _MAGIC:
        if data.startswith(magic):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def _messages(system: str, prompt: str, data_url: str) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    if system.strip():
        messages.append({"role": "system", "content": system.strip()})
    messages.append(
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }
    )
    return messages


@register
class VisionToTextNode(BaseNode):
    type_name = "vision_to_text"
    display_name = "图像理解"
    description = "把本地图片以 data URL 交给多模态模型，按提示词输出文本。"
    category = "AI 模型"
    icon = "◉"
    input_ports = [
        PortSpec("image", "any", "图片 / 路径"),
        PortSpec("input", "any", "提示词"),
    ]
    output_ports = [
        PortSpec("text", "string", "文本"),
        PortSpec("model", "string", "模型"),
        PortSpec("usage", "dict", "用量"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "provider": {"type": "string", "title": "提供商（留空用默认）", "default": ""},
            "model": {"type": "string", "title": "模型（留空用默认）", "default": ""},
            "image": {"type": "string", "title": "图片路径（可留空用输入）", "default": ""},
            "prompt": {
                "type": "string",
                "title": "提示词",
                "format": "textarea",
                "default": "描述这张图片的内容。",
            },
            "system_prompt": {
                "type": "string",
                "title": "系统提示词",
                "format": "textarea",
                "default": "",
            },
            "max_mb": {"type": "integer", "title": "图片大小上限（MB）", "default": 10},
        },
    }

    def _load(self, params: dict[str, Any], inputs: dict[str, Any], paths: Any) -> tuple[bytes, str]:
        raw_path = _image_path(params, inputs)
        if not raw_path:
            raise ValueError("请填写图片路径")
        target = Path(raw_path).expanduser()
        if not target.is_absolute():
            target = Path(paths.root) / target
        max_bytes = max(1, min(50, int(params.get("max_mb") or 10))) * 1024 * 1024
        try:
            data = read_bytes(target, root=Path(paths.root), max_bytes=max_bytes)
        except SafePathError as exc:
            raise ValueError(f"图片不可读取：{exc}") from exc
        mime = _mime(data)
        if not mime:
            raise ValueError("仅支持 PNG/JPEG/GIF/WEBP 图片")
        return data, mime

    def _services(self, context: Any):
        services = getattr(context, "services", {}) or {}
        config = services.get("config")
        secrets = services.get("secrets")
        paths = services.get("paths")
        if config is None or secrets is None or paths is None:
            raise RuntimeError("图像理解节点缺少运行服务")
        return config, secrets, paths

    def _invoke(self, config, secrets, provider_id, model, messages):
        from backend.providers import chat

        return chat(
            provider_id=provider_id,
            model=model,
            messages=messages,
            config=config,
            store=secrets,
            temperature=0.2,
            max_tokens=1024,
            reasoning_effort="auto",
            response_format="text",
            timeout=float(config.network.request_timeout),
        )

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        config, secrets, paths = self._services(context)
        data, mime = self._load(self.params, inputs, paths)
        data_url = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
        prompt = render_template(str(self.params.get("prompt") or ""), inputs).strip() or input_text(inputs).strip()
        prompt = prompt or "描述这张图片的内容。"
        system = render_template(str(self.params.get("system_prompt") or ""), inputs)
        provider_id, provider, model = resolve_provider(self.params, config)
        result = self._invoke(
            config, secrets, provider_id, model, _messages(system, prompt, data_url)
        )
        context.log("", f"图像理解完成：{len(result.get('text') or '')} 字符", "info")
        return {
            "text": result.get("text") or "",
            "model": result.get("model") or model,
            "usage": result.get("usage") or {},
        }
