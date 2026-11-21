from __future__ import annotations

from pathlib import Path
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.safe_path import SafePathError, read_bytes


def _target_text(params: dict[str, Any], inputs: dict[str, Any]) -> str:
    text = str(params.get("text") or "")
    if text.strip():
        return text
    raw = inputs.get("path") or params.get("path") or inputs.get("input")
    return raw.strip() if isinstance(raw, str) else ""


def _load_file(source: str, root: Path) -> tuple[bytes, dict[str, Any]]:
    target = Path(source)
    if not target.is_absolute():
        target = root / target
    try:
        data = read_bytes(target, root=root, max_bytes=2 * 1024 * 1024)
    except SafePathError as exc:
        raise ValueError(f"文件不可读取：{exc}") from exc
    metadata = {
        "source": "file",
        "path": str(target),
        "suffix": target.suffix.lower(),
        "bytes": len(data),
    }
    return data, metadata


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("仅支持 UTF-8 文本文件") from exc


@register
class DocumentLoaderNode(BaseNode):
    type_name = "document_loader"
    display_name = "文档加载"
    description = "从工作区读取 UTF-8 文本/JSON/Markdown，或直接接收文本，输出标准文档对象。"
    category = "数据"
    icon = "▤"
    input_ports = [
        PortSpec("path", "string", "文件路径"),
        PortSpec("input", "any", "文本 / 路径"),
    ]
    output_ports = [
        PortSpec("documents", "array", "文档"),
        PortSpec("count", "integer", "文档数"),
        PortSpec("text", "string", "文本"),
        PortSpec("metadata", "dict", "元数据"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "title": "文件路径（相对数据目录或绝对路径）",
                "default": "",
            },
            "text": {
                "type": "string",
                "title": "直接文本（优先于文件）",
                "format": "textarea",
                "default": "",
            },
            "max_chars": {
                "type": "integer",
                "title": "最大字符数（0 不限制）",
                "default": 0,
            },
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        source = _target_text(self.params, inputs)
        if not source:
            raise ValueError("请填写文件路径或文本")
        services = getattr(context, "services", {}) or {}
        paths = services.get("paths")
        if paths is None:
            raise RuntimeError("文档加载节点缺少数据目录服务")
        root = Path(paths.root)
        if str(self.params.get("text") or "").strip():
            data = source.encode("utf-8")
            metadata = {"source": "params", "bytes": len(data)}
        else:
            data, metadata = _load_file(source, root)
        text = _decode(data)
        limit = max(0, min(2_000_000, int(self.params.get("max_chars") or 0)))
        if limit and len(text) > limit:
            text = text[:limit]
            metadata["truncated"] = True
        document = {"text": text, "metadata": metadata}
        context.log("", f"加载文档 {len(text)} 字符", "info")
        return {
            "documents": [document],
            "count": 1,
            "text": text,
            "metadata": metadata,
        }
