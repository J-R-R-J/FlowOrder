from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from backend.node_base import BaseNode, PortSpec, register
from backend.safe_path import SafePathError, read_bytes

MAX_ENBX_BYTES = 64 * 1024 * 1024
MAX_XML_BYTES = 8 * 1024 * 1024
MAX_IMAGES = 50
MAX_IMAGE_BYTES = 20 * 1024 * 1024
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


def _target_text(params: dict[str, Any], inputs: dict[str, Any]) -> str:
    text = str(params.get("text") or "")
    if text.strip():
        return text
    raw = inputs.get("path") or params.get("path") or inputs.get("input")
    return raw.strip() if isinstance(raw, str) else ""


def _load_file(source: str, root: Path, max_bytes: int = 2 * 1024 * 1024) -> tuple[bytes, dict[str, Any]]:
    target = Path(source)
    if not target.is_absolute():
        target = root / target
    try:
        data = read_bytes(target, root=root, max_bytes=max_bytes)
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


def _safe_entry(name: str) -> bool:
    text = str(name or "").replace("\\", "/")
    return bool(text) and not text.startswith("/") and ".." not in text.split("/") and ":" not in text


def _slide_key(name: str) -> tuple[int, str]:
    stem = Path(name).stem
    digits = "".join(ch for ch in stem if ch.isdigit())
    return (int(digits) if digits else 0, name)


def _slide_texts(payload: bytes) -> list[str]:
    try:
        root = ElementTree.fromstring(payload)
    except ElementTree.ParseError:
        return []
    values: list[str] = []
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] != "Text":
            continue
        text = " ".join(str(node.text or "").replace("\r", " ").split())
        if text and (not values or values[-1] != text):
            values.append(text)
    return values


def _enbx_text(archive: zipfile.ZipFile) -> tuple[str, int]:
    names = [name for name in archive.namelist() if name.lower().endswith(".xml")]
    slides = sorted(
        (name for name in names if Path(name).stem.startswith("Slide")),
        key=_slide_key,
    )
    blocks: list[str] = []
    for name in slides:
        info = archive.getinfo(name)
        if info.file_size > MAX_XML_BYTES:
            continue
        blocks.extend(_slide_texts(archive.read(name)))
    return "\n\n".join(blocks), len(slides)


def _write_images(archive: zipfile.ZipFile, root: Path) -> list[str]:
    outputs = (root / "outputs" / "enbx").resolve()
    outputs.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    names = [name for name in archive.namelist() if Path(name).suffix.lower() in IMAGE_SUFFIXES]
    for name in sorted(names):
        if len(written) >= MAX_IMAGES or not _safe_entry(name):
            continue
        info = archive.getinfo(name)
        if info.file_size > MAX_IMAGE_BYTES:
            continue
        suffix = Path(name).suffix.lower()
        digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:12]
        target = outputs / f"{digest}{suffix}"
        try:
            target.relative_to(outputs)
        except ValueError:
            continue
        target.write_bytes(archive.read(name))
        written.append(str(target))
    return written


def _read_enbx(data: bytes, root: Path) -> tuple[str, dict[str, Any]]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError(f"不是有效的 .enbx 包：{exc}") from exc
    with archive:
        if archive.testzip() is not None:
            raise ValueError(".enbx 包内文件校验失败")
        text, slide_count = _enbx_text(archive)
        images = _write_images(archive, root)
    return text, {
        "format": "enbx",
        "slides": slide_count,
        "images": images,
        "image_count": len(images),
    }


def _require_root(context: Any) -> Path:
    services = getattr(context, "services", {}) or {}
    paths = services.get("paths")
    if paths is None:
        raise RuntimeError("文档加载节点缺少数据目录服务")
    return Path(paths.root)


def _limit_chars(text: str, metadata: dict[str, Any], params: dict[str, Any]) -> str:
    limit = max(0, min(2_000_000, int(params.get("max_chars") or 0)))
    if limit and len(text) > limit:
        metadata["truncated"] = True
        return text[:limit]
    return text


@register
class DocumentLoaderNode(BaseNode):
    type_name = "document_loader"
    display_name = "文档加载"
    description = "读取 UTF-8 文本/JSON/Markdown 或 .enbx 课件包（文本+图片），输出标准文档对象；损坏的包降级为空文本并记录错误。"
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
        PortSpec("images", "array", "课件图片"),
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
        root = _require_root(context)
        text, images, metadata = self._load_inputs(source, root, context)
        text = _limit_chars(text, metadata, self.params)
        document = {"text": text, "metadata": metadata}
        context.log("", f"加载文档 {len(text)} 字符，图片 {len(images)} 张", "info")
        return {
            "documents": [document],
            "count": 1,
            "text": text,
            "metadata": metadata,
            "images": images,
        }

    def _load_inputs(
        self, source: str, root: Path, context: Any
    ) -> tuple[str, list[str], dict[str, Any]]:
        if str(self.params.get("text") or "").strip():
            data = source.encode("utf-8")
            return source, [], {"source": "params", "bytes": len(data)}
        limit = MAX_ENBX_BYTES if str(source).lower().endswith(".enbx") else 2 * 1024 * 1024
        data, metadata = _load_file(source, root, max_bytes=limit)
        text, images = self._read_source(source, data, root, metadata, context)
        return text, images, metadata

    @staticmethod
    def _read_source(
        source: str,
        data: bytes,
        root: Path,
        metadata: dict[str, Any],
        context: Any,
    ) -> tuple[str, list[str]]:
        if not str(source).lower().endswith(".enbx"):
            return _decode(data), []
        try:
            text, extra = _read_enbx(data, root)
        except (ValueError, OSError, zipfile.BadZipFile) as exc:
            metadata["enbx_error"] = f"{type(exc).__name__}: {exc}"
            context.log("", f".enbx 解析失败，已降级为空文本：{exc}", "warning")
            return "", []
        metadata.update(extra)
        return text, list(extra.get("images") or [])
