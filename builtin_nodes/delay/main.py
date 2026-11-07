from __future__ import annotations

import math
import time
from typing import Any

from backend.node_base import BaseNode, PortSpec, register


@register
class DelayNode(BaseNode):
    type_name = "delay"
    display_name = "等待"
    description = "按秒等待，期间可被取消；支持上游动态传入等待时间。"
    category = "工具"
    icon = "◷"
    input_ports = [
        PortSpec("input", "any", "输入"),
        PortSpec("wait_time", "number", "等待时间", multiple=False),
    ]
    output_ports = [PortSpec("done", "boolean", "完成")]
    params_schema = {
        "type": "object",
        "properties": {
            "seconds": {
                "type": "number",
                "title": "预设等待秒数",
                "default": 1,
                "minimum": 0,
                "maximum": 86400,
            },
            "unit": {
                "type": "string",
                "title": "上游数值单位",
                "enum": ["seconds", "milliseconds"],
                "default": "seconds",
            },
            "max_seconds": {
                "type": "number",
                "title": "最大等待阈值（秒）",
                "default": 3600,
                "minimum": 1,
                "maximum": 86400,
            },
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        preset = self._preset_seconds()
        max_seconds = self._max_seconds()
        raw = inputs.get("wait_time")
        source = "预设值"
        invalid = False
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            seconds = preset
        else:
            try:
                value = float(raw)
                if not math.isfinite(value) or value < 0:
                    raise ValueError
            except (TypeError, ValueError):
                invalid = True
                seconds = preset
            else:
                seconds = value / 1000.0 if self._unit() == "milliseconds" else value
                source = "上游"

        clamped = seconds > max_seconds
        if clamped:
            seconds = max_seconds
        if invalid:
            context.log("", f"上游等待时间无效，回退到预设 {preset:g} 秒", "warning")
        if clamped:
            context.log("", f"上游等待时间超过阈值，已截断为 {max_seconds:g} 秒", "warning")
        context.log("", f"等待 {seconds:g} 秒（来源：{source}）", "info")

        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            context.check_cancelled()
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        context.check_cancelled()
        return {
            "done": True,
            "seconds": seconds,
            "source": "upstream" if source == "上游" else "preset",
            "clamped": clamped,
        }

    def _preset_seconds(self) -> float:
        try:
            value = float(self.params.get("seconds", 1))
        except (TypeError, ValueError):
            return 1.0
        if not math.isfinite(value) or value < 0:
            return 1.0
        return value

    def _max_seconds(self) -> float:
        try:
            value = float(self.params.get("max_seconds", 3600))
        except (TypeError, ValueError):
            return 3600.0
        if not math.isfinite(value) or value <= 0:
            return 3600.0
        return min(value, 86400.0)

    def _unit(self) -> str:
        return "milliseconds" if str(self.params.get("unit") or "seconds") == "milliseconds" else "seconds"

    def on_close(self) -> None:
        pass
