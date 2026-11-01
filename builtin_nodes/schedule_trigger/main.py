from __future__ import annotations

from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.util import now_iso


@register
class ScheduleTriggerNode(BaseNode):
    type_name = "schedule_trigger"
    display_name = "定时触发"
    description = "按间隔、每天或每周时间自动启动当前流程。"
    category = "触发"
    icon = "◷"
    input_ports = []
    output_ports = [PortSpec("trigger", "any", "触发信息")]
    params_schema = {
        "type": "object",
        "properties": {
            "enabled": {"type": "boolean", "title": "启用", "default": True},
            "mode": {"type": "string", "title": "频率", "enum": ["interval", "daily", "weekly"], "default": "daily"},
            "interval_minutes": {"type": "integer", "title": "间隔分钟", "default": 30},
            "time": {"type": "string", "title": "时间 HH:MM", "default": "09:00"},
            "weekdays": {"type": "string", "title": "星期", "default": "1,2,3,4,5"},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        info = {
            "type": "schedule",
            "mode": self.params.get("mode", "daily"),
            "time": self.params.get("time", "09:00"),
            "fired_at": now_iso(),
            "manual": not bool(context.variables.get("triggered_at")),
        }
        context.log("", "定时触发入口已通过" + ("（手动运行）" if info["manual"] else "（自动触发）"), "info")
        return {"trigger": info, "tick": now_iso()}
