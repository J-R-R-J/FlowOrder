from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import extract_json, parse_json, render_template, resolve_model
from backend.prompt_safety import sanitize_external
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
    return ToolRuntime(policy, gate, paths=paths, subagent=subagent), gate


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
            "max_steps": {"type": "integer", "title": "最大步数", "default": 6},
            "native_tools": {
                "type": "boolean",
                "title": "使用原生 function calling（不支持时自动回退 JSON 协议）",
                "default": True,
            },
            "approval_id": {"type": "string", "title": "已批准的命令审批 ID（可选）", "default": ""},
            "max_total_tokens": {"type": "integer", "title": "Token 预算", "default": 20000},
            "temperature": {"type": "number", "title": "温度", "default": 0.2},
            "max_tokens": {"type": "integer", "title": "单次最大 Token", "default": 1024},
            "timeout": {"type": "number", "title": "单次超时（秒）", "default": 60},
        },
    }

    def _handle_native_calls(
        self,
        native_calls: list[dict[str, Any]],
        runtime: ToolRuntime,
        gate: ApprovalGate,
        context: Any,
        messages: list[dict[str, Any]],
        transcript: list[dict[str, Any]],
        step: int,
    ) -> dict[str, Any] | None:
        messages.append({"role": "assistant", "content": "", "tool_calls": native_calls})
        for call in native_calls:
            tool_name, arguments = _call_parts(call)
            outcome, approval = self._call_tool(
                tool_name, arguments, runtime, gate, context, transcript, step
            )
            if approval is not None:
                return {
                    "text": "命令执行需要人工审批",
                    "status": "awaiting_approval",
                    "steps": step,
                    "transcript": transcript,
                    "approval": approval,
                    "usage": {},
                }
            self._native_tokens += getattr(self, "_sub_tokens", 0)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id") or tool_name,
                    "content": _tool_feedback(outcome or {}),
                }
            )
        return None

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
        approved = str(self.params.get("approval_id") or "").strip()
        if tool_name == "run_command" and approved and not arguments.get("approval_id"):
            arguments = {**arguments, "approval_id": approved}
        if tool_name == "run_command" and not arguments.get("approval_id"):
            request = gate.request(
                "run_command",
                f"Agent 请求执行命令：{arguments.get('executable', '')}",
                arguments,
            )
            context.log("", f"Agent 请求命令审批：{request.id}", "warning")
            return None, request.public()
        outcome = runtime.call(tool_name, arguments)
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

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        from backend.providers import chat, get_provider

        services = getattr(context, "services", {}) or {}
        config = services.get("config")
        secrets = services.get("secrets")
        paths = services.get("paths")
        if config is None or secrets is None or paths is None:
            raise RuntimeError("Agent 工具节点缺少运行服务")

        provider_id = str(self.params.get("provider") or config.agent.default_provider or "deepseek")
        provider = get_provider(provider_id)
        model = resolve_model(self.params, config, provider)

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
            self.params, paths, services, subagent=_subagent
        )

        messages = _initial_messages(self.params, inputs, runtime)
        max_steps = max(1, min(int(self.params.get("max_steps") or 6), 20))
        budget = max(1000, int(self.params.get("max_total_tokens") or 20000))
        total_tokens = 0
        transcript: list[dict[str, Any]] = []
        native = bool(self.params.get("native_tools", True))
        tools = _native_tools(runtime) if native and runtime.catalog() else None

        for step in range(1, max_steps + 1):
            context.check_cancelled()
            result = chat(
                provider_id=provider_id,
                model=model,
                messages=messages,
                config=config,
                store=secrets,
                temperature=max(0.0, min(2.0, float(self.params.get("temperature", 0.2)))),
                max_tokens=max(1, min(65536, int(self.params.get("max_tokens") or 1024))),
                reasoning_effort="auto",
                response_format="text" if tools else "json",
                tools=tools,
                timeout=float(self.params.get("timeout") or 60),
            )
            usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
            total_tokens += int(usage.get("total_tokens") or 0)
            if total_tokens > budget:
                context.log("", f"Agent 超过 Token 预算 {budget}", "warning")
                return {
                    "text": "Token 预算已用尽",
                    "status": "budget_exceeded",
                    "steps": step,
                    "transcript": transcript,
                    "usage": {"total_tokens": total_tokens},
                }

            native_calls = result.get("tool_calls") or []
            if native_calls:
                self._native_tokens = 0
                blocked = self._handle_native_calls(
                    native_calls, runtime, gate, context, messages, transcript, step
                )
                if blocked is not None:
                    blocked["usage"] = {
                        "total_tokens": total_tokens + self._native_tokens
                    }
                    return blocked
                total_tokens += self._native_tokens
                continue

            if native:
                native_text = str(result.get("text") or "").strip()
                if not native_text:
                    raise RuntimeError("Agent 返回空内容")
                native_parsed = extract_json(native_text)
                action = (
                    str(native_parsed.get("action") or "").lower()
                    if isinstance(native_parsed, dict)
                    else ""
                )
                if action == "final":
                    native_text = str(native_parsed.get("text") or native_text).strip()
                if action != "tool":
                    context.log(
                        "", f"Agent 完成（{step} 步，{total_tokens} tokens）", "info"
                    )
                    return {
                        "text": native_text,
                        "status": "success",
                        "steps": step,
                        "transcript": transcript,
                        "usage": {"total_tokens": total_tokens},
                    }

            parsed = extract_json(result["text"])
            if not isinstance(parsed, dict):
                raise RuntimeError("Agent 返回的不是 JSON 对象")
            action = str(parsed.get("action") or "").lower()
            if action != "tool":
                final_text = str(parsed.get("text") or result["text"]).strip()
                context.log("", f"Agent 完成（{step} 步，{total_tokens} tokens）", "info")
                return {
                    "text": final_text,
                    "status": "success",
                    "steps": step,
                    "transcript": transcript,
                    "usage": {"total_tokens": total_tokens},
                }

            tool_name = str(parsed.get("tool") or "").strip()
            arguments = parsed.get("arguments")
            if not isinstance(arguments, dict):
                arguments = {}
            outcome, approval = self._call_tool(
                tool_name, arguments, runtime, gate, context, transcript, step
            )
            if approval is not None:
                return {
                    "text": "命令执行需要人工审批",
                    "status": "awaiting_approval",
                    "steps": step,
                    "transcript": transcript,
                    "approval": approval,
                    "usage": {"total_tokens": total_tokens},
                }
            total_tokens += getattr(self, "_sub_tokens", 0)
            self._sub_tokens = 0
            messages.append({"role": "assistant", "content": result["text"]})
            messages.append({"role": "user", "content": "工具结果：" + _tool_feedback(outcome or {})})

        return {
            "text": "达到最大步数仍未完成",
            "status": "max_steps",
            "steps": max_steps,
            "transcript": transcript,
            "usage": {"total_tokens": total_tokens},
        }
