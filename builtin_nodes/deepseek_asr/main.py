from __future__ import annotations

from typing import Any

from backend.deepseek import api_key, speech_to_text
from backend.files import resolve_input
from backend.node_base import BaseNode, PortSpec, register


@register
class DeepSeekAsrNode(BaseNode):
    type_name = "deepseek_asr"
    display_name = "DeepSeek 语音识别"
    description = "上传音频文件转文字；文件走句柄级校验与 100MiB 上限。"
    category = "AI 模型"
    icon = "♪"
    input_ports = [PortSpec("input", "any", "文件路径")]
    output_ports = [PortSpec("text", "string", "转录文本"), PortSpec("status", "boolean", "成功")]
    params_schema = {
        "type": "object",
        "properties": {
            "file_path": {"type": "string", "title": "音频文件路径", "default": ""},
            "language": {"type": "string", "title": "语言（可留空自动检测）", "default": ""},
            "api_key": {"type": "string", "title": "API Key（可留空用设置页）", "default": ""},
            "base_url": {"type": "string", "title": "API 基址", "default": "https://api.deepseek.com"},
            "timeout": {"type": "number", "title": "超时（秒）", "default": 120},
            "max_minutes": {"type": "number", "title": "最大音频时长（分钟）", "default": 60},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        secrets = services.get("secrets")
        paths = services.get("paths")
        if secrets is None or paths is None:
            raise RuntimeError("DeepSeek ASR 缺少运行服务")
        raw_path = str(self.params.get("file_path") or "").strip() or str(
            inputs.get("input") or ""
        ).strip()
        if not raw_path:
            raise ValueError("请填写音频文件路径")
        target = resolve_input(paths, raw_path)
        key = api_key(secrets, str(self.params.get("api_key") or ""))
        data = speech_to_text(
            target,
            key=key,
            base_url=str(self.params.get("base_url") or ""),
            language=str(self.params.get("language") or ""),
            timeout=float(self.params.get("timeout") or 120),
            max_seconds=max(1.0, float(self.params.get("max_minutes") or 60) * 60),
        )
        text = str(data.get("text") or data.get("transcript") or "")
        context.log("", f"DeepSeek ASR {len(text)} 字符", "info")
        return {"text": text, "status": True}
