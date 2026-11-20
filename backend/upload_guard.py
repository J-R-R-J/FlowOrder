"""上传文件类型/配额护栏：Magic Number 嗅探、可执行文件拦截、重命名隔离。

扩展名与真实内容不一致时直接拒绝（防 evil.php.jpg）；可执行格式（PE/ELF）
无论扩展名一律拒绝；未知二进制重命名为 .bin，避免被默认程序当脚本执行。
"""

from __future__ import annotations

import mimetypes
import uuid
from pathlib import Path

BLOCKED_SUFFIXES = frozenset(
    {
        ".bat",
        ".cmd",
        ".ps1",
        ".psl",
        ".vbs",
        ".vbe",
        ".js",
        ".jse",
        ".wsf",
        ".wsh",
        ".scr",
        ".exe",
        ".dll",
        ".com",
        ".pif",
        ".msi",
        ".msp",
        ".lnk",
        ".hta",
        ".cpl",
        ".jar",
        ".reg",
        ".scf",
        ".url",
    }
)

TEXT_SUFFIXES = frozenset(
    {
        ".txt",
        ".md",
        ".csv",
        ".tsv",
        ".log",
        ".json",
        ".yaml",
        ".yml",
        ".xml",
        ".html",
        ".css",
        ".py",
        ".ini",
        ".toml",
        ".sql",
        ".svg",
    }
)

# (magic, kind, allowed suffix set)
_MAGIC: tuple[tuple[bytes, str, frozenset[str]], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png", frozenset({".png"})),
    (b"\xff\xd8\xff", "image/jpeg", frozenset({".jpg", ".jpeg"})),
    (b"GIF87a", "image/gif", frozenset({".gif"})),
    (b"GIF89a", "image/gif", frozenset({".gif"})),
    (b"%PDF", "application/pdf", frozenset({".pdf"})),
    (
        b"PK\x03\x04",
        "application/zip",
        frozenset({".zip", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"}),
    ),
    (b"7z\xbc\xaf\x27\x1c", "application/x-7z-compressed", frozenset({".7z"})),
    (b"Rar!\x1a\x07", "application/vnd.rar", frozenset({".rar"})),
    (b"\x1f\x8b", "application/gzip", frozenset({".gz", ".tgz"})),
    (b"\xd0\xcf\x11\xe0", "application/msword", frozenset({".doc", ".xls", ".ppt", ".msg"})),
    (b"SQLite format 3\x00", "application/vnd.sqlite3", frozenset({".db", ".sqlite", ".sqlite3"})),
    (b"RIFF", "application/octet-stream", frozenset({".wav", ".avi", ".webp"})),
    (b"OggS", "audio/ogg", frozenset({".ogg", ".opus"})),
    (b"ID3", "audio/mpeg", frozenset({".mp3"})),
    (b"\xff\xfb", "audio/mpeg", frozenset({".mp3"})),
)


class UploadError(ValueError):
    pass


def detect(raw: bytes) -> tuple[str, frozenset[str]] | None:
    for magic, mime, suffixes in _MAGIC:
        if raw.startswith(magic):
            return mime, suffixes
    if raw.startswith(b"#!"):
        return "text/x-script", frozenset({".sh", ".py", ".ps1"})
    return None


def _extension(filename: str) -> str:
    return Path(str(filename or "")).suffix.lower()


def _looks_text(raw: bytes) -> bool:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return "\x00" not in text


def validate_upload(
    raw: bytes,
    filename: str,
    *,
    existing_bytes: int = 0,
    quota_bytes: int | None = None,
) -> tuple[str, str]:
    """返回 (stored_name, mime)；不合法抛 UploadError。"""
    if raw.startswith(b"MZ") or raw.startswith(b"\x7fELF"):
        raise UploadError("拒绝上传可执行文件（PE/ELF）")
    suffix = _extension(filename)
    if suffix in BLOCKED_SUFFIXES:
        raise UploadError(f"拒绝上传可执行/脚本扩展名：{suffix}")
    if quota_bytes is not None and existing_bytes + len(raw) > quota_bytes:
        raise UploadError("上传目录总配额已满，请先清理旧文件")

    detected = detect(raw)
    if detected is not None:
        mime, allowed = detected
        if suffix and suffix not in allowed:
            raise UploadError(f"文件内容与扩展名不一致：{suffix} ≠ {mime}")
        if not suffix:
            suffix = next(iter(allowed))
    elif suffix not in TEXT_SUFFIXES:
        if _looks_text(raw):
            mime = "text/plain"
        else:
            mime = "application/octet-stream"
            suffix = ".bin"
    else:
        mime = mimetypes.guess_type(filename)[0] or "text/plain"

    if suffix in BLOCKED_SUFFIXES:
        raise UploadError(f"拒绝保存为可执行扩展名：{suffix}")
    stored = f"{uuid.uuid4().hex}{suffix[:20]}"
    return stored, mime


def upload_quota_bytes(config: object) -> int:
    storage = getattr(config, "storage", None)
    return int(getattr(storage, "max_uploads_mb", 500)) * 1024 * 1024
