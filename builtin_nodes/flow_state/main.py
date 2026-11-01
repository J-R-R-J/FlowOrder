from __future__ import annotations

import copy
import json
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.node_utils import parse_json, render_template


def _maybe_json(value: str, enabled: bool) -> Any:
    if not enabled:
        return value
    try:
        return json.loads(value)
    except ValueError:
        return value


@register
class FlowStateNode(BaseNode):
    type_name = "flow_state"
    display_name = "流程状态"
    description = "在当前运行内共享键值状态。"
    category = "数据"
    icon = "◫"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [
        PortSpec("value", "any", "值"),
        PortSpec("state", "dict", "状态快照"),
        PortSpec("found", "boolean", "是否存在"),
        PortSpec("key", "string", "键"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "title": "操作", "enum": ["set", "get", "delete", "list", "clear"], "default": "set"},
            "key": {"type": "string", "title": "键名", "default": "result"},
            "value": {"type": "string", "title": "写入值", "format": "textarea", "default": "{{input}}"},
            "default": {"type": "string", "title": "读取默认值", "default": ""},
            "parse_json": {"type": "boolean", "title": "解析 JSON", "default": True},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        state = getattr(context, "flow_state", None)
        lock = getattr(context, "flow_state_lock", None)
        if state is None:
            state = {}
            context.flow_state = state

        mode = str(self.params.get("mode") or "set").lower()
        key = render_template(str(self.params.get("key") or ""), inputs).strip()
        parse = bool(self.params.get("parse_json", True))
        value: Any = None
        found = False

        def _run() -> None:
            nonlocal value, found
            if mode == "set":
                if not key:
                    raise ValueError("set 操作需要填写键名")
                raw = render_template(str(self.params.get("value") or ""), inputs)
                value = _maybe_json(raw, parse)
                state[key] = value
                found = True
            elif mode == "get":
                if not key:
                    raise ValueError("get 操作需要填写键名")
                found = key in state
                value = copy.deepcopy(state.get(key))
                if not found:
                    value = _maybe_json(str(self.params.get("default") or ""), parse)
            elif mode == "delete":
                if not key:
                    raise ValueError("delete 操作需要填写键名")
                found = key in state
                value = state.pop(key, None)
            elif mode == "list":
                value = copy.deepcopy(state)
                found = bool(state)
            elif mode == "clear":
                state.clear()
                value = {}
                found = True
            else:
                raise ValueError(f"未知流程状态操作：{mode}")

        if lock is not None:
            with lock:
                _run()
        else:
            _run()
        snapshot = copy.deepcopy(state)
        context.log("", f"流程状态 {mode} · {key or '全部'} · {len(snapshot)} 个键", "debug")
        return {
            "value": value,
            "state": snapshot,
            "found": found,
            "key": key,
        }
