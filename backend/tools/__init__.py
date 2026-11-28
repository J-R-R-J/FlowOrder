"""Agent 工具沙箱：策略、文件工具、受限命令与审批门禁。

安全原则（对应 agent_tool.md）：
- 默认只读工具可用；写入/命令需显式加入 allowlist；
- 所有路径必须落在 workspace_root 内，并复用 safe_path 的句柄校验；
- 命令不做 shell 拼接，只接受绝对路径白名单中的可执行文件；
- 高危操作必须持有一次性审批令牌，审批由后端 gate 消费；
- 工具参数视为不可信输入，长度/数量/深度都有上限。
"""

from .approval import ApprovalGate, ApprovalRequest
from .auto_approve import AutoApprover, Review
from .command import run_command
from .files import glob_files, grep_files, read_file
from .permissions import ApprovalMode, Decision, PermissionLevel, evaluate
from .policy import ToolDenied, ToolPolicy
from .runtime import ToolRuntime
from .security import SecurityService
from .skills import list_skills, read_skill
from .write import edit_file, write_file

__all__ = [
    "ApprovalGate",
    "ApprovalMode",
    "ApprovalRequest",
    "AutoApprover",
    "Decision",
    "PermissionLevel",
    "Review",
    "SecurityService",
    "ToolDenied",
    "ToolPolicy",
    "ToolRuntime",
    "edit_file",
    "evaluate",
    "glob_files",
    "grep_files",
    "list_skills",
    "read_file",
    "read_skill",
    "run_command",
    "write_file",
]
