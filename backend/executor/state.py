"""每次运行的独立状态与有界运行历史。"""

from __future__ import annotations

import threading
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Literal

from ..util import json_safe, now_iso

RunStatus = Literal["queued", "running", "success", "failed", "cancelled"]


@dataclass
class WorkflowRunState:
    run_id: str
    template_id: str
    template_name: str
    variables: dict[str, Any] = field(default_factory=dict)
    status: RunStatus = "queued"
    node_states: dict[str, str] = field(default_factory=dict)
    node_outputs: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    created_at: str = field(default_factory=now_iso)
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: int | None = None
    logs: deque = field(default_factory=lambda: deque(maxlen=500))
    cancel_event: threading.Event = field(default_factory=threading.Event)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def log(self, level: str, message: str, node_id: str = "") -> dict[str, Any]:
        entry = {
            "ts": now_iso(),
            "level": level,
            "message": str(message)[:4000],
            "node_id": node_id,
        }
        with self.lock:
            self.logs.append(entry)
        return entry

    def mark_started(self) -> None:
        with self.lock:
            self.status = "running"
            self.started_at = now_iso()

    def mark_finished(self, status: RunStatus, error: str | None = None) -> None:
        with self.lock:
            self.status = status
            self.error = error
            self.finished_at = now_iso()
            if self.started_at:
                try:
                    from datetime import datetime

                    start = datetime.fromisoformat(self.started_at)
                    self.duration_ms = int(
                        (datetime.fromisoformat(self.finished_at) - start).total_seconds()
                        * 1000
                    )
                except (TypeError, ValueError):
                    self.duration_ms = None

    def public(self, *, include_logs: bool = False) -> dict[str, Any]:
        with self.lock:
            data: dict[str, Any] = {
                "run_id": self.run_id,
                "template_id": self.template_id,
                "template_name": self.template_name,
                "status": self.status,
                "node_states": dict(self.node_states),
                "node_outputs": json_safe(self.node_outputs, max_str=8000),
                "result": json_safe(self.result, max_str=8000),
                "error": self.error,
                "created_at": self.created_at,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "duration_ms": self.duration_ms,
                "variables": json_safe(self.variables, max_str=2000),
            }
            if include_logs:
                data["logs"] = list(self.logs)
            return data


class RunStore:
    def __init__(self, max_runs: int = 50, log_limit: int = 500) -> None:
        self.max_runs = max(5, int(max_runs))
        self.log_limit = max(50, int(log_limit))
        self._runs: OrderedDict[str, WorkflowRunState] = OrderedDict()
        self._lock = threading.RLock()

    def create(
        self,
        *,
        run_id: str,
        template_id: str,
        template_name: str,
        variables: dict[str, Any],
        node_states: dict[str, str],
    ) -> WorkflowRunState:
        state = WorkflowRunState(
            run_id=run_id,
            template_id=template_id,
            template_name=template_name,
            variables=variables,
            node_states=dict(node_states),
        )
        state.logs = deque(maxlen=self.log_limit)
        with self._lock:
            self._runs[run_id] = state
            self._prune_locked()
        return state

    def get(self, run_id: str) -> WorkflowRunState | None:
        with self._lock:
            return self._runs.get(run_id)

    def list(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            states = list(self._runs.values())[-max(1, min(limit, 100)) :]
        return [state.public() for state in reversed(states)]

    def remove(self, run_id: str) -> None:
        with self._lock:
            self._runs.pop(run_id, None)

    def _prune_locked(self) -> None:
        while len(self._runs) > self.max_runs:
            victim = None
            for run_id, state in self._runs.items():
                if state.status in ("success", "failed", "cancelled"):
                    victim = run_id
                    break
            if victim is None:
                break
            self._runs.pop(victim, None)

    def count(self) -> int:
        with self._lock:
            return len(self._runs)
