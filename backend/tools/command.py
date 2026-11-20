"""受限命令执行器：绝对路径白名单 + 一次性审批 + Job 沙箱。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from ..sandbox import SandboxLimits, run_sandboxed
from .approval import ApprovalGate
from .policy import ToolDenied, ToolPolicy

MAX_ARGS = 64
MAX_ARG_CHARS = 4096
MAX_STDIN_BYTES = 64 * 1024


def run_command(
    policy: ToolPolicy,
    executable: str,
    arguments: Sequence[str] = (),
    *,
    approval: ApprovalGate,
    approval_id: str,
    timeout: float | None = None,
    stdin_text: str = "",
) -> dict[str, Any]:
    policy.require("run_command")
    exe = Path(str(executable or ""))
    if not exe.is_absolute():
        raise ToolDenied("命令必须是绝对路径")
    if not policy.command_allowed(str(exe)):
        raise ToolDenied(f"可执行文件不在白名单：{exe}")
    args = [str(item) for item in arguments]
    if len(args) > MAX_ARGS or any(len(item) > MAX_ARG_CHARS for item in args):
        raise ToolDenied("命令参数过多或过长")
    if len(stdin_text.encode("utf-8")) > MAX_STDIN_BYTES:
        raise ToolDenied("命令输入超过 64KB 上限")
    if not approval.consume(approval_id, tool="run_command"):
        raise ToolDenied("缺少有效的 run_command 审批")

    seconds = float(timeout or policy.max_command_seconds)
    seconds = max(1.0, min(seconds, policy.max_command_seconds))
    result = run_sandboxed(
        [str(exe), *args],
        cwd=policy.workspace_root,
        timeout=seconds,
        stdin_text=stdin_text,
        limits=SandboxLimits(
            max_memory_mb=512,
            max_processes=8,
            max_output_bytes=256 * 1024,
            max_input_bytes=MAX_STDIN_BYTES,
            cpu_seconds=seconds + 5,
        ),
    )
    return {
        "executable": str(exe),
        "arguments": args,
        "exit_code": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "timed_out": result.timed_out,
        "truncated": result.output_truncated,
    }
