from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import extract_json, parse_json, render_template, resolve_provider
from backend.prompt_safety import sanitize_external
from backend.pricing import estimate_cost
from backend.tools import ApprovalGate, ToolPolicy, ToolRuntime

SYSTEM_RULES = """你是一个受沙箱约束的 Agent。你只能调用下面列出的工具，不能编造工具。
每次回复必须是一个 JSON 对象，二选一：
1) 调用工具：{"action":"tool","tool":"工具名","arguments":{...}}
2) 结束任务：{"action":"final","text":"最终答案"}
不要输出 Markdown 代码块，不要输出多余文字。
"""


def _workspace_root(paths: Any, raw: str) -> Path:
    root = Path(paths.root)
    text = str(raw or "agent_workspace").strip() or "agent_workspace"
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError) as exc:
        raise ValueError("工作区必须位于 FlowOrder 数据目录内") from exc
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def _catalog_text(runtime: ToolRuntime) -> str:
    return json.dumps(
        [{"name": item["name"], "description": item["description"]} for item in runtime.catalog()],
        ensure_ascii=False,
    )


def _build_runtime(
    params: dict[str, Any],
    paths: Any,
    services: dict[str, Any],
    *,
    subagent: Any = None,
    workflow: Any = None,
) -> tuple[ToolRuntime, ApprovalGate]:
    workspace = _workspace_root(paths, str(params.get("workspace") or ""))
    allowed = set(parse_json(params.get("tools"), ["read_file", "glob", "grep"]) or [])
    commands = parse_json(params.get("commands"), []) or []
    policy = ToolPolicy(
        workspace_root=workspace,
        allowed=frozenset(str(item) for item in allowed if isinstance(item, str)),
        allowed_commands=frozenset(str(item) for item in commands if isinstance(item, str)),
    )
    gate = services.get("approvals") or ApprovalGate()
    return ToolRuntime(
        policy,
        gate,
        paths=paths,
        subagent=subagent,
        workflow=workflow,
        security=services.get("security"),
    ), gate


def _initial_messages(
    params: dict[str, Any], inputs: dict[str, Any], runtime: ToolRuntime
) -> list[dict[str, str]]:
    system_prompt = SYSTEM_RULES + "\n可用工具：" + _catalog_text(runtime)
    extra = str(params.get("system_prompt") or "").strip()
    if extra:
        system_prompt += "\n任务补充：" + extra
    prompt = render_template(str(params.get("prompt") or "{{input}}"), inputs).strip()
    if not prompt:
        raise ValueError("任务提示词为空")
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": prompt},
    ]


def _tool_feedback(outcome: dict[str, Any]) -> str:
    if not outcome.get("ok"):
        return f"工具调用失败：{outcome.get('error')}"
    text = json.dumps(outcome.get("result"), ensure_ascii=False, default=str)
    text = text[:8000] + "…（已截断）" if len(text) > 8000 else text
    return sanitize_external(text)


def _native_tools(runtime: ToolRuntime) -> list[dict[str, Any]]:
    """把工具目录转成 OpenAI 兼容的 function 定义。"""
    tools = []
    for item in runtime.catalog():
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": item["name"],
                    "description": item.get("description") or "",
                    "parameters": item.get("parameters")
                    or {"type": "object", "properties": {}},
                },
            }
        )
    return tools


