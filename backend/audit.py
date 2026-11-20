"""高危操作审计：追加式 JSONL + 哈希链 + 脱敏。

审计不是"不可篡改"的银弹，但哈希链能让删除/改写中间记录可被发现；
每条记录写前脱敏（Key/Token/password 与 sk- 形式的值），并限制长度，
避免日志本身成为泄露源或被大对象撑爆。
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any

from .config import AppPaths
from .util import now_iso

AUDIT_NAME = "audit.jsonl"
MAX_DETAIL_CHARS = 2000
MAX_FILE_BYTES = 20 * 1024 * 1024
_SECRET_KEY_HINTS = ("key", "token", "secret", "password", "authorization", "cookie")
_LOCK = threading.RLock()
_LAST_HASH: dict[str, str] = {}


def _redact_text(value: str) -> str:
    text = str(value)
    if text.startswith("sk-") and len(text) > 8:
        return "sk-***"
    return text[:500]


def redact(value: Any, depth: int = 0) -> Any:
    if depth > 6:
        return "…"
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if any(hint in name.lower() for hint in _SECRET_KEY_HINTS):
                result[name] = "***"
            else:
                result[name] = redact(item, depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [redact(item, depth + 1) for item in value[:100]]
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _redact_text(str(value))


def _audit_path(paths: AppPaths) -> Path:
    folder = Path(paths.root) / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / AUDIT_NAME


def _last_hash(path: Path) -> str:
    key = str(path)
    if key in _LAST_HASH:
        return _LAST_HASH[key]
    last = ""
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 8192))
            chunk = handle.read().decode("utf-8", errors="replace")
        for line in reversed(chunk.splitlines()):
            try:
                last = str(json.loads(line).get("hash") or "")
                if last:
                    break
            except ValueError:
                continue
    except OSError:
        last = ""
    _LAST_HASH[key] = last
    return last


def _rotate(path: Path) -> None:
    try:
        if path.stat().st_size < MAX_FILE_BYTES:
            return
        backup = path.with_name("audit.1.jsonl")
        if backup.exists():
            backup.unlink()
        path.rename(backup)
        _LAST_HASH.pop(str(path), None)
    except OSError:
        pass


def record(
    paths: AppPaths,
    event: str,
    *,
    action: str = "",
    target: str = "",
    outcome: str = "ok",
    detail: dict[str, Any] | None = None,
    actor: str = "local",
) -> dict[str, Any] | None:
    """写一条审计；失败时返回 None，绝不打断业务操作。"""
    path = _audit_path(paths)
    with _LOCK:
        try:
            _rotate(path)
            prev = _last_hash(path)
            body = {
                "ts": now_iso(),
                "event": str(event)[:120],
                "action": str(action)[:120],
                "target": redact(str(target))[:500],
                "outcome": str(outcome)[:40],
                "actor": str(actor)[:60],
                "detail": redact(detail or {}),
                "prev": prev,
            }
            canonical = json.dumps(body, ensure_ascii=False, sort_keys=True)
            body["hash"] = hashlib.sha256((prev + canonical).encode("utf-8")).hexdigest()
            line = json.dumps(body, ensure_ascii=False, sort_keys=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line[:MAX_DETAIL_CHARS + 1000] + "\n")
            _LAST_HASH[str(path)] = body["hash"]
            return body
        except OSError:
            return None


def audit_context(context: Any, event: str, **kwargs: Any) -> dict[str, Any] | None:
    """从节点 context 取数据目录并写审计；缺失服务时静默跳过。"""
    services = getattr(context, "services", {}) or {}
    paths = services.get("paths")
    if paths is None:
        return None
    return record(paths, event, **kwargs)


def read_audit(paths: AppPaths, limit: int = 200) -> list[dict[str, Any]]:
    path = _audit_path(paths)
    if not path.exists():
        return []
    limit = max(1, min(int(limit), 1000))
    lines: list[str] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                lines.append(line)
                if len(lines) > limit * 4:
                    lines = lines[-limit * 4 :]
    except OSError:
        return []
    events: list[dict[str, Any]] = []
    for line in reversed(lines):
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            events.append(item)
        if len(events) >= limit:
            break
    return events


def verify_chain(paths: AppPaths) -> bool:
    """校验从文件开头到结尾的哈希链。"""
    path = _audit_path(paths)
    if not path.exists():
        return True
    prev = ""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except ValueError:
                    return False
                actual = str(item.pop("hash", ""))
                if item.get("prev", "") != prev:
                    return False
                expected = hashlib.sha256(
                    (prev + json.dumps(item, ensure_ascii=False, sort_keys=True)).encode()
                ).hexdigest()
                if actual != expected:
                    return False
                prev = actual
        return True
    except OSError:
        return False


def audit_path(paths: AppPaths) -> Path:
    return _audit_path(paths)


__all__ = [
    "AUDIT_NAME",
    "audit_context",
    "audit_path",
    "read_audit",
    "record",
    "redact",
    "verify_chain",
]
