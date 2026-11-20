from __future__ import annotations

from typing import Any

from backend.deepseek import api_key, ocr_file
from backend.files import resolve_input
from backend.node_base import BaseNode, PortSpec, register


@register
class DeepSeekOcrNode(BaseNode):
    type_name = "deepseek_ocr"
    display_name = "DeepSeek OCR"
    description = "上传 PDF/图片/Office 文件做文字或版式识别；文件走句柄级校验与 100MiB 上限。"
    category = "AI 模型"
    icon = "⌕"
    input_ports = [PortSpec("input", "any", "文件路径")]
    output_ports = [
        PortSpec("pages", "array", "分页结果"),
        PortSpec("page_count", "integer", "页数"),
        PortSpec("raw_result", "dict", "原始响应"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "file_path": {"type": "string", "title": "文件路径", "default": ""},
            "purpose": {
                "type": "string",
                "title": "识别模式",
                "enum": ["text_recognition", "rich_layout_recognition"],
                "default": "text_recognition",
            },
            "api_key": {"type": "string", "title": "API Key（可留空用设置页）", "default": ""},
            "base_url": {"type": "string", "title": "API 基址", "default": "https://api.deepseek.com"},
            "timeout": {"type": "number", "title": "超时（秒）", "default": 180},
            "max_pages": {"type": "integer", "title": "最大页数", "default": 1000},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        secrets = services.get("secrets")
        paths = services.get("paths")
        if secrets is None or paths is None:
            raise RuntimeError("DeepSeek OCR 缺少运行服务")
        raw_path = str(self.params.get("file_path") or "").strip()
        if not raw_path:
            raw_path = str(inputs.get("input") or "").strip()
        if not raw_path:
            raise ValueError("请填写文件路径")
        target = resolve_input(paths, raw_path)
        key = api_key(secrets, str(self.params.get("api_key") or ""))
        data = ocr_file(
            target,
            key=key,
            base_url=str(self.params.get("base_url") or ""),
            purpose=str(self.params.get("purpose") or "text_recognition"),
            timeout=float(self.params.get("timeout") or 180),
            max_pages=max(1, int(self.params.get("max_pages") or 1000)),
        )
        pages = data.get("pages") if isinstance(data.get("pages"), list) else []
        context.log("", f"DeepSeek OCR {len(pages)} 页", "info")
        return {
            "pages": pages,
            "page_count": len(pages),
            "raw_result": data,
        }
