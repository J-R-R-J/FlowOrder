from __future__ import annotations

import time
from typing import Any

from backend.node_base import BaseNode, PortSpec, register


@register
class BroadcastReceiveNode(BaseNode):
    type_name = "broadcast_receive"
    display_name = "接收广播"
    description = "监听一个具名广播并触发下游；接收端独立冷却，冷却期数据包直接丢弃。"
    category = "数据"
    icon = "📥"
    deferred_start = True
    input_ports = []
    output_ports = [
        PortSpec("data", "any", "广播内容"),
        PortSpec("packets", "array", "数据包"),
        PortSpec("count", "integer", "接收数量"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "title": "绑定广播名称",
                "description": "一个接收端只监听一个发送端名称；多个接收端可以监听同一个名称。",
                "default": "main",
            },
            "mode": {
                "type": "string",
                "title": "接收方式",
                "enum": ["collect", "first"],
                "description": "collect 收集本次发送窗口内的数据包；first 收到第一个立即触发。",
                "default": "collect",
            },
            "timeout": {
                "type": "number",
                "title": "最长等待（秒）",
                "description": "发送端结束后会立即收尾；没有发送端时最多等待这么久。",
                "default": 15,
                "minimum": 0.5,
                "maximum": 300,
            },
            "max_packets": {
                "type": "integer",
                "title": "最多接收包数",
                "default": 50,
                "minimum": 1,
                "maximum": 500,
            },
            "require": {
                "type": "boolean",
                "title": "未收到广播时失败",
                "description": "关闭时未收到广播会跳过下游，而不是让运行失败。",
                "default": False,
            },
        },
        "required": ["name"],
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        name = str(self.params.get("name") or "").strip()
        if not name:
            raise ValueError("广播名称不能为空")
        mode = str(self.params.get("mode") or "collect")
        timeout = max(0.5, min(300.0, float(self.params.get("timeout") or 15)))
        max_packets = max(1, min(500, int(self.params.get("max_packets") or 50)))
        deadline = time.monotonic() + timeout
        cursor = 0
        accepted: list[dict[str, Any]] = []
        dropped = 0
        next_allowed = 0.0
        closed = False
        timed_out = False

        while True:
            context.check_cancelled()
            packets, closed = context.broadcast_bus.snapshot(name)
            now = time.monotonic()
            while cursor < len(packets):
                packet = packets[cursor]
                cursor += 1
                if now < next_allowed:
                    dropped += 1
                    continue
                accepted.append(packet)
                next_allowed = now + max(0.0, float(packet.get("duration") or 0.0))
                if mode == "first" or len(accepted) >= max_packets:
                    break
            if accepted and (mode == "first" or len(accepted) >= max_packets):
                break
            if closed:
                break
            if now >= deadline:
                timed_out = True
                break
            context.broadcast_bus.wait(name, cursor, min(0.2, max(0.0, deadline - now)))

        if accepted:
            data = accepted[-1].get("data")
            context.log(
                "",
                f"广播「{name}」接收 {len(accepted)} 包，冷却丢弃 {dropped} 包",
                "info",
            )
            return {
                "data": data,
                "packets": accepted,
                "count": len(accepted),
                "dropped": dropped,
                "name": name,
                "closed": closed,
                "timed_out": timed_out,
            }

        if bool(self.params.get("require", False)):
            raise ValueError(f"等待 {timeout:g} 秒仍未收到广播「{name}」")
        context.log("", f"广播「{name}」未收到数据，下游跳过", "warning")
        return {
            "_active_ports": [],
            "data": None,
            "packets": [],
            "count": 0,
            "dropped": dropped,
            "name": name,
            "closed": closed,
            "timed_out": timed_out,
        }
