from __future__ import annotations

from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.triggers import list_process_names
from backend.util import now_iso


@register
class ProcessTriggerNode(BaseNode):
    type_name = "process_trigger"
    display_name = "进程触发"
    description = "检测指定进程/应用启动、退出或持续运行。"
    category = "触发"
    icon = "▣"
    input_ports = []
    output_ports = [PortSpec("trigger", "any", "触发信息")]
    params_schema = {
        "type": "object",
        "properties": {
            "enabled": {"type": "boolean", "title": "启用", "default": True},
            "process_name": {"type": "string", "title": "进程名", "default": "notepad.exe"},
            "exact": {"type": "boolean", "title": "精确匹配", "default": False},
            "mode": {"type": "string", "title": "触发时机", "enum": ["started", "running", "stopped"], "default": "started"},
        },
        "required": ["process_name"],
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        target = str(self.params.get("process_name") or "").strip().lower()
        names = list_process_names()
        running = any((name == target) if self.params.get("exact") else (target in name) for name in names)
        info = {
            "type": "process",
            "process_name": target,
            "running": running,
            "mode": self.params.get("mode", "started"),
            "fired_at": now_iso(),
        }
        context.log("", f"进程 {target} {'正在运行' if running else '未运行'}", "info")
        return {"trigger": info, "running": running, "process_count": len(names)}
