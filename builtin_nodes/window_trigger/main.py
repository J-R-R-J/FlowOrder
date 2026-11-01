from __future__ import annotations

from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.triggers import active_window_title
from backend.util import now_iso


@register
class WindowTriggerNode(BaseNode):
    type_name = "window_trigger"
    display_name = "窗口触发"
    description = "检测前台窗口标题出现、持续存在或消失。"
    category = "触发"
    icon = "▤"
    input_ports = []
    output_ports = [PortSpec("trigger", "any", "触发信息")]
    params_schema = {
        "type": "object",
        "properties": {
            "enabled": {"type": "boolean", "title": "启用", "default": True},
            "title_contains": {"type": "string", "title": "窗口标题包含", "default": ""},
            "mode": {"type": "string", "title": "触发时机", "enum": ["appeared", "present", "disappeared"], "default": "appeared"},
        },
        "required": ["title_contains"],
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        contains = str(self.params.get("title_contains") or "").strip()
        current = active_window_title()
        matched = bool(contains and contains.lower() in current.lower())
        info = {
            "type": "window",
            "title_contains": contains,
            "current_title": current,
            "matched": matched,
            "fired_at": now_iso(),
        }
        context.log("", f"当前窗口：{current or '（无）'}", "info")
        return {"trigger": info, "matched": matched, "current_title": current}
