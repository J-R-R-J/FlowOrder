"""per-run 上下文：运行数据只放这里，不放在插件实例上。"""

from __future__ import annotations

import threading
import time
from typing import Any

from ..util import json_safe, now_iso
from ..ws.manager import ConnectionManager
from .broadcast import BroadcastBus
from .state import WorkflowRunState


class RunContext:
    def __init__(
        self,
        *,
        run_id: str,
        template_id: str,
        variables: dict[str, Any],
        cancel_event: threading.Event,
        node_timeout: float,
        broadcaster: ConnectionManager,
        run_state: WorkflowRunState,
        services: dict[str, Any] | None = None,
    ) -> None:
        self.run_id = run_id
        self.template_id = template_id
        self.variables = dict(variables or {})
        self.node_outputs: dict[str, Any] = {}
        self.cancel_event = cancel_event
        self.node_timeout = max(1.0, float(node_timeout))
        self.broadcaster = broadcaster
        self.run_state = run_state
        self.services = services or {}
        self.started_monotonic = time.monotonic()
        # 本次运行共享的 Flow State；节点可用 flow_state 读写。
        self.flow_state: dict[str, Any] = {}
        self.flow_state_lock = threading.RLock()
        # 本次运行内的广播总线；接收端可以独立冷却、丢弃冷却期数据包。
        self.broadcast_bus = BroadcastBus()
        # 模板节点定义与显示名，供侦测器按 ID / 名称定位目标。
        self.node_defs: dict[str, dict[str, Any]] = {}
        self.node_labels: dict[str, str] = {}

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def check_cancelled(self) -> None:
        if self.cancel_event.is_set():
            from ..node_base import CancelledError

            raise CancelledError("运行已取消")

    def set_output(self, node_id: str, output: dict[str, Any]) -> dict[str, Any]:
        safe = json_safe(output, max_str=8000)
        self.node_outputs[node_id] = safe
        return safe

    def emit_node(self, node_id: str, status: str, **extra: Any) -> None:
        payload: dict[str, Any] = {
            "type": "node_status",
            "run_id": self.run_id,
            "node_id": node_id,
            "status": status,
            "ts": now_iso(),
        }
        for key, value in extra.items():
            if key == "output":
                payload[key] = json_safe(value, max_str=2000)
            elif key == "error" and value is not None:
                payload[key] = str(value)[:4000]
            else:
                payload[key] = json_safe(value, max_str=2000)
        self.broadcaster.broadcast_threadsafe(payload)

    def emit_run(self, **extra: Any) -> None:
        payload: dict[str, Any] = {
            "type": "run_status",
            "run_id": self.run_id,
            "ts": now_iso(),
        }
        payload.update(extra)
        self.broadcaster.broadcast_threadsafe(payload)

    def log(self, node_id: str, message: str, level: str = "info") -> None:
        entry = self.run_state.log(level, message, node_id)
        self.broadcaster.broadcast_threadsafe(
            {
                "type": "log",
                "run_id": self.run_id,
                "node_id": node_id,
                "level": entry["level"],
                "message": entry["message"],
                "ts": entry["ts"],
            }
        )