def _call_parts(call: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    function = call.get("function") if isinstance(call.get("function"), dict) else {}
    name = str(function.get("name") or "").strip()
    raw = function.get("arguments")
    if isinstance(raw, str):
        parsed = extract_json(raw)
        arguments = parsed if isinstance(parsed, dict) else {}
    elif isinstance(raw, dict):
        arguments = raw
    else:
        arguments = {}
    return name, arguments


class _QuietBroadcaster:
    async def broadcast(self, _payload: dict[str, Any]) -> None:
        return None

    def broadcast_threadsafe(self, _payload: dict[str, Any]) -> None:
        return None


_DEPTH = threading.local()


def _execute_subflow(
    services: dict[str, Any],
    template_id: str,
    variables: dict[str, Any],
    timeout: float,
) -> dict[str, Any]:
    run_service = services.get("run_service")
    templates = services.get("templates")
    if run_service is None or templates is None:
        raise RuntimeError("workflow 工具缺少运行服务")
    depth = int(getattr(_DEPTH, "value", 0))
    if depth >= 2:
        raise ValueError("子流程嵌套超过 2 层")
    template = templates.get(template_id)
    if not isinstance(template, dict):
        raise ValueError(f"子流程不存在：{template_id}")
    from backend.executor.engine import WorkflowExecutor
    from backend.executor.state import WorkflowRunState
    from backend.util import new_id

    state = WorkflowRunState(
        run_id=new_id("sub-"),
        template_id=template_id,
        template_name=f"子流程 {template_id}",
        variables=dict(variables),
    )
    state.node_states = {
        str(node.get("id")): "queued" for node in template.get("nodes", [])
    }
    parent = run_service.executor
    executor = WorkflowExecutor(
        parent.registry,
        parent.config,
        _QuietBroadcaster(),
        parent.services,
        resolver=parent.resolve,
    )
    timer = threading.Timer(max(1.0, timeout), state.cancel_event.set)
    timer.daemon = True
    timer.start()
    _DEPTH.value = depth + 1
    try:
        executor.execute(template, state)
    finally:
        timer.cancel()
        _DEPTH.value = depth
    return {
        "template_id": template_id,
        "status": state.status,
        "result": state.result,
        "node_states": dict(state.node_states),
        "error": state.error,
    }


def _workflow_handler(services: dict[str, Any], params: dict[str, Any]):
    """构造 workflow 工具处理器；只接受节点参数里显式列出的模板。"""
    allowed = parse_json(params.get("workflows"), []) or []
    allowed_ids = {str(item) for item in allowed if isinstance(item, str) and item}
    timeout = max(1.0, float(params.get("workflow_timeout") or 60))

    def run(template_id: str, variables: dict[str, Any]) -> dict[str, Any]:
        if template_id not in allowed_ids:
            raise ValueError(f"子流程未授权：{template_id}")
        return _execute_subflow(services, template_id, variables, timeout)

    return run


@register
class AgentToolsNode(BaseNode):
    type_name = "agent_tools"
    display_name = "Agent 工具"
    description = "在受控工作区内循环调用只读/写入/命令工具，直到模型给出最终答案。"
    category = "AI 模型"
    icon = "⌘"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("text", "string", "最终答案"),
        PortSpec("status", "string", "状态"),
        PortSpec("steps", "integer", "步数"),
        PortSpec("transcript", "array", "工具轨迹"),
        PortSpec("usage", "dict", "用量"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "provider": {"type": "string", "title": "提供商", "default": ""},
            "model": {"type": "string", "title": "模型", "default": ""},
            "system_prompt": {"type": "string", "title": "系统提示词", "format": "textarea", "default": ""},
            "prompt": {"type": "string", "title": "任务", "format": "textarea", "default": "{{input}}"},
            "tools": {
                "type": "string",
                "title": "允许的工具（JSON 数组）",
                "format": "textarea",
                "default": '["read_file","glob","grep"]',
            },
            "workspace": {"type": "string", "title": "工作区（相对数据目录）", "default": "agent_workspace"},
            "commands": {
                "type": "string",
                "title": "允许的命令绝对路径（JSON 数组）",
                "format": "textarea",
                "default": "[]",
            },
            "workflows": {
                "type": "string",
                "title": "允许的子流程模板 ID（JSON 数组）",
                "format": "textarea",
                "default": "[]",
            },
            "workflow_timeout": {
                "type": "number",
                "title": "子流程超时（秒）",
                "default": 60,
            },
            "max_steps": {"type": "integer", "title": "最大步数", "default": 6},
            "native_tools": {
                "type": "boolean",
                "title": "使用原生 function calling（不支持时自动回退 JSON 协议）",
                "default": True,
            },
            "approval_id": {"type": "string", "title": "已批准的命令审批 ID（可选）", "default": ""},
            "max_total_tokens": {"type": "integer", "title": "Token 预算", "default": 20000},
            "max_cost_usd": {
                "type": "number",
                "title": "费用预算（USD，0 不限制）",
                "default": 0,
            },
            "temperature": {"type": "number", "title": "温度", "default": 0.2},
            "max_tokens": {"type": "integer", "title": "单次最大 Token", "default": 1024},
            "timeout": {"type": "number", "title": "单次超时（秒）", "default": 60},
        },
    }

    def _approval_for(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        gate: ApprovalGate,
        context: Any,
        security: Any = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        approved = str(self.params.get("approval_id") or "").strip()
        if tool_name == "run_command" and approved and not arguments.get("approval_id"):
            arguments = {**arguments, "approval_id": approved}
        if security is not None:
            # 安全服务统一判定审批；这里只回填用户手动填写的审批 ID。
            return arguments, None
        if tool_name != "run_command" or arguments.get("approval_id"):
            return arguments, None
        request = gate.request(
            "run_command",
            f"Agent 请求执行命令：{arguments.get('executable', '')}",
            arguments,
        )
        context.log("", f"Agent 请求命令审批：{request.id}", "warning")
        return arguments, request.public()

    def _call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        runtime: ToolRuntime,
        gate: ApprovalGate,
        context: Any,
        transcript: list[dict[str, Any]],
        step: int,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """执行一次工具调用；需要审批时返回 (None, 审批信息)。"""
        self._sub_tokens = 0
        arguments, approval = self._approval_for(
            tool_name, arguments, gate, context, runtime.get_security()
        )
        if approval is not None:
            return None, approval
        outcome = runtime.call(tool_name, arguments)
        if outcome.get("code") == "approval_required":
            pending = outcome.get("approval_required")
            if pending:
                context.log("", f"Agent 需要审批：{pending.get('id', '')}", "warning")
                return None, pending
        if tool_name == "subagent" and outcome.get("ok"):
            sub_usage = (outcome.get("result") or {}).get("usage") or {}
            self._sub_tokens = int(sub_usage.get("total_tokens") or 0)
        transcript.append(
            {
                "step": step,
                "tool": tool_name,
                "arguments": arguments,
                "ok": bool(outcome.get("ok")),
            }
        )
        context.log(
            "",
            f"Agent 调用 {tool_name} → {'成功' if outcome.get('ok') else '失败'}",
            "debug",
        )
        return outcome, None

    @staticmethod
    def _require_services(
        services: dict[str, Any],
    ) -> tuple[Any, Any, Any]:
        config = services.get("config")
        secrets = services.get("secrets")
        paths = services.get("paths")
        if config is None or secrets is None or paths is None:
            raise RuntimeError("Agent 工具节点缺少运行服务")
        return config, secrets, paths

    @staticmethod
    def _tool_specs(runtime: ToolRuntime) -> list[dict[str, Any]] | None:
        if not runtime.catalog():
            return None
        return _native_tools(runtime)

    def _provider_model(self, config: Any) -> tuple[str, str]:
        provider_id, _provider, model = resolve_provider(self.params, config)
        return provider_id, model

    def _chat_config(
        self, inputs: dict[str, Any], services: dict[str, Any]
    ) -> tuple["_ChatConfig", "_AgentState", int]:
        from backend.providers import chat

        config, secrets, paths = self._require_services(services)
        provider_id, model = self._provider_model(config)

        def _subagent(task: str, template: str) -> dict[str, Any]:
            result = chat(
                provider_id=provider_id,
                model=model,
                messages=[
                    {
                        "role": "system",
                        "content": "你是只读子 Agent：只分析或总结给定任务，"
                        "不能调用工具、不能要求执行命令。",
                    },
                    {"role": "user", "content": task},
                ],
                config=config,
                store=secrets,
                temperature=0.2,
                max_tokens=1024,
                reasoning_effort="auto",
                response_format="text",
                timeout=float(self.params.get("timeout") or 60),
            )
            return {
                "text": result["text"],
                "template": template,
                "usage": result.get("usage") or {},
            }

        runtime, gate = _build_runtime(
            self.params,
            paths,
            services,
            subagent=_subagent,
            workflow=_workflow_handler(services, self.params),
        )
        messages = _initial_messages(self.params, inputs, runtime)
        native = bool(self.params.get("native_tools", True))
        tools = self._tool_specs(runtime) if native else None
        cfg = _ChatConfig(
            provider_id=provider_id,
            model=model,
            config=config,
            secrets=secrets,
            temperature=max(0.0, min(2.0, float(self.params.get("temperature", 0.2)))),
            max_tokens=max(1, min(65536, int(self.params.get("max_tokens") or 1024))),
            timeout=float(self.params.get("timeout") or 60),
            tools=tools,
            native=native,
        )
        state = _AgentState(runtime=runtime, gate=gate, messages=messages)
        max_steps = max(1, min(int(self.params.get("max_steps") or 6), 20))
        state.budget = max(1000, int(self.params.get("max_total_tokens") or 20000))
        state.max_cost = max(0.0, float(self.params.get("max_cost_usd") or 0))
        return cfg, state, max_steps

    @staticmethod
    def _final(
        state: "_AgentState", text: str, step: int, status: str = "success"
    ) -> dict[str, Any]:
        return {
            "text": text,
            "status": status,
            "steps": step,
            "transcript": state.transcript,
            "usage": {
                "total_tokens": state.total_tokens,
                "cost_usd": round(state.cost_usd, 6),
            },
        }

    @staticmethod
    def _awaiting(
        state: "_AgentState", approval: dict[str, Any], step: int
    ) -> dict[str, Any]:
        return {
            "text": "命令执行需要人工审批",
            "status": "awaiting_approval",
            "steps": step,
            "transcript": state.transcript,
            "approval": approval,
            "usage": {
                "total_tokens": state.total_tokens,
                "cost_usd": round(state.cost_usd, 6),
            },
        }

    def _ask(
        self,
        cfg: "_ChatConfig",
        state: "_AgentState",
        step: int,
        context: Any,
    ) -> dict[str, Any]:
        from backend.providers import chat

        result = chat(
            provider_id=cfg.provider_id,
            model=cfg.model,
            messages=state.messages,
            config=cfg.config,
            store=cfg.secrets,
            temperature=cfg.temperature,
            max_tokens=cfg.max_tokens,
            reasoning_effort="auto",
            response_format="text" if cfg.tools else "json",
            tools=cfg.tools,
            timeout=cfg.timeout,
        )
        usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
        state.total_tokens += int(usage.get("total_tokens") or 0)
        cost = estimate_cost(cfg.provider_id, cfg.model, usage)
        if cost is not None:
            state.cost_usd += cost
        if state.max_cost and state.cost_usd > state.max_cost:
            context.log(
                "", f"Agent 超过费用预算 ${state.max_cost:.4f}", "warning"
            )
            return self._final(state, "费用预算已用尽", step, "cost_exceeded")
        if state.total_tokens <= state.budget:
            return result
        context.log("", f"Agent 超过 Token 预算 {state.budget}", "warning")
        return self._final(state, "Token 预算已用尽", step, "budget_exceeded")

    def _native_turn(
        self,
        cfg: "_ChatConfig",
        state: "_AgentState",
        result: dict[str, Any],
        step: int,
        context: Any,
    ) -> dict[str, Any] | None:
        calls = result.get("tool_calls") or []
        state.messages.append(
            {
                "role": "assistant",
                "content": result.get("text") or "",
                "tool_calls": calls,
            }
        )
        for call in calls:
            tool_name, arguments = _call_parts(call)
            outcome, approval = self._call_tool(
                tool_name,
                arguments,
                state.runtime,
                state.gate,
                context,
                state.transcript,
                step,
            )
            if approval is not None:
                return self._awaiting(state, approval, step)
            state.total_tokens += getattr(self, "_sub_tokens", 0)
            state.messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id") or tool_name,
                    "content": _tool_feedback(outcome or {}),
                }
            )
        return None

    @staticmethod
    def _native_text(
        state: "_AgentState",
        result: dict[str, Any],
        step: int,
        context: Any,
    ) -> dict[str, Any] | None:
        text = str(result.get("text") or "").strip()
        if not text:
            raise RuntimeError("Agent 返回空内容")
        parsed = extract_json(text)
        action = (
            str(parsed.get("action") or "").lower()
            if isinstance(parsed, dict)
            else ""
        )
        if action == "tool":
            return None
        if action == "final":
            text = str(parsed.get("text") or text).strip()
        context.log("", f"Agent 完成（{step} 步，{state.total_tokens} tokens）", "info")
        return AgentToolsNode._final(state, text, step)

    def _json_tool(
        self,
        parsed: dict[str, Any],
        result: dict[str, Any],
        state: "_AgentState",
        step: int,
        context: Any,
    ) -> dict[str, Any] | None:
        arguments = parsed.get("arguments")
        if not isinstance(arguments, dict):
            arguments = {}
        outcome, approval = self._call_tool(
            str(parsed.get("tool") or "").strip(),
            arguments,
            state.runtime,
            state.gate,
            context,
            state.transcript,
            step,
        )
        if approval is not None:
            return self._awaiting(state, approval, step)
        state.total_tokens += getattr(self, "_sub_tokens", 0)
        state.messages.append({"role": "assistant", "content": result.get("text") or ""})
        state.messages.append(
            {"role": "user", "content": "工具结果：" + _tool_feedback(outcome or {})}
        )
        return None

    def _json_turn(
        self,
        state: "_AgentState",
        result: dict[str, Any],
        step: int,
        context: Any,
    ) -> dict[str, Any] | None:
        parsed = extract_json(result.get("text") or "")
        if not isinstance(parsed, dict):
            raise RuntimeError("Agent 返回的不是 JSON 对象")
        if str(parsed.get("action") or "").lower() != "tool":
            text = str(parsed.get("text") or result.get("text") or "").strip()
            context.log(
                "", f"Agent 完成（{step} 步，{state.total_tokens} tokens）", "info"
            )
            return self._final(state, text, step)
        return self._json_tool(parsed, result, state, step, context)

    def _run_loop(
        self,
        cfg: "_ChatConfig",
        state: "_AgentState",
        max_steps: int,
        context: Any,
    ) -> dict[str, Any]:
        for step in range(1, max_steps + 1):
            context.check_cancelled()
            result = self._ask(cfg, state, step, context)
            if result.get("status"):
                return result
            if result.get("tool_calls"):
                blocked = self._native_turn(cfg, state, result, step, context)
                if blocked is not None:
                    return blocked
                continue
            if cfg.native:
                final = self._native_text(state, result, step, context)
                if final is not None:
                    return final
            final = self._json_turn(state, result, step, context)
            if final is not None:
                return final
        return {
            "text": "达到最大步数仍未完成",
            "status": "max_steps",
            "steps": max_steps,
            "transcript": state.transcript,
            "usage": {
                "total_tokens": state.total_tokens,
                "cost_usd": round(state.cost_usd, 6),
            },
        }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        cfg, state, max_steps = self._chat_config(inputs, services)
        return self._run_loop(cfg, state, max_steps, context)


@dataclass
class _ChatConfig:
    provider_id: str
    model: str
    config: Any
    secrets: Any
    temperature: float
    max_tokens: int
    timeout: float
    tools: list[dict[str, Any]] | None
    native: bool


@dataclass
class _AgentState:
    runtime: ToolRuntime
    gate: ApprovalGate
    messages: list[dict[str, Any]]
    transcript: list[dict[str, Any]] = field(default_factory=list)
    total_tokens: int = 0
    budget: int = 20000
    cost_usd: float = 0.0
    max_cost: float = 0.0
