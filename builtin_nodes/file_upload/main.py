from __future__ import annotations

import base64
import mimetypes
from typing import Any

from backend.files import resolve_input
from backend.node_base import BaseNode, PortSpec, register


TEXT_SUFFIXES = {
    ".txt", ".md", ".json", ".yaml", ".yml", ".csv", ".tsv", ".log", ".py",
    ".js", ".ts", ".css", ".html", ".xml", ".toml", ".ini", ".sql", ".sh",
}


@register
class FileUploadNode(BaseNode):
    type_name = "file_upload"
    display_name = "文件上传"
    description = "读取上传文件或本地文件，输出文本、Base64 与元信息。"
    category = "文件"
    icon = "⇧"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("file", "dict", "文件引用"),
        PortSpec("text", "string", "文本"),
        PortSpec("base64", "string", "Base64"),
        PortSpec("meta", "dict", "元信息"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "title": "文件路径", "default": ""},
            "mode": {"type": "string", "title": "读取方式", "enum": ["text", "base64", "auto"], "default": "auto"},
            "encoding": {"type": "string", "title": "文本编码", "default": "utf-8"},
            "max_mb": {"type": "number", "title": "最大读取 MB", "default": 10},
            "preview_chars": {"type": "integer", "title": "文本预览字符数", "default": 4000},
        },
        "required": ["path"],
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        paths = services.get("paths")
        if paths is None:
            raise RuntimeError("文件节点缺少运行服务（paths）")
        path = resolve_input(paths, str(self.params.get("path") or ""))
        max_bytes = int(float(self.params.get("max_mb") or 10) * 1024 * 1024)
        size = path.stat().st_size
        if size > max_bytes:
            raise ValueError(f"文件 {size} 字节，超过上限 {max_bytes} 字节")
        raw = path.read_bytes()
        mode = str(self.params.get("mode") or "auto")
        suffix = path.suffix.lower()
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        is_text = suffix in TEXT_SUFFIXES or mime.startswith("text/") or mime in {
            "application/json", "application/xml", "application/javascript",
        }
        if mode == "auto":
            mode = "text" if is_text else "base64"
        text = ""
        encoded = ""
        if mode == "text":
            text = raw.decode(str(self.params.get("encoding") or "utf-8"), errors="replace")
            limit = int(self.params.get("preview_chars") or 4000)
            if len(text) > limit:
                text = text[:limit] + f"\n…（已截断，共 {len(text)} 字符）"
        else:
            encoded = base64.b64encode(raw).decode("ascii")
        meta = {
            "name": path.name,
            "path": str(path),
            "size": size,
            "mime": mime,
            "suffix": suffix,
            "is_text": is_text,
        }
        file_ref = {
            "name": path.name,
            "path": str(path),
            "relative_path": self._relative_path(paths, path),
            "size": size,
            "mime": mime,
            "suffix": suffix,
            "is_text": is_text,
            "mode": mode,
        }
        meta["file"] = file_ref
        context.log("", f"读取文件 {path.name}（{size} 字节，{mode}）", "info")
        return {"file": file_ref, "text": text, "base64": encoded, "meta": meta}

    @staticmethod
    def _relative_path(paths: Any, path: Any) -> str:
        try:
            return path.relative_to(paths.root).as_posix()
        except (AttributeError, ValueError):
            return str(path)
