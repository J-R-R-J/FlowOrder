"""上传/输出文件的落盘与安全路径解析。

所有相对路径都相对数据目录；下载接口只允许访问 uploads / outputs，
避免把任意本地文件通过回环 HTTP 暴露出去。
"""

from __future__ import annotations

import base64
import binascii
import mimetypes
import os
import re
from pathlib import Path
from typing import Any

from .config import AppConfig, AppPaths
from .safe_path import write_bytes
from .upload_guard import UploadError, upload_quota_bytes, validate_upload

SAFE_NAME = re.compile(r"[^A-Za-z0-9._\-\u4e00-\u9fff（）()\[\] ]+")
DOWNLOAD_ROOTS = ("uploads", "outputs")


class FileError(ValueError):
    pass


def _safe_name(filename: str) -> str:
    raw = Path(str(filename or "file")).name
    cleaned = SAFE_NAME.sub("_", raw).strip(" .")
    if not cleaned:
        cleaned = "file"
    if len(cleaned) > 120:
        stem, suffix = os.path.splitext(cleaned)
        cleaned = stem[:100] + suffix[:20]
    return cleaned


def ensure_dirs(paths: AppPaths) -> None:
    (paths.root / "uploads").mkdir(parents=True, exist_ok=True)
    (paths.root / "outputs").mkdir(parents=True, exist_ok=True)
    (paths.root / "tmp").mkdir(parents=True, exist_ok=True)


def save_upload(
    paths: AppPaths,
    config: AppConfig,
    filename: str,
    data_base64: str,
) -> dict[str, Any]:
    ensure_dirs(paths)
    if not isinstance(data_base64, str) or not data_base64:
        raise FileError("文件内容为空")
    if len(data_base64) > int(config.storage.max_upload_mb * 1024 * 1024 * 1.4):
        raise FileError(f"文件超过 {config.storage.max_upload_mb} MB 上限")
    try:
        raw = base64.b64decode(data_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise FileError("文件内容不是合法的 base64") from exc
    if len(raw) > config.storage.max_upload_mb * 1024 * 1024:
        raise FileError(f"文件超过 {config.storage.max_upload_mb} MB 上限")
    existing = sum(
        item.stat().st_size
        for item in (paths.root / "uploads").glob("*")
        if item.is_file()
    )
    name = _safe_name(filename)
    try:
        stored_name, mime = validate_upload(
            raw,
            name,
            existing_bytes=existing,
            quota_bytes=upload_quota_bytes(config),
        )
    except UploadError as exc:
        raise FileError(str(exc)) from exc
    target = paths.root / "uploads" / stored_name
    write_bytes(target, raw, root=paths.root)
    return {
        "name": name,
        "stored_name": stored_name,
        "path": f"uploads/{target.name}",
        "absolute_path": str(target),
        "size": len(raw),
        "mime": mime,
    }


def resolve_under(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise FileError("路径越界，拒绝访问") from exc
    return candidate


def resolve_input(paths: AppPaths, raw_path: str) -> Path:
    text = str(raw_path or "").strip()
    if not text:
        raise FileError("请填写文件路径")
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = paths.root / candidate
    candidate = candidate.resolve()
    if not candidate.exists():
        raise FileError(f"文件不存在：{candidate}")
    if not candidate.is_file():
        raise FileError(f"不是文件：{candidate}")
    return candidate


def resolve_output(paths: AppPaths, raw_path: str) -> Path:
    text = str(raw_path or "").strip()
    if not text:
        raise FileError("请填写输出路径")
    candidate = Path(text).expanduser()
    if candidate.is_absolute():
        target = candidate.resolve()
    else:
        ensure_dirs(paths)
        target = resolve_under(paths.root / "outputs", text)
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def download_target(paths: AppPaths, raw_path: str) -> Path:
    text = str(raw_path or "").strip().replace("\\", "/")
    parts = [part for part in text.split("/") if part and part not in {".", ".."}]
    if not parts or parts[0] not in DOWNLOAD_ROOTS:
        raise FileError("只允许下载 uploads 或 outputs 下的文件")
    candidate = (paths.root / Path(*parts)).resolve()
    try:
        candidate.relative_to((paths.root / parts[0]).resolve())
    except ValueError as exc:
        raise FileError("路径越界，拒绝下载") from exc
    if not candidate.exists() or not candidate.is_file():
        raise FileError("文件不存在")
    return candidate


def recent_files(paths: AppPaths, limit: int = 30) -> list[dict[str, Any]]:
    ensure_dirs(paths)
    items: list[dict[str, Any]] = []
    for folder in DOWNLOAD_ROOTS:
        root = paths.root / folder
        for path in root.glob("*"):
            if not path.is_file() or path.name.startswith("."):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            items.append(
                {
                    "name": path.name,
                    "path": f"{folder}/{path.name}",
                    "folder": folder,
                    "size": stat.st_size,
                    "mtime": stat.st_mtime,
                    "mime": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                }
            )
    items.sort(key=lambda item: item["mtime"], reverse=True)
    return items[:limit]
