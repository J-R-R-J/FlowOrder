from __future__ import annotations

import json
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import render_template


@register
class PromptTemplateNode(BaseNode):
    type_name = "prompt_template"
    cacheable = True
    display_name = "提示词模板"
    description = "把变量、上游输入和系统角色组合成结构化提示词。"
    category = "AI 模型"
    icon = "⌘"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("text", "string", "提示词"),
        PortSpec("messages", "array", "消息"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "role": {"type": "string", "title": "角色", "default": "你是一个专业的 Agent，善于把复杂任务拆成可验证的步骤。"},
            "template": {"type": "string", "title": "提示词内容", "format": "textarea", "default": ""},
            "append_input": {"type": "boolean", "title": "自动附加完整输入 JSON", "default": False},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        text = render_template(str(self.params.get("template") or ""), inputs)
        if not text.strip():
            payload = inputs.get("input")
            text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=2)
        if self.params.get("append_input"):
            payload = inputs.get("input")
            text += "\n\n<context>\n" + json.dumps(payload, ensure_ascii=False, indent=2) + "\n</context>"
        role = str(self.params.get("role") or "").strip()
        messages = []
        if role:
            messages.append({"role": "system", "content": role})
        messages.append({"role": "user", "content": text})
        context.log("", f"已生成提示词（{len(text)} 字）", "info")
        return {"text": text, "messages": messages, "role": role, "length": len(text)}
