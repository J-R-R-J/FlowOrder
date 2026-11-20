"""Agent 可调用的技能说明：读取内置节点随附的 guide.md。"""

from __future__ import annotations

import re
from pathlib import Path

from ..config import builtin_nodes_dir
from ..safe_path import SafePathError, read_bytes
from .policy import ToolDenied

_NAME = re.compile(r"^[a-z0-9_]{1,64}$")
MAX_GUIDE_BYTES = 64 * 1024


def list_skills() -> list[str]:
    root = Path(builtin_nodes_dir())
    if not root.is_dir():
        return []
    return sorted(
        item.name
        for item in root.iterdir()
        if item.is_dir() and (item / "guide.md").is_file()
    )


def read_skill(name: str) -> dict[str, object]:
    text = str(name or "").strip().lower()
    if not _NAME.match(text):
        raise ToolDenied("技能名只能包含小写字母、数字、下划线")
    root = Path(builtin_nodes_dir())
    target = root / text / "guide.md"
    if not target.is_file():
        raise ToolDenied(f"没有该技能说明：{text}")
    try:
        raw = read_bytes(target, root=root, max_bytes=MAX_GUIDE_BYTES)
    except SafePathError as exc:
        raise ToolDenied(str(exc)) from exc
    return {"name": text, "guide": raw.decode("utf-8", errors="replace"), "bytes": len(raw)}
