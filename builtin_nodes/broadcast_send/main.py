from __future__ import annotations

from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import pick_path, render_template


@register
class BroadcastSendNode(BaseNode):
    type_name = "broadcast_send"
    display_name = "发送广播"
    description = "把上游数据或 true 信号发送到具名广播频道；只有输入端口，没有输出端口。"
    category = "数据"
    icon = "📡"
    broadcast_sender = True
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = []
    params_schema = {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "title": "广播名称",
                "description": "接收端必须绑定同一个名称；不同发送端请使用不同名称。",
                "default": "main",
            },
            "data_path": {
                "type": "string",
                "title": "广播内容路径",
                "description": "留空发送整个输入；例如 payload 或 input.text。",
                "default": "",
            },
            "content": {
                "type": "string",
                "title": "内容模板（可选）",
                "description": "填写后优先于广播内容路径，支持 {{input.text}}。",
                "format": "textarea",
                "default": "",
            },
            "duration": {
                "type": "number",
                "title": "顺延时长（秒）",
                "description": "接收端首次触发后的独立冷却时长；0 表示瞬时广播。",
                "default": 0,
                "minimum": 0,
                "maximum": 3600,
            },
            "duration_field": {
                "type": "string",
                "title": "动态时长路径",
                "description": "从上游取数值覆盖顺延时长，例如 payload.seconds；空值回退到 0 秒。",
                "default": "",
            },
            "split": {
                "type": "boolean",
                "title": "数组拆分为多个数据包",
                "description": "开启后上游数组的每一项按顺序发送，发送端没有冷却。",
                "default": False,
            },
        },
        "required": ["name"],
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        name_template = str(self.params.get("name") or "").strip()
        name = render_template(name_template, inputs).strip()
        if not name:
            raise ValueError("广播名称不能为空")

        content_template = str(self.params.get("content") or "")
        if content_template.strip():
            payload: Any = render_template(content_template, inputs)
        else:
            path = str(self.params.get("data_path") or "").strip()
            payload = self._pick(inputs, path) if path else inputs.get("input", inputs)
        if payload is None:
            payload = True

        duration = self._duration(inputs)
        if bool(self.params.get("split", False)) and isinstance(payload, list):
            packets = payload
        else:
            packets = [payload]

        sent: list[dict[str, Any]] = []
        for item in packets:
            sent.append(
                context.broadcast_bus.publish(
                    name,
                    item,
                    duration=duration,
                    sender=str(getattr(self, "_flow_node_id", "") or ""),
                )
            )
            context.log("", f"广播「{name}」已发送（时长 {duration:g}s）", "debug")
        return {
            "name": name,
            "count": len(sent),
            "duration": duration,
            "packets": sent,
        }

    def _duration(self, inputs: dict[str, Any]) -> float:
        field = str(self.params.get("duration_field") or "").strip()
        if field:
            raw = self._pick(inputs, field)
            if raw is not None and str(raw).strip() != "":
                try:
                    return max(0.0, min(3600.0, float(raw)))
                except (TypeError, ValueError):
                    pass
        raw = self.params.get("duration")
        if raw is None or str(raw).strip() == "":
            return 0.0
        try:
            return max(0.0, min(3600.0, float(raw)))
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _pick(inputs: dict[str, Any], path: str) -> Any:
        value = pick_path(inputs, path, None)
        if value is None and isinstance(inputs.get("input"), dict):
            value = pick_path(inputs["input"], path, None)
        return value
