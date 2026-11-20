"""只读文件工具：read_file / glob / grep。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable

from ..safe_path import SafePathError, read_bytes
from .policy import ToolDenied, ToolPolicy

SKIP_DIRS = frozenset(
    {".git", ".svn", ".hg", "node_modules", "__pycache__", "dist", "build", ".venv", "venv"}
)
SENSITIVE_NAMES = frozenset(
    {".env", ".env.local", "id_rsa", "id_ed25519", "secrets.json", "credentials.json"}
)
SENSITIVE_SUFFIXES = frozenset({".pem", ".key", ".pfx", ".p12"})
MAX_PATTERN_CHARS = 200


def _is_sensitive(path: Path) -> bool:
    return path.name.lower() in SENSITIVE_NAMES or path.suffix.lower() in SENSITIVE_SUFFIXES


def _relative(policy: ToolPolicy, path: Path) -> str:
    return path.relative_to(policy.workspace_root).as_posix()


def _iter_files(policy: ToolPolicy, pattern: str = "**/*") -> Iterable[Path]:
    if Path(pattern).is_absolute() or ".." in Path(pattern).parts:
        raise ToolDenied("glob 模式不允许绝对路径或 ..")
    root = policy.workspace_root
    for path in root.glob(pattern):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            relative = path.relative_to(root)
        except ValueError:
            continue
        if any(part in SKIP_DIRS for part in relative.parts):
            continue
        if len(relative.parts) > policy.max_depth or _is_sensitive(path):
            continue
        yield path


def read_file(policy: ToolPolicy, path: str, *, max_bytes: int | None = None) -> dict[str, Any]:
    policy.require("read_file")
    target = policy.resolve(path, must_exist=True)
    if _is_sensitive(target):
        raise ToolDenied("拒绝读取敏感文件")
    limit = min(max_bytes or policy.max_read_bytes, policy.max_read_bytes)
    try:
        raw = read_bytes(target, root=policy.workspace_root, max_bytes=limit)
    except SafePathError as exc:
        raise ToolDenied(str(exc)) from exc
    return {
        "path": _relative(policy, target),
        "text": raw.decode("utf-8", errors="replace"),
        "bytes": len(raw),
        "truncated": False,
    }


def glob_files(
    policy: ToolPolicy, pattern: str = "**/*", *, max_results: int | None = None
) -> dict[str, Any]:
    policy.require("glob")
    cap = min(max_results or policy.max_results, policy.max_results)
    matches = []
    for path in _iter_files(policy, pattern):
        matches.append(_relative(policy, path))
        if len(matches) >= cap:
            break
    return {"pattern": pattern, "paths": matches, "count": len(matches), "truncated": len(matches) >= cap}


def grep_files(
    policy: ToolPolicy,
    pattern: str,
    *,
    glob: str = "**/*",
    case_sensitive: bool = False,
    max_results: int | None = None,
) -> dict[str, Any]:
    policy.require("grep")
    if len(pattern) > MAX_PATTERN_CHARS:
        raise ToolDenied("正则表达式过长")
    try:
        regex = re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)
    except re.error as exc:
        raise ToolDenied(f"正则表达式不合法：{exc}") from exc
    cap = min(max_results or policy.max_results, policy.max_results)
    matches: list[dict[str, Any]] = []
    for path in _iter_files(policy, glob):
        try:
            raw = read_bytes(path, root=policy.workspace_root, max_bytes=policy.max_read_bytes)
        except SafePathError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        text = raw.decode("utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
            if regex.search(line):
                matches.append(
                    {"path": _relative(policy, path), "line": number, "text": line[:500]}
                )
                if len(matches) >= cap:
                    return {
                        "pattern": pattern,
                        "matches": matches,
                        "count": len(matches),
                        "truncated": True,
                    }
    return {"pattern": pattern, "matches": matches, "count": len(matches), "truncated": False}
