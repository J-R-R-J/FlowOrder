"""工具运行时：把模型给出的工具名/参数分派到受限实现。

模型输出一律视为不可信输入：这里只接受 JSON 对象参数，按工具做类型
与长度校验，拒绝未知字段形式，并在调用前后写审计。

权限矩阵（``SecurityService``）在分派前判定 allow / ask / deny；审批按
「工具 + 参数指纹」一次性消费，豁免模式只跳过审批，不跳过白名单。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from ..audit import record
from ..config import AppPaths
from .approval import ApprovalGate
from .command import run_command
from .files import glob_files, grep_files, read_file
from .permissions import ApprovalMode, Decision, Risk
from .policy import ToolDenied, ToolPolicy
from .security import BYPASS_MAX_SECONDS, SecurityService
from .write import edit_file, write_file

SubagentHandler = Callable[[str, str], dict[str, Any]]
WorkflowHandler = Callable[[str, dict[str, Any]], dict[str, Any]]
MAX_SECONDS = 300.0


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
    "workflow": {
        "risk": "high",
        "description": "运行宿主授权的已保存子流程",
        "parameters": _schema(
            {
                "template_id": {"type": "string"},
                "variables": {"type": "object"},
            },
            ["template_id"],
        ),
    },
}


@dataclass
class _Prepared:
    """审批阶段的结果：可继续执行、或返回需要审批 / 被拒绝。"""

    args: dict[str, Any]
    extra: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    approval: dict[str, Any] | None = None


class ToolRuntime:
    def __init__(
        self,
        policy: ToolPolicy,
        approval: ApprovalGate,
        *,
        paths: AppPaths | None = None,
        subagent: SubagentHandler | None = None,
        workflow: WorkflowHandler | None = None,
        security: SecurityService | None = None,
    ) -> None:
        self.policy = policy
        self.approval = approval
        self.paths = paths
        self.subagent = subagent
        self.workflow = workflow
        self.security = security

    def catalog(self) -> list[dict[str, Any]]:
        return [
            {"name": name, **spec}
            for name, spec in _SPECS.items()
            if name in self.policy.allowed
            and (name != "subagent" or self.subagent is not None)
            and (name != "workflow" or self.workflow is not None)
        ]

    # ---- 入口 -----------------------------------------------------
    def call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}
        if not isinstance(args, dict):
            return {"ok": False, "error": "工具参数必须是 JSON 对象"}
        args = dict(args)
        try:
            self.policy.require(name)
            prepared = self._authorize(name, args)
            if prepared.error:
                self._audit(name, args, "denied", prepared.extra)
                return self._blocked(prepared)
            args = prepared.args
            result = self._dispatch(name, args)
        except ToolDenied as exc:
            self._audit(name, args, "denied", {"error": str(exc)})
            return {"ok": False, "error": str(exc)}
        except (TypeError, ValueError, OSError) as exc:
            self._audit(name, args, "error", {"error": str(exc)[:300]})
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        self._audit(name, args, "ok", {**self._detail(name, result), **prepared.extra})
        return {"ok": True, "result": result}

    @staticmethod
    def _blocked(prepared: _Prepared) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "error": prepared.error,
            "code": prepared.extra.get("code", "permission_denied"),
        }
        if prepared.approval is not None:
            payload["approval_required"] = prepared.approval
        return payload

    # ---- 授权 -----------------------------------------------------
    def get_security(self) -> SecurityService | None:
        return self.security

    def _authorize(self, name: str, args: dict[str, Any]) -> _Prepared:
        if self.security is None:
            return _Prepared(args)
        decision = self.security.evaluate(name, args, self.policy.resolve)
        if decision.action == "deny":
            return _Prepared(
                args,
                extra={"code": "permission_denied", "decision": "deny", "error": decision.reason},
                error=decision.reason,
            )
        if decision.action != "ask":
            return _Prepared(
                args,
                extra={"decision": "allow", "risk": decision.risk.value},
            )
        prepared = self._needs_approval(name, args, decision)
        if prepared.error:
            prepared.extra.setdefault("code", "approval_required")
            prepared.extra.setdefault("decision", "ask")
            prepared.extra.setdefault("error", prepared.error)
        return prepared

    def _needs_approval(
        self, name: str, args: dict[str, Any], decision: Decision
    ) -> _Prepared:
        service = self.security
        assert service is not None
        explicit = str(args.get("approval_id") or "").strip()
        if explicit:
            item = self.approval.get(explicit)
            if item is not None and item.status == "approved" and item.tool == name:
                return self._take(name, args, item.id)
        found = self.approval.find_approved(name, args)
        if found is not None:
            return self._take(name, args, found.id)
        if service.bypass_active():
            return self._bypass(name, args, decision)
        if self._auto_enabled(decision):
            prepared = self._auto(name, args, decision)
            if prepared is not None:
                return prepared
        item = self.approval.request(
            name,
            decision.reason,
            args,
            kind="escalation" if decision.risk is Risk.HIGH else "tool",
            risk=decision.risk.value,
            scope=service.settings().level.value,
        )
        return _Prepared(
            args,
            extra={"decision": "ask", "approval_id": item.id, "risk": decision.risk.value},
            error=f"{decision.reason}（审批 ID：{item.id}）",
            approval=item.public(),
        )

    def _auto_enabled(self, decision: Decision) -> bool:
        service = self.security
        if service is None:
            return False
        return (
            decision.auto_allowed
            and service.settings().mode is ApprovalMode.AUTO_AI
        )

    def _auto(
        self, name: str, args: dict[str, Any], decision: Decision
    ) -> _Prepared | None:
        service = self.security
        assert service is not None
        review = service.review(name, args, decision)
        if not review.approved:
            return None
        item = self.approval.request(
            name,
            f"自动审批：{review.reason}",
            args,
            kind="auto",
            risk=decision.risk.value,
            scope="auto_ai",
        )
        if not self.approval.approve(item.id, by="ai"):
            return None
        return self._take(
            name,
            args,
            item.id,
            extra={
                "decision": "auto",
                "auto_reason": review.reason,
                "auto_cost_usd": review.cost_usd,
            },
        )

    def _take(
        self,
        name: str,
        args: dict[str, Any],
        approval_id: str,
        *,
        extra: dict[str, Any] | None = None,
    ) -> _Prepared:
        base = {"decision": "approved", "approval_id": approval_id, **(extra or {})}
        if name == "run_command":
            return _Prepared({**args, "approval_id": approval_id}, extra=base)
        if not self.approval.consume(approval_id, tool=name, arguments=args):
            return _Prepared(args, extra=base, error="审批已被使用或参数不匹配")
        return _Prepared(args, extra=base)

    def _bypass(self, name: str, args: dict[str, Any], decision: Decision) -> _Prepared:
        service = self.security
        assert service is not None
        bypass = service.bypass_snapshot()
        extra = {
            "decision": "bypass",
            "risk": decision.risk.value,
            "bypass_reason": bypass.get("reason", ""),
            "command_full": self._command_full(name, args),
            "user_confirmed_at": bypass.get("confirmed_at", 0.0),
        }
        if name != "run_command":
            item = self.approval.request(
                name, "豁免模式直接执行", args, kind="bypass", risk=decision.risk.value
            )
            self.approval.approve(item.id, by="bypass")
            self.approval.consume(item.id, tool=name, arguments=args)
            return _Prepared(args, extra={**extra, "approval_id": item.id})
        args = {**args, "timeout": _clamp(args.get("timeout"), BYPASS_MAX_SECONDS)}
        item = self.approval.request(
            name,
            "豁免模式直接执行",
            args,
            kind="bypass",
            risk=decision.risk.value,
            meta={"bypass_reason": extra["bypass_reason"]},
        )
        self.approval.approve(item.id, by="bypass")
        args = {**args, "approval_id": item.id}
        return _Prepared(args, extra={**extra, "approval_id": item.id})

    @staticmethod
    def _command_full(name: str, args: dict[str, Any]) -> str:
        if name != "run_command":
            return ""
        parts = [str(args.get("executable") or "")] + [
            str(item) for item in (args.get("arguments") or [])
        ]
        return " ".join(parts)[:2000]

    # ---- 分派 -----------------------------------------------------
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
            return self._run_workflow(args)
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

    def _run_workflow(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.workflow is None:
            raise ToolDenied("workflow 服务不可用")
        template_id = str(args.get("template_id") or "").strip()
        if not 1 <= len(template_id) <= 120:
            raise ToolDenied("子流程 ID 长度必须在 1..120 字符之间")
        variables = args.get("variables")
        if variables is None:
            variables = {}
        if not isinstance(variables, dict):
            raise ToolDenied("子流程变量必须是 JSON 对象")
        if len(json.dumps(variables, ensure_ascii=False)) > 50_000:
            raise ToolDenied("子流程变量超过 50000 字符上限")
        return self.workflow(template_id, variables)

    @staticmethod
    def _detail(name: str, result: Any) -> dict[str, Any]:
        if not isinstance(result, dict):
            return {}
        if name in {"read_file", "write_file", "edit_file"}:
            return {"path": result.get("path"), "bytes": result.get("bytes")}
        if name in {"glob", "grep"}:
            return {"count": result.get("count")}
        if name == "run_command":
            return {"exit_code": result.get("exit_code")}
        return ToolRuntime._agent_detail(name, result)

    @staticmethod
    def _agent_detail(name: str, result: dict[str, Any]) -> dict[str, Any]:
        if name == "skill":
            return {"name": result.get("name"), "bytes": result.get("bytes")}
        if name == "subagent":
            return {
                "template": result.get("template"),
                "usage": result.get("usage"),
                "chars": len(str(result.get("text") or "")),
            }
        if name == "workflow":
            return {
                "template_id": result.get("template_id"),
                "status": result.get("status"),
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


def _clamp(value: Any, limit: float) -> float:
    try:
        seconds = float(value if value is not None else limit)
    except (TypeError, ValueError):
        seconds = limit
    return max(1.0, min(seconds, float(limit)))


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
