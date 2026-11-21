"""工具运行时：把模型给出的工具名/参数分派到受限实现。

模型输出一律视为不可信输入：这里只接受 JSON 对象参数，按工具做类型
与长度校验，拒绝未知字段形式，并在调用前后写审计。
"""

from __future__ import annotations

from typing import Any, Callable

from ..audit import record
from ..config import AppPaths
from .approval import ApprovalGate
from .command import run_command
from .files import glob_files, grep_files, read_file
from .policy import ToolDenied, ToolPolicy
from .write import edit_file, write_file

SubagentHandler = Callable[[str, str], dict[str, Any]]

def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


_SPECS: dict[str, dict[str, Any]] = {
    "read_file": {
        "risk": "read",
        "description": "读取工作区内文本文件（2MB 上限）",
        "parameters": _schema({"path": {"type": "string"}}, ["path"]),
    },
    "glob": {
        "risk": "read",
        "description": "按 glob 查找工作区文件",
        "parameters": _schema(
            {
                "pattern": {"type": "string"},
                "max_results": {"type": "integer"},
            },
            ["pattern"],
        ),
    },
    "grep": {
        "risk": "read",
        "description": "用正则搜索工作区文本",
        "parameters": _schema(
            {
                "pattern": {"type": "string"},
                "glob": {"type": "string"},
                "case_sensitive": {"type": "boolean"},
                "max_results": {"type": "integer"},
            },
            ["pattern"],
        ),
    },
    "write_file": {
        "risk": "write",
        "description": "写入/覆盖工作区文本文件（1MB 上限）",
        "parameters": _schema(
            {"path": {"type": "string"}, "content": {"type": "string"}},
            ["path", "content"],
        ),
    },
    "edit_file": {
        "risk": "write",
        "description": "把唯一出现的文本替换一次",
        "parameters": _schema(
            {
                "path": {"type": "string"},
                "old_text": {"type": "string"},
                "new_text": {"type": "string"},
            },
            ["path", "old_text", "new_text"],
        ),
    },
    "run_command": {
        "risk": "high",
        "description": "执行白名单绝对路径命令（需审批）",
        "parameters": _schema(
            {
                "executable": {"type": "string"},
                "arguments": {"type": "array", "items": {"type": "string"}},
                "approval_id": {"type": "string"},
                "timeout": {"type": "number"},
                "stdin_text": {"type": "string"},
            },
            ["executable"],
        ),
    },
    "skill": {
        "risk": "read",
        "description": "读取内置节点的使用指南（guide.md）",
        "parameters": _schema({"name": {"type": "string"}}, ["name"]),
    },
    "subagent": {
        "risk": "read",
        "description": "交给只读子 Agent 处理一段独立任务",
        "parameters": _schema(
            {
                "task": {"type": "string"},
                "template": {"type": "string", "enum": ["readonly"]},
            },
            ["task"],
        ),
    },
}


