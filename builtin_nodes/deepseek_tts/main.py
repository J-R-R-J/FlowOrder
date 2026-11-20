from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from backend.audit import audit_context
from backend.deepseek import api_key, text_to_speech
from backend.node_base import BaseNode, PortSpec, register
from backend.safe_path import write_bytes


@register
class DeepSeekTtsNode(BaseNode):
    type_name = "deepseek_tts"
    display_name = "DeepSeek 语音合成"
    description = "把文本合成音频并写入 outputs/；单次文本 10000 字符、音频 50MB 上限。"
    category = "AI 模型"
    icon = "♫"
    input_ports = [PortSpec("input", "any", "文本")]
    output_ports = [
        PortSpec("audio_file", "string", "音频路径"),
        PortSpec("relative_path", "string", "相对路径"),
        PortSpec("status", "boolean", "成功"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "title": "文本（可留空用输入）", "format": "textarea", "default": ""},
            "voice": {"type": "string", "title": "音色", "default": "stella"},
            "format": {"type": "string", "title": "格式", "enum": ["mp3", "wav", "opus"], "default": "mp3"},
            "api_key": {"type": "string", "title": "API Key（可留空用设置页）", "default": ""},
            "base_url": {"type": "string", "title": "API 基址", "default": "https://api.deepseek.com"},
            "timeout": {"type": "number", "title": "超时（秒）", "default": 120},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        secrets = services.get("secrets")
        paths = services.get("paths")
        if secrets is None or paths is None:
            raise RuntimeError("DeepSeek TTS 缺少运行服务")
        text = str(self.params.get("text") or "").strip()
        if not text:
            text = str(inputs.get("input") or "").strip()
        if not text:
            raise ValueError("TTS 文本为空")
        key = api_key(secrets, str(self.params.get("api_key") or ""))
        fmt = str(self.params.get("format") or "mp3")
        audio = text_to_speech(
            text,
            key=key,
            base_url=str(self.params.get("base_url") or ""),
            voice=str(self.params.get("voice") or "stella"),
            fmt=fmt,
            timeout=float(self.params.get("timeout") or 120),
        )
        folder = Path(paths.root) / "outputs"
        folder.mkdir(parents=True, exist_ok=True)
        name = f"tts-{uuid.uuid4().hex[:12]}.{fmt}"
        target = folder / name
        write_bytes(target, audio, root=paths.root)
        relative = f"outputs/{name}"
        audit_context(
            context,
            "node.deepseek_tts",
            action="synthesize",
            target=relative,
            detail={"bytes": len(audio), "voice": str(self.params.get("voice") or "")},
        )
        context.log("", f"DeepSeek TTS {len(audio)} 字节 → {relative}", "info")
        return {
            "audio_file": str(target),
            "relative_path": relative,
            "status": True,
        }
