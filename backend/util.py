"""小工具：原子写入、JSON 安全化、ID 生成。

这些函数刻意保持无状态，方便被路由、执行器和测试复用。
"""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")


def now_iso() -> str:
    """本地时区的 ISO 时间，精确到秒。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_id(prefix: str = "") -> str:
    raw = uuid.uuid4().hex[:12]
    return f"{prefix}{raw}" if prefix else raw


def is_valid_id(value: str) -> bool:
    return isinstance(value, str) and bool(_ID_RE.match(value))


def make_template_id(name: str) -> str:
    """从名称生成稳定、可做文件名的 ID；中文名回退到随机 ID。"""
    slug = _SLUG_RE.sub("-", (name or "").strip()).strip("-_").lower()[:40]
    return slug or f"tpl-{uuid.uuid4().hex[:8]}"


def atomic_write_text(path: str | Path, text: str) -> None:
    """写临时文件再 os.replace，避免半截文件。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(
        f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def atomic_write_json(path: str | Path, data: Any) -> None:
    atomic_write_text(
        path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    )


def read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def truncate_text(value: str, limit: int = 4000) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + f"\n…（已截断，共 {len(value)} 字符）"


def json_safe(
    value: Any,
    *,
    max_str: int = 4000,
    max_items: int = 50,
    max_depth: int = 8,
    _depth: int = 0,
) -> Any:
    """把任意返回值转换成可广播、可落盘的结构，并限制体积。

    执行器用它给节点输出“减速”，避免一个大响应把 WebSocket、
    内存和前端日志同时撑爆。
    """
    if _depth > max_depth:
        return "…（层级过深，已省略）"
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return str(value)
        return value
    if isinstance(value, str):
        return truncate_text(value, max_str)
    if isinstance(value, bytes):
        return truncate_text(value.decode("utf-8", errors="replace"), max_str)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= max_items:
                out["…"] = f"（其余 {len(value) - max_items} 个键已省略）"
                break
            out[str(key)] = json_safe(
                item,
                max_str=max_str,
                max_items=max_items,
                max_depth=max_depth,
                _depth=_depth + 1,
            )
        return out
    if isinstance(value, (list, tuple, set, frozenset)):
        items = list(value)
        out_list = [
            json_safe(
                item,
                max_str=max_str,
                max_items=max_items,
                max_depth=max_depth,
                _depth=_depth + 1,
            )
            for item in items[:max_items]
        ]
        if len(items) > max_items:
            out_list.append(f"…（其余 {len(items) - max_items} 项已省略）")
        return out_list
    try:
        return truncate_text(repr(value), max_str)
    except Exception:  # pragma: no cover - 极端对象
        return "<unserializable>"
