from __future__ import annotations

from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json, render_template


@register
class EndNode(BaseNode):
    type_name = "end"
    display_name = "结束"
    description = "流程出口。收集上游输出作为本次运行的结果。"
    category = "基础"
    icon = "■"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [PortSpec("final", "any", "最终结果")]
    params_schema = {
        "type": "object",
        "properties": {
            "keep_input": {
                "type": "boolean",
                "title": "保留上游结构",
                "description": "开启时保留完整输入，关闭时尽量解包为单个值。",
                "default": True,
            }
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        value: Any = inputs.get("input", inputs)
        if not self.params.get("keep_input", True) and isinstance(value, dict):
            if len(value) == 1:
                value = next(iter(value.values()))
        declared = parse_json(self.params.get("outputs"), {})
        rendered: dict[str, Any] = {}
        if isinstance(declared, dict):
            for key, template in declared.items():
                if isinstance(template, str):
                    rendered[str(key)] = render_template(template, inputs)
                else:
                    rendered[str(key)] = template
        context.log("", "流程到达结束节点", "info")
        result: dict[str, Any] = {"final": value}
        if rendered:
            result["outputs"] = rendered
            result.update(rendered)
        return result

    def on_close(self) -> None:
        pass
