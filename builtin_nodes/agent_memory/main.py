from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import render_template
from backend.util import atomic_write_json, read_json

_LOCK = threading.RLock()
_SAFE = re.compile(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+")


def _input_text(inputs: dict[str, Any]) -> str:
    value = inputs.get("input")
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("text", "content", "message", "result"):
            if key in value and value[key] is not None:
                return str(value[key])
    if value is None:
        return ""
    return json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)


def _session_path(root: Path, session: str) -> Path:
    name = _SAFE.sub("_", str(session or "default")).strip(" .")[:80] or "default"
    folder = root / "memory"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{name}.json"


def _load_messages(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        raw = read_json(path)
        if isinstance(raw, dict):
            raw = raw.get("messages")
        if not isinstance(raw, list):
            return []
        return [
            {"role": str(item.get("role") or "user"), "content": str(item.get("content") or "")}
            for item in raw
            if isinstance(item, dict)
        ]
    except (OSError, ValueError):
        return []


def _render_or_input(template: str, inputs: dict[str, Any]) -> str:
    content = render_template(template, inputs).strip()
    if not content or ("{{" in template and content == template.strip()):
        return _input_text(inputs)
    return content


def _replace_messages(params: dict[str, Any], inputs: dict[str, Any]) -> list[dict[str, Any]]:
    content = render_template(str(params.get("content") or ""), inputs)
    if not content:
        return []
    return [{"role": str(params.get("role") or "user"), "content": content}]


def _append_messages(
    messages: list[dict[str, Any]], params: dict[str, Any], inputs: dict[str, Any]
) -> list[dict[str, Any]]:
    content = _render_or_input(str(params.get("content") or ""), inputs)
    if content:
        messages.append({"role": str(params.get("role") or "user"), "content": content})
    return messages


def _exchange_messages(
    messages: list[dict[str, Any]], params: dict[str, Any], inputs: dict[str, Any]
) -> list[dict[str, Any]]:
    user_template = str(params.get("user_content") or "{{question}}")
    user = render_template(user_template, inputs).strip()
    if user == user_template.strip() and "{{" in user_template:
        question = inputs.get("question")
        user = question if isinstance(question, str) else _input_text({"input": question})
    assistant = _render_or_input(
        str(params.get("assistant_content") or "{{input.text}}"), inputs
    )
    if user:
        messages.append({"role": "user", "content": user})
    if assistant:
        messages.append({"role": "assistant", "content": assistant})
    return messages


@register
class AgentMemoryNode(BaseNode):
    type_name = "agent_memory"
    display_name = "会话记忆"
    description = "把多轮消息持久化到数据目录，支持读取、追加、成对追加、替换与清空。"
    category = "AI 模型"
    icon = "◫"
    input_ports = [
        PortSpec("input", "any", "输入"),
        PortSpec("question", "any", "用户问题"),
    ]
    output_ports = [
        PortSpec("messages", "array", "消息"),
        PortSpec("text", "string", "最后一条"),
        PortSpec("count", "integer", "条数"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "session": {"type": "string", "title": "会话名", "default": "default"},
            "mode": {"type": "string", "title": "操作", "enum": ["read", "append", "append_exchange", "replace", "clear"], "default": "read"},
            "role": {"type": "string", "title": "追加角色", "enum": ["user", "assistant", "system"], "default": "user"},
            "content": {"type": "string", "title": "追加内容", "format": "textarea", "default": "{{input.text}}"},
            "user_content": {"type": "string", "title": "用户消息模板", "format": "textarea", "default": "{{question}}"},
            "assistant_content": {"type": "string", "title": "助手消息模板", "format": "textarea", "default": "{{input.text}}"},
            "max_messages": {"type": "integer", "title": "最多保留消息", "default": 30},
        },
        "required": ["session"],
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        services = getattr(context, "services", {}) or {}
        paths = services.get("paths")
        if paths is None:
            raise RuntimeError("会话记忆节点缺少运行服务（paths）")
        path = _session_path(paths.root, str(self.params.get("session") or "default"))
        mode = str(self.params.get("mode") or "read")
        limit = max(1, int(self.params.get("max_messages") or 30))
        with _LOCK:
            messages = _load_messages(path)
            if mode == "clear":
                messages = []
            elif mode == "replace":
                messages = _replace_messages(self.params, inputs)
            elif mode == "append":
                messages = _append_messages(messages, self.params, inputs)
            elif mode == "append_exchange":
                messages = _exchange_messages(messages, self.params, inputs)
            messages = messages[-limit:]
            if mode in {"append", "append_exchange", "replace", "clear"}:
                atomic_write_json(path, {"session": path.stem, "messages": messages})
        last = messages[-1]["content"] if messages else ""
        context.log("", f"会话记忆 {path.stem}：{mode}，{len(messages)} 条", "info")
        return {
            "messages": messages,
            "text": last,
            "count": len(messages),
            "path": str(path),
            "session": path.stem,
        }
