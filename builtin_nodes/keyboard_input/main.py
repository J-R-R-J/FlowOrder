from __future__ import annotations

from typing import Any

from backend.desktop import DesktopPolicy, plan_text
from backend.node_base import BaseNode, PortSpec, register


@register
class KeyboardInputNode(BaseNode):
    type_name = "keyboard_input"
    display_name = "键盘输入（计划）"
    description = "生成文本输入计划；默认关闭，真实键鼠注入尚未启用，只返回 dry-run 计划。"
    category = "工具"
    icon = "⌨"
    input_ports = [PortSpec("input", "any", "文本")]
    output_ports = [PortSpec("plan", "dict", "输入计划"), PortSpec("status", "boolean", "已生成")]
    params_schema = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "title": "输入文本（可留空用输入）", "format": "textarea", "default": ""},
            "enabled": {"type": "boolean", "title": "显式启用（默认关闭）", "default": False},
            "dry_run": {"type": "boolean", "title": "只生成计划", "default": True},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        text = str(self.params.get("text") or "").strip()
        if not text:
            text = str(inputs.get("input") or "").strip()
        if not text:
            raise ValueError("请输入文本")
        policy = DesktopPolicy(
            enabled=bool(self.params.get("enabled", False)),
            allow_input=bool(self.params.get("enabled", False)),
            dry_run=bool(self.params.get("dry_run", True)),
        )
        plan = plan_text(policy, text)
        context.log("", f"键盘输入计划：{len(text)} 字符", "info")
        return {"plan": plan, "status": True}
