from __future__ import annotations

import time
from typing import Any

from backend.node_base import BaseNode, PortSpec, register
from backend.util import json_safe


@register
class DetectorNode(BaseNode):
    type_name = "detector"
    display_name = "侦测器"
    description = "一对一侦测指定节点是否工作；输入端口只接一根线，输出工作状态、节点状态与详情。"
    category = "工具"
    icon = "◉"
    input_ports = [PortSpec("input", "any", "触发 / 输入", multiple=False)]
    output_ports = [
        PortSpec("working", "boolean", "是否工作"),
        PortSpec("status", "string", "节点状态"),
        PortSpec("detail", "dict", "详情"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "target": {
                "type": "string",
                "title": "侦测目标",
                "description": "填写节点 ID 或显示名称；留空则侦测直接上游节点。",
                "default": "",
            },
            "wait": {
                "type": "boolean",
                "title": "等待目标结束",
                "description": "目标尚未结束时最多等待 timeout 秒；不要指向自己的下游节点。",
                "default": True,
            },
            "timeout": {"type": "number", "title": "等待上限（秒）", "default": 10, "minimum": 0.5, "maximum": 120},
            "expected": {
                "type": "string",
                "title": "判定为工作的状态",
                "enum": ["success", "not_failed", "running"],
                "default": "success",
            },
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        target = str(self.params.get("target") or "").strip()
        if not target:
            target = self._default_target(inputs)
        if not target:
            raise ValueError("请指定要侦测的节点，或把侦测器接在目标节点之后")

        target_id = self._resolve_target(target, context)
        if target_id == str(getattr(self, "_flow_node_id", "") or ""):
            raise ValueError("侦测器不能侦测自己")

        expected = str(self.params.get("expected") or "success")
        wait = bool(self.params.get("wait", True))
        timeout = max(0.5, min(120.0, float(self.params.get("timeout") or 10)))
        deadline = time.monotonic() + timeout
        started = time.monotonic()
        status = "idle"
        while True:
            status = str((getattr(context, "run_state", None).node_states or {}).get(target_id, "idle"))
            terminal = {"success", "failed", "skipped", "cancelled"}
            if status in terminal or not wait:
                break
            if time.monotonic() >= deadline:
                status = "timeout"
                break
            context.check_cancelled()
            time.sleep(0.05)

        waited_ms = int((time.monotonic() - started) * 1000)
        if expected == "running":
            working = status == "running"
        elif expected == "not_failed":
            working = status not in {"failed", "cancelled", "timeout", "idle"}
        else:
            working = status == "success"
        output = getattr(context, "node_outputs", {}).get(target_id)
        label = (getattr(context, "node_labels", {}) or {}).get(target_id, target)
        detail = {
            "target": target_id,
            "label": label,
            "status": status,
            "expected": expected,
            "waited_ms": waited_ms,
            "output": json_safe(output, max_str=1200),
        }
        context.log(
            "",
            f"侦测 {label}（{target_id}）：{status} → {'工作' if working else '未工作'}",
            "info" if working else "warning",
        )
        return {"working": bool(working), "status": status, "detail": detail}

    @staticmethod
    def _default_target(inputs: dict[str, Any]) -> str:
        for key in inputs:
            if key != "input" and not key.startswith("_"):
                return str(key)
        return ""

    @staticmethod
    def _resolve_target(target: str, context: Any) -> str:
        defs = getattr(context, "node_defs", {}) or {}
        labels = getattr(context, "node_labels", {}) or {}
        if target in defs:
            return target
        for node_id, label in labels.items():
            if str(label) == target:
                return node_id
        lowered = target.lower()
        for node_id, label in labels.items():
            if str(label).lower() == lowered:
                return node_id
        raise ValueError(f"找不到要侦测的节点：{target}")
