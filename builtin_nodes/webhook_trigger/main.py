from __future__ import annotations

from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.util import now_iso


@register
class WebhookTriggerNode(BaseNode):
    type_name = "webhook_trigger"
    display_name = "Webhook 触发"
    description = "外部 POST /api/webhooks/<secret> 时启动流程，并把请求 JSON 作为变量传入。"
    category = "触发"
    icon = "⇢"
    input_ports = []
    output_ports = [
        PortSpec("trigger", "any", "触发信息"),
        PortSpec("payload", "any", "请求数据"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "enabled": {"type": "boolean", "title": "启用", "default": True},
            "secret": {
                "type": "string",
                "title": "Webhook 密钥（URL 路径）",
                "default": "",
            },
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        variables = getattr(context, "variables", {}) or {}
        payload = variables.get("payload")
        if payload is None:
            payload = {
                key: value
                for key, value in variables.items()
                if key not in {"trigger", "triggered_at"}
            }
        info = {
            "type": "webhook",
            "fired_at": now_iso(),
            "manual": not bool(variables.get("triggered_at")),
        }
        context.log("", "Webhook 触发入口已通过", "info")
        return {"trigger": info, "payload": payload}
