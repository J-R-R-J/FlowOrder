from __future__ import annotations

from typing import Any

from backend.desktop import DesktopPolicy, find_window, plan_focus
from backend.node_base import BaseNode, PortSpec, register


@register
class WindowFocusNode(BaseNode):
    type_name = "window_focus"
    display_name = "窗口聚焦（计划）"
    description = "按标题查找窗口并生成聚焦计划；默认关闭，真实聚焦尚未启用，只返回 dry-run 计划。"
    category = "工具"
    icon = "◎"
    input_ports = [PortSpec("input", "any", "触发")]
    output_ports = [
        PortSpec("window", "dict", "窗口"),
        PortSpec("plan", "dict", "执行计划"),
        PortSpec("status", "boolean", "找到窗口"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "title": "窗口标题包含", "default": ""},
            "enabled": {"type": "boolean", "title": "显式启用（默认关闭）", "default": False},
            "dry_run": {"type": "boolean", "title": "只生成计划", "default": True},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        title = str(self.params.get("title") or "").strip()
        if not title:
            raise ValueError("请填写窗口标题")
        window = find_window(title)
        if window is None:
            return {"window": {}, "plan": {}, "status": False}
        policy = DesktopPolicy(
            enabled=bool(self.params.get("enabled", False)),
            allow_window_control=bool(self.params.get("enabled", False)),
            dry_run=bool(self.params.get("dry_run", True)),
        )
        plan = plan_focus(policy, window)
        context.log("", f"窗口聚焦计划：{window.title}", "info")
        return {
            "window": {
                "title": window.title,
                "pid": window.pid,
                "handle": window.handle,
                "rect": list(window.rect),
            },
            "plan": plan,
            "status": True,
        }
