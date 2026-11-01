from __future__ import annotations

import time
from typing import Any

from backend.node_base import BaseNode, PortSpec, register


@register
class DelayNode(BaseNode):
    type_name = "delay"
    display_name = "等待"
    description = "按秒等待，期间可被取消。"
    category = "工具"
    icon = "◷"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [PortSpec("done", "boolean", "完成")]
    params_schema = {
        "type": "object",
        "properties": {
            "seconds": {
                "type": "number",
                "title": "等待秒数",
                "default": 1,
                "minimum": 0,
                "maximum": 600,
            }
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        try:
            seconds = float(self.params.get("seconds", 1))
        except (TypeError, ValueError):
            seconds = 1.0
        seconds = min(max(seconds, 0.0), 600.0)
        deadline = time.monotonic() + seconds
        context.log("", f"等待 {seconds:g} 秒", "info")
        while time.monotonic() < deadline:
            context.check_cancelled()
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        context.check_cancelled()
        return {"done": True, "seconds": seconds}

    def on_close(self) -> None:
        pass
