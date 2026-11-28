"""运行调度：并发闸门 + 后台线程执行。"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from ..config import ExecutorConfig
from ..registry import NodeRegistry
from ..util import new_id, now_iso
from ..ws.manager import ConnectionManager
from .engine import WorkflowExecutor
from .state import RunStore, WorkflowRunState

log = logging.getLogger("floworder.runs")


class RunService:
    def __init__(
        self,
        *,
        registry: NodeRegistry,
        config: ExecutorConfig,
        broadcaster: ConnectionManager,
        store: RunStore,
        services: dict[str, Any] | None = None,
        resolver: Any = None,
        plugin_spec: Any = None,
    ) -> None:
        self.registry = registry
        self.config = config
        self.broadcaster = broadcaster
        self.store = store
        self.executor = WorkflowExecutor(
            registry,
            config,
            broadcaster,
            services,
            resolver=resolver,
            plugin_spec=plugin_spec,
        )
        self._semaphore = asyncio.Semaphore(config.max_concurrent_runs)
        self._tasks: set[asyncio.Task] = set()
        self._runs: dict[str, WorkflowRunState] = {}

    async def start(
        self,
        template: dict[str, Any],
        variables: dict[str, Any] | None = None,
        target_node: str | None = None,
    ) -> WorkflowRunState:
        if target_node:
            from ..schema import filter_to_node

            template = filter_to_node(template, target_node)
        run_id = new_id("run-")
        template_id = str(template.get("id") or "inline")
        name = str(template.get("name") or template_id)
        merged_vars = dict(template.get("variables") or {})
        merged_vars.update(variables or {})
        node_states = {
            str(node.get("id")): "queued" for node in template.get("nodes", [])
        }
        state = self.store.create(
            run_id=run_id,
            template_id=template_id,
            template_name=name,
            variables=merged_vars,
            node_states=node_states,
        )
        state.log("info", f"已排队：{name}")
        self._runs[run_id] = state
        await self.broadcaster.broadcast(
            {
                "type": "run_status",
                "run_id": run_id,
                "status": "queued",
                "template_name": name,
                "ts": now_iso(),
            }
        )
        task = asyncio.create_task(
            self._run(template, state), name=f"flow-run-{run_id[:8]}"
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return state

    async def _run(self, template: dict[str, Any], state: WorkflowRunState) -> None:
        try:
            async with self._semaphore:
                if state.cancel_event.is_set():
                    state.mark_finished("cancelled", "运行已取消")
                    await self.broadcaster.broadcast(
                        {
                            "type": "run_status",
                            "run_id": state.run_id,
                            "status": "cancelled",
                            "error": "运行已取消",
                            "ts": now_iso(),
                        }
                    )
                    return
                await asyncio.to_thread(self.executor.execute, template, state)
        except asyncio.CancelledError:
            state.mark_finished("cancelled", "服务关闭，运行被取消")
            raise
        except BaseException as exc:
            log.exception("运行 %s 异常", state.run_id)
            state.mark_finished("failed", f"{type(exc).__name__}: {exc}")
            self.broadcaster.broadcast_threadsafe(
                {
                    "type": "run_status",
                    "run_id": state.run_id,
                    "status": "failed",
                    "error": state.error,
                    "ts": now_iso(),
                }
            )

    def cancel(self, run_id: str) -> WorkflowRunState | None:
        state = self.store.get(run_id)
        if state is None:
            return None
        state.cancel_event.set()
        state.log("warning", "已请求取消运行")
        self.broadcaster.broadcast_threadsafe(
            {
                "type": "run_status",
                "run_id": run_id,
                "status": "cancelling",
                "ts": now_iso(),
            }
        )
        return state

    async def shutdown(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        for state in list(self._runs.values()):
            state.cancel_event.set()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        self._runs.clear()
