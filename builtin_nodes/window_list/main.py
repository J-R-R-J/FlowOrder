from __future__ import annotations

from typing import Any

from backend.desktop import list_windows
from backend.node_base import BaseNode, PortSpec, register


@register
class WindowListNode(BaseNode):
    type_name = "window_list"
    display_name = "窗口列表"
    description = "只读枚举当前桌面的可见窗口（标题、PID、矩形），用于选择目标窗口；不做任何窗口操作。"
    category = "工具"
    icon = "▦"
    input_ports = [PortSpec("input", "any", "触发")]
    output_ports = [
        PortSpec("windows", "array", "窗口列表"),
        PortSpec("count", "integer", "数量"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "limit": {"type": "integer", "title": "最多窗口数", "default": 200},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        limit = max(1, min(int(self.params.get("limit") or 200), 1000))
        windows = [
            {
                "title": item.title,
                "pid": item.pid,
                "handle": item.handle,
                "rect": list(item.rect),
            }
            for item in list_windows(limit)
        ]
        context.log("", f"窗口枚举：{len(windows)} 个", "info")
        return {"windows": windows, "count": len(windows)}