class ToolRuntime:
    def __init__(
        self,
        policy: ToolPolicy,
        approval: ApprovalGate,
        *,
        paths: AppPaths | None = None,
        subagent: SubagentHandler | None = None,
    ) -> None:
        self.policy = policy
        self.approval = approval
        self.paths = paths
        self.subagent = subagent

    def catalog(self) -> list[dict[str, Any]]:
        return [
            {"name": name, **spec}
            for name, spec in _SPECS.items()
            if name in self.policy.allowed
            and (name != "subagent" or self.subagent is not None)
        ]

    def call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}
        if not isinstance(args, dict):
            return {"ok": False, "error": "工具参数必须是 JSON 对象"}
        try:
            self.policy.require(name)
            result = self._dispatch(name, args)
        except ToolDenied as exc:
            self._audit(name, args, "denied", {"error": str(exc)})
            return {"ok": False, "error": str(exc)}
        except (TypeError, ValueError, OSError) as exc:
            self._audit(name, args, "error", {"error": str(exc)[:300]})
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        self._audit(name, args, "ok", self._detail(name, result))
        return {"ok": True, "result": result}

    def _dispatch(self, name: str, args: dict[str, Any]) -> Any:
        if name in {"read_file", "glob", "grep"}:
            return self._dispatch_read(name, args)
        if name in {"write_file", "edit_file"}:
            return self._dispatch_write(name, args)
        if name == "run_command":
            return self._dispatch_command(args)
        if name == "skill":
            return self._dispatch_skill(args)
        if name == "subagent":
            return self._run_subagent(args)
        if name == "workflow":
            raise ToolDenied("workflow 工具尚未开放")
        raise ToolDenied(f"未知工具：{name}")

    def _dispatch_read(self, name: str, args: dict[str, Any]) -> Any:
        if name == "read_file":
            return read_file(self.policy, str(args.get("path") or ""))
        if name == "glob":
            return glob_files(
                self.policy,
                str(args.get("pattern") or "**/*"),
                max_results=_int(args.get("max_results")),
            )
        return grep_files(
            self.policy,
            str(args.get("pattern") or ""),
            glob=str(args.get("glob") or "**/*"),
            case_sensitive=bool(args.get("case_sensitive", False)),
            max_results=_int(args.get("max_results")),
        )

    def _dispatch_write(self, name: str, args: dict[str, Any]) -> Any:
        if name == "write_file":
            return write_file(
                self.policy,
                str(args.get("path") or ""),
                str(args.get("content") or ""),
            )
        return edit_file(
            self.policy,
            str(args.get("path") or ""),
            str(args.get("old_text") or ""),
            str(args.get("new_text") or ""),
        )

    def _dispatch_command(self, args: dict[str, Any]) -> Any:
        return run_command(
            self.policy,
            str(args.get("executable") or ""),
            [str(item) for item in (args.get("arguments") or [])],
            approval=self.approval,
            approval_id=str(args.get("approval_id") or ""),
            timeout=_float(args.get("timeout")),
            stdin_text=str(args.get("stdin_text") or ""),
        )

    @staticmethod
    def _dispatch_skill(args: dict[str, Any]) -> Any:
        from .skills import read_skill

        return read_skill(str(args.get("name") or ""))

    def _run_subagent(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.subagent is None:
            raise ToolDenied("子 Agent 服务不可用")
        template = str(args.get("template") or "readonly").strip()
        if template != "readonly":
            raise ToolDenied("子 Agent 只能使用 readonly 模板")
        task = str(args.get("task") or "").strip()
        if not 1 <= len(task) <= 8000:
            raise ToolDenied("子 Agent 任务长度必须在 1..8000 字符之间")
        return self.subagent(task, template)

    @staticmethod
    def _detail(name: str, result: Any) -> dict[str, Any]:
        if not isinstance(result, dict):
            return {}
        if name == "read_file":
            return {"path": result.get("path"), "bytes": result.get("bytes")}
        if name in {"write_file", "edit_file"}:
            return {"path": result.get("path"), "bytes": result.get("bytes")}
        if name in {"glob", "grep"}:
            return {"count": result.get("count")}
        if name == "run_command":
            return {"exit_code": result.get("exit_code")}
        if name == "skill":
            return {"name": result.get("name"), "bytes": result.get("bytes")}
        if name == "subagent":
            return {
                "template": result.get("template"),
                "usage": result.get("usage"),
                "chars": len(str(result.get("text") or "")),
            }
        return {}

    def _audit(self, name: str, args: dict[str, Any], outcome: str, detail: dict[str, Any]) -> None:
        if self.paths is None:
            return
        target = str(args.get("path") or args.get("executable") or args.get("pattern") or "")[:300]
        record(
            self.paths,
            "agent.tool",
            action=name,
            target=target,
            outcome=outcome,
            detail=detail,
        )


def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None
