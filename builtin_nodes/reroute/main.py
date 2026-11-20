from __future__ import annotations

from typing import Any

from backend.node_base import BaseNode, PortSpec, register


@register
class RerouteNode(BaseNode):
    type_name = "reroute"
    cacheable = True
    display_name = "转接点"
    description = "把上游数据原样转到下游，用于整理长连线；不修改数据。"
    category = "基础"
    icon = "•"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [PortSpec("output", "any", "输出")]

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        return {"output": inputs.get("input")}
