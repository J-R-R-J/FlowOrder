"""工具策略：allowlist、工作区边界与资源上限。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

READ_TOOLS = frozenset({"read_file", "glob", "grep"})
WRITE_TOOLS = frozenset({"write_file", "edit_file"})
COMMAND_TOOLS = frozenset({"run_command"})
ALL_TOOLS = READ_TOOLS | WRITE_TOOLS | COMMAND_TOOLS | {"skill", "subagent", "workflow"}


class ToolDenied(RuntimeError):
    """工具调用被后端策略拒绝。"""


@dataclass(frozen=True)
class ToolPolicy:
    workspace_root: Path
    allowed: frozenset[str] = READ_TOOLS
    allowed_commands: frozenset[str] = frozenset()
    max_read_bytes: int = 2 * 1024 * 1024
    max_results: int = 200
    max_depth: int = 8
    max_command_seconds: float = 30.0
    extra: dict[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "workspace_root", Path(self.workspace_root).resolve())

    def require(self, tool: str) -> None:
        if tool not in ALL_TOOLS:
            raise ToolDenied(f"未知工具：{tool}")
        if tool not in self.allowed:
            raise ToolDenied(f"工具未授权：{tool}")

    def resolve(self, raw_path: str, *, must_exist: bool = False) -> Path:
        text = str(raw_path or "").strip()
        if not text or "\x00" in text:
            raise ToolDenied("路径为空或包含非法字符")
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            candidate = self.workspace_root / candidate
        try:
            resolved = candidate.resolve()
            resolved.relative_to(self.workspace_root)
        except (OSError, ValueError) as exc:
            raise ToolDenied("路径越出工作区") from exc
        if must_exist and not resolved.is_file():
            raise ToolDenied(f"文件不存在：{text}")
        return resolved

    def command_allowed(self, executable: str) -> bool:
        try:
            resolved = str(Path(executable).resolve()).lower()
        except OSError:
            return False
        return any(
            os.path.normcase(os.path.abspath(item)).lower() == resolved
            for item in self.allowed_commands
        )
