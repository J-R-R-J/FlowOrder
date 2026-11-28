"""权限等级 × 审批方式：工具调用的二维判定矩阵。

只做纯函数判定，不持有状态：输入是工具名、参数与当前安全设置，
输出是 ``Decision``（allow / ask / deny）。真正的审批与豁免状态由
``backend.tools.security`` 管理。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterable

from .policy import COMMAND_TOOLS, READ_TOOLS, WRITE_TOOLS


class PermissionLevel(str, Enum):
    READ_ONLY = "read_only"
    SCOPED_WRITE = "scoped_write"
    FULL = "full"


class ApprovalMode(str, Enum):
    HUMAN = "human"
    AUTO_AI = "auto_ai"


class Risk(str, Enum):
    LOW = "low"
    WRITE = "write"
    HIGH = "high"


@dataclass(frozen=True)
class Decision:
    action: str  # allow | ask | deny
    risk: Risk
    reason: str
    dangerous: tuple[str, ...] = ()
    auto_allowed: bool = False

    @property
    def needs_approval(self) -> bool:
        return self.action == "ask"


_DANGEROUS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("递归删除", re.compile(r"(?i)(\brmdir\b|\brd\b|\bdel\b|\berase\b).*(/s|/q|\*)")),
    ("删除文件", re.compile(r"(?i)(^|[\s/\\])(del|erase|rm|unlink|remove-item)\b")),
    ("格式化磁盘", re.compile(r"(?i)\bformat\b.*[a-z]:")),
    ("分区操作", re.compile(r"(?i)\b(diskpart|diskpart\.exe|mkfs|fdisk)\b")),
    ("注册表删除", re.compile(r"(?i)\breg(\.exe)?\s+delete\b")),
    ("结束进程", re.compile(r"(?i)\b(taskkill|tskill|pkill|killall|stop-process)\b")),
    ("服务/系统停止", re.compile(r"(?i)\b(net\s+stop|sc\s+stop|shutdown|reboot)\b")),
    ("PowerShell 编码命令", re.compile(r"(?i)(-enc|-encodedcommand|frombase64string)")),
    ("下载并执行", re.compile(r"(?i)(curl|wget|invoke-webrequest|iwr).*(\||-o|outfile)")),
    ("权限提升", re.compile(r"(?i)\b(runas|takeown|icacls|set-executionpolicy)\b")),
)


def danger_reasons(*parts: str) -> tuple[str, ...]:
    """返回命中的高危特征标签；空元组表示未命中。"""
    text = " ".join(str(part) for part in parts if part)
    hits: list[str] = []
    for label, pattern in _DANGEROUS:
        if pattern.search(text):
            hits.append(label)
    return tuple(dict.fromkeys(hits))


def command_text(executable: str, arguments: Iterable[Any]) -> str:
    return " ".join([str(executable or ""), *(str(item) for item in arguments)])


def _under(path: Path, roots: Iterable[Path]) -> bool:
    for root in roots:
        try:
            path.relative_to(root)
        except ValueError:
            continue
        return True
    return False


def _deny(reason: str) -> Decision:
    return Decision("deny", Risk.HIGH, reason)


def _read_decision() -> Decision:
    return Decision("allow", Risk.LOW, "只读工具")


def _write_decision(
    args: dict[str, Any],
    level: PermissionLevel,
    allowed_dirs: tuple[Path, ...],
    resolve: Callable[[str], Path] | None,
) -> Decision:
    if level is PermissionLevel.READ_ONLY:
        return _deny("只读权限不允许写入；请在「审批」页申请越权或切换权限等级")
    if level is PermissionLevel.FULL:
        return Decision("allow", Risk.WRITE, "完全权限允许写入")
    raw = str(args.get("path") or "")
    if resolve is None:
        return _deny("未初始化工作区，无法判断可写目录")
    try:
        target = resolve(raw)
    except Exception:  # noqa: BLE001 - 由策略层统一转成拒绝原因
        return _deny("路径无法解析或越出工作区")
    if not allowed_dirs:
        return _deny("指定目录修改权限尚未配置可写目录")
    if not _under(target, allowed_dirs):
        return _deny(f"目标不在可写目录内：{target}")
    return Decision("allow", Risk.WRITE, "目标位于可写目录")


def _command_decision(
    executable: str, arguments: Iterable[Any], mode: ApprovalMode
) -> Decision:
    text = command_text(executable, arguments)
    dangerous = danger_reasons(text)
    if not text.strip():
        return _deny("命令为空")
    if dangerous:
        return Decision(
            "ask",
            Risk.HIGH,
            "高危命令必须人工审批：" + "、".join(dangerous),
            dangerous=dangerous,
            auto_allowed=False,
        )
    return Decision(
        "ask",
        Risk.HIGH,
        "命令执行需要审批",
        auto_allowed=mode is ApprovalMode.AUTO_AI,
    )


def evaluate(
    tool: str,
    args: dict[str, Any],
    *,
    level: PermissionLevel,
    mode: ApprovalMode,
    allowed_dirs: Iterable[Path] = (),
    resolve: Callable[[str], Path] | None = None,
) -> Decision:
    """按权限等级与审批方式判定一次工具调用。"""
    name = str(tool or "")
    if name in READ_TOOLS or name in {"skill", "subagent"}:
        return _read_decision()
    if name in WRITE_TOOLS:
        return _write_decision(args, level, tuple(Path(item) for item in allowed_dirs), resolve)
    if name in COMMAND_TOOLS:
        return _command_decision(
            str(args.get("executable") or ""), args.get("arguments") or [], mode
        )
    if name == "workflow":
        return Decision(
            "ask",
            Risk.HIGH,
            "运行已保存子流程需要审批",
            auto_allowed=mode is ApprovalMode.AUTO_AI,
        )
    if name == "delete":
        return _deny("删除操作不在当前工具集内")
    return _deny(f"未知工具：{name}")


def parse_level(value: Any) -> PermissionLevel:
    try:
        return PermissionLevel(str(value))
    except ValueError as exc:
        raise ValueError(f"未知权限等级：{value}") from exc


def parse_mode(value: Any) -> ApprovalMode:
    try:
        return ApprovalMode(str(value))
    except ValueError as exc:
        raise ValueError(f"未知审批方式：{value}") from exc


def permission_payload(level: PermissionLevel, mode: ApprovalMode) -> dict[str, Any]:
    """给前端渲染二维矩阵用的静态说明。"""
    return {
        "levels": [
            {"value": PermissionLevel.READ_ONLY.value, "label": "只读", "detail": "只能读取工作区文件"},
            {"value": PermissionLevel.SCOPED_WRITE.value, "label": "指定目录修改", "detail": "仅允许写入白名单目录"},
            {"value": PermissionLevel.FULL.value, "label": "完全权限", "detail": "允许写入工作区任意位置"},
        ],
        "modes": [
            {"value": ApprovalMode.HUMAN.value, "label": "人工审批", "detail": "每次高危操作都在审批页等待人工确认"},
            {"value": ApprovalMode.AUTO_AI.value, "label": "自动 AI 审批", "detail": "用已保存的 DeepSeek Key 预审；高危命令仍走人工"},
        ],
        "current": {"level": level.value, "mode": mode.value},
    }
