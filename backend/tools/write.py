"""写入/编辑工具：显式授权 + 大小/扩展名/路径约束。"""

from __future__ import annotations

from pathlib import Path

from ..safe_path import SafePathError, read_bytes, write_bytes
from ..upload_guard import BLOCKED_SUFFIXES
from .policy import ToolDenied, ToolPolicy

MAX_WRITE_BYTES = 1024 * 1024
MAX_EDIT_OLD = 200_000


def _check_target(policy: ToolPolicy, path: str) -> Path:
    target = policy.resolve(path)
    if target.suffix.lower() in BLOCKED_SUFFIXES:
        raise ToolDenied(f"拒绝写入可执行/脚本扩展名：{target.suffix}")
    if target == policy.workspace_root:
        raise ToolDenied("目标不能是工作区根目录")
    return target


def write_file(
    policy: ToolPolicy,
    path: str,
    content: str,
    *,
    max_bytes: int = MAX_WRITE_BYTES,
) -> dict[str, object]:
    policy.require("write_file")
    if not isinstance(content, str):
        raise ToolDenied("写入内容必须是字符串")
    data = content.encode("utf-8")
    limit = min(max_bytes, MAX_WRITE_BYTES)
    if len(data) > limit:
        raise ToolDenied(f"写入内容超过 {limit} 字节上限")
    target = _check_target(policy, path)
    try:
        write_bytes(target, data, root=policy.workspace_root)
    except SafePathError as exc:
        raise ToolDenied(str(exc)) from exc
    return {
        "path": target.relative_to(policy.workspace_root).as_posix(),
        "bytes": len(data),
        "created": True,
    }


def edit_file(
    policy: ToolPolicy,
    path: str,
    old_text: str,
    new_text: str,
) -> dict[str, object]:
    policy.require("edit_file")
    if not old_text or len(old_text) > MAX_EDIT_OLD:
        raise ToolDenied("待替换文本为空或过长")
    if len(new_text) > MAX_WRITE_BYTES:
        raise ToolDenied("替换文本超过 1MB 上限")
    target = _check_target(policy, path)
    try:
        raw = read_bytes(target, root=policy.workspace_root, max_bytes=MAX_WRITE_BYTES)
    except SafePathError as exc:
        raise ToolDenied(str(exc)) from exc
    text = raw.decode("utf-8", errors="replace")
    count = text.count(old_text)
    if count != 1:
        raise ToolDenied(f"待替换文本必须唯一出现，当前出现 {count} 次")
    updated = text.replace(old_text, new_text, 1)
    data = updated.encode("utf-8")
    if len(data) > MAX_WRITE_BYTES:
        raise ToolDenied("编辑后文件超过 1MB 上限")
    try:
        write_bytes(target, data, root=policy.workspace_root)
    except SafePathError as exc:
        raise ToolDenied(str(exc)) from exc
    return {
        "path": target.relative_to(policy.workspace_root).as_posix(),
        "bytes": len(data),
        "replacements": 1,
    }
