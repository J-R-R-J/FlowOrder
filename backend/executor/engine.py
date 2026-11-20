"""DAG 执行引擎。

- 先做结构校验与环检测，再按就绪队列推进；
- 每次运行独立的 RunContext / 线程池，不跨运行共享；
- 节点失败支持 abort / continue 两种策略；
- 节点输出经 ``json_safe`` 截断后才进入内存、日志和 WebSocket。
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Any

from ..config import ExecutorConfig
from ..node_base import BaseNode, CancelledError, NodeTimeoutError
from ..node_cache import cache_key, shared_cache
from ..port_types import is_compatible
from ..registry import NodeRegistry
from ..schema import validate_template
from ..util import json_safe, now_iso
from ..ws.manager import ConnectionManager
from .context import RunContext
from .state import WorkflowRunState

log = logging.getLogger("floworder.executor")


def _port_spec(cls: Any, direction: str, name: Any) -> Any:
    if cls is None or not name:
        return None
    for port in getattr(cls, direction, ()) or ():
        if getattr(port, "name", None) == name:
            return port
    return None

_VAR_RE = re.compile(r"\{\{\s*(?:vars?\.)?([A-Za-z_][\w.]*)\s*\}\}")
_ENV_RE = re.compile(r"\{\{\s*env\.([A-Za-z_][\w]*)\s*\}\}")
_ENV2_RE = re.compile(r"\$\{ENV:([A-Za-z_][\w]*)\}")


def _active_ports_of(output: Any) -> set[str] | None:
    """分支节点可通过 ``_active_ports`` 声明本次只激活哪些出边。"""
    if not isinstance(output, dict):
        return None
    raw = output.get("_active_ports")
    if raw is None:
        return None
    if isinstance(raw, str):
        return {raw}
    if isinstance(raw, (list, tuple, set)):
        return {str(item) for item in raw if str(item)}
    return None


def _interpolate(value: Any, variables: dict[str, Any]) -> Any:
    """替换参数中的 {{var}} / {{env.NAME}}；只处理字符串，递归容器。"""
    if isinstance(value, str):
        def env_replace(match: re.Match[str]) -> str:
            return os.environ.get(match.group(1), "")

        text = _ENV_RE.sub(env_replace, value)
        text = _ENV2_RE.sub(env_replace, text)

        def var_replace(match: re.Match[str]) -> str:
            path = match.group(1)
            current: Any = variables
            for part in path.split("."):
                if isinstance(current, dict) and part in current:
                    current = current[part]
                else:
                    return match.group(0)
            return str(current)

        return _VAR_RE.sub(var_replace, text)
    if isinstance(value, list):
        return [_interpolate(item, variables) for item in value]
    if isinstance(value, dict):
        return {str(key): _interpolate(item, variables) for key, item in value.items()}
    return value


class WorkflowExecutor:
    def __init__(
        self,
        registry: NodeRegistry,
        config: ExecutorConfig,
        broadcaster: ConnectionManager,
        services: dict[str, Any] | None = None,
        resolver: Any = None,
    ) -> None:
        self.registry = registry
        # resolver 允许插件懒加载：默认直接用注册表，应用运行期传入
        # PluginLoader.resolve，第一次执行到某类节点时才导入插件。
        self.resolve = resolver or registry.get
        self.config = config
        self.broadcaster = broadcaster
        self.services = services or {}

    # ------------------------------------------------------------------
    def execute(self, template: dict[str, Any], state: WorkflowRunState) -> dict[str, Any]:
        template, errors, warnings = validate_template(template, require_nodes=True)
        if errors or template is None:
            return self._fail(state, "模板校验失败：" + "；".join(errors or ["未知错误"]))

        nodes = {node["id"]: node for node in template["nodes"]}
        state.node_states = {node_id: "idle" for node_id in nodes}
        state.node_outputs = {}
        state.mark_started()
        ctx = RunContext(
            run_id=state.run_id,
            template_id=state.template_id,
            variables=state.variables,
            cancel_event=state.cancel_event,
            node_timeout=self.config.node_timeout,
            broadcaster=self.broadcaster,
            run_state=state,
            services=self.services,
        )
        ctx.node_defs = nodes
        ctx.node_labels = {
            node_id: str(node.get("label") or node["type"])
            for node_id, node in nodes.items()
        }
        ctx.emit_run(
            status="running",
            started_at=state.started_at,
            template_name=state.template_name,
        )
        for warning in warnings:
            ctx.log("", warning, "warning")

        unknown = [
            f"{node_id}（{node['type']}）"
            for node_id, node in nodes.items()
            if self.resolve(node["type"]) is None
        ]
        if unknown:
            return self._fail(
                state,
                "存在未注册的节点类型，无法执行：" + "，".join(unknown),
            )

        for edge in template["edges"]:
            source_cls = self.resolve(nodes[edge["source"]]["type"])
            target_cls = self.resolve(nodes[edge["target"]]["type"])
            source_port = _port_spec(source_cls, "output_ports", edge.get("source_port"))
            target_port = _port_spec(target_cls, "input_ports", edge.get("target_port"))
            if source_port is None or target_port is None:
                continue
            if not is_compatible(source_port.type, target_port.type):
                ctx.log(
                    "",
                    "端口类型不兼容："
                    f"{edge['source']}.{source_port.name}（{source_port.type}）→ "
                    f"{edge['target']}.{target_port.name}（{target_port.type}）",
                    "warning",
                )

        preds: dict[str, list[str]] = {node_id: [] for node_id in nodes}
        succs: dict[str, list[str]] = {node_id: [] for node_id in nodes}
        pred_edges: dict[str, list[dict[str, Any]]] = {node_id: [] for node_id in nodes}
        for edge in template["edges"]:
            preds[edge["target"]].append(edge["source"])
            succs[edge["source"]].append(edge["target"])
            pred_edges[edge["target"]].append(edge)

        statuses: dict[str, str] = {node_id: "idle" for node_id in nodes}
        pending: set[str] = set(nodes)
        scheduled: set[str] = set()
        ready: deque[str] = deque()
        running: dict[Any, str] = {}
        failed_nodes: list[str] = []
        # switch 等分支节点输出 ``_active_ports``，只激活命中的出边。
        active_ports: dict[str, set[str] | None] = {}
        active_edges: set[str] = set()
        aborted = False
        sender_ids = {
            node_id
            for node_id, node in nodes.items()
            if getattr(self.resolve(node["type"]), "broadcast_sender", False)
        }
        # 广播接收端会阻塞等待发送端；线程池上限按接收端数量增加，
        # 避免接收端等待时饿死发送端。普通节点仍以 node_workers 为基准。
        base_workers = max(1, min(self.config.node_workers, len(nodes) or 1))
        deferred_count = sum(
            1
            for node in nodes.values()
            if getattr(self.resolve(node["type"]), "deferred_start", False)
        )
        workers = max(1, min(32, base_workers + deferred_count))
        pool = ThreadPoolExecutor(
            max_workers=min(workers + 1, max(2, len(nodes) + 1)),
            thread_name_prefix=f"flow-{state.run_id[:6]}",
        )

        try:
            while pending or running:
                if state.cancel_event.is_set():
                    aborted = aborted or bool(failed_nodes)
                    break

                # 1) 传播跳过，收集就绪节点
                changed = True
                terminal_states = {"success", "failed", "skipped", "cancelled"}
                while changed:
                    changed = False
                    for node_id in list(pending):
                        if node_id in scheduled:
                            continue
                        parent_states = [statuses[parent] for parent in preds[node_id]]
                        if not parent_states:
                            pending.discard(node_id)
                            scheduled.add(node_id)
                            ready.append(node_id)
                            changed = True
                        elif any(item not in terminal_states for item in parent_states):
                            # 还有父节点在运行/排队，等它完成。
                            continue
                        elif any(item == "success" for item in parent_states):
                            # 分支合并：只要求至少一条命中分支成功；
                            # 被 _active_ports 跳过的兄弟分支不应拖累汇合节点。
                            incoming = pred_edges[node_id]
                            matched = []
                            for edge in incoming:
                                source_id = str(edge["source"])
                                if statuses.get(source_id) != "success":
                                    continue
                                ports = active_ports.get(source_id)
                                source_port = str(edge.get("source_port") or "")
                                if ports is not None and source_port and source_port not in ports:
                                    continue
                                matched.append(edge)
                            if incoming and not matched:
                                pending.discard(node_id)
                                statuses[node_id] = "skipped"
                                state.node_states[node_id] = "skipped"
                                ctx.emit_node(
                                    node_id,
                                    "skipped",
                                    error="分支未命中，未执行",
                                )
                                changed = True
                                continue
                            for edge in matched:
                                active_edges.add(str(edge.get("id") or f"{edge['source']}->{edge['target']}"))
                            pending.discard(node_id)
                            scheduled.add(node_id)
                            ready.append(node_id)
                            changed = True
                        else:
                            # 所有父节点都失败/跳过：下游没有可用输入。
                            pending.discard(node_id)
                            statuses[node_id] = "skipped"
                            state.node_states[node_id] = "skipped"
                            ctx.emit_node(
                                node_id,
                                "skipped",
                                error="上游节点失败或跳过",
                            )
                            changed = True

                # 2) 提交可运行节点
                while ready and len(running) < workers:
                    if state.cancel_event.is_set():
                        break
                    node_id = ready.popleft()
                    if nodes[node_id].get("muted"):
                        statuses[node_id] = "skipped"
                        state.node_states[node_id] = "skipped"
                        ctx.emit_node(node_id, "skipped", error="节点已静音")
                        continue
                    statuses[node_id] = "running"
                    state.node_states[node_id] = "running"
                    ctx.emit_node(node_id, "running")
                    future = pool.submit(
                        self._execute_node,
                        nodes[node_id],
                        self._build_inputs(node_id, pred_edges, ctx, active_edges),
                        ctx,
                    )
                    running[future] = node_id

                if not running:
                    if not ready:
                        break
                    continue

                # 3) 等待任意节点完成（带 0.2s 超时以便响应取消）
                done, _ = wait(
                    running.keys(),
                    timeout=0.2,
                    return_when=FIRST_COMPLETED,
                )
                for future in done:
                    node_id = running.pop(future)
                    ok, output, error, duration_ms = self._future_result(future)
                    if ok:
                        statuses[node_id] = "success"
                        state.node_states[node_id] = "success"
                        active_ports[node_id] = _active_ports_of(output)
                        ctx.emit_node(
                            node_id,
                            "success",
                            duration_ms=duration_ms,
                            output=output,
                        )
                    else:
                        statuses[node_id] = "failed"
                        state.node_states[node_id] = "failed"
                        failed_nodes.append(node_id)
                        ctx.emit_node(
                            node_id,
                            "failed",
                            duration_ms=duration_ms,
                            error=error,
                        )
                        ctx.log(node_id, error or "节点执行失败", "error")
                        if self.config.on_error == "abort":
                            aborted = True
                            state.cancel_event.set()

                # 所有发送端都已结束时，关闭频道，让仍等待的接收端立即收尾。
                if sender_ids and all(
                    statuses[sender_id] in terminal_states for sender_id in sender_ids
                ):
                    ctx.broadcast_bus.close_all()

                if state.cancel_event.is_set():
                    aborted = aborted or bool(failed_nodes)
                    break

            # 4) 收尾：给运行中的节点一个短暂宽限，然后标记取消
            if running:
                done, not_done = wait(running.keys(), timeout=1.0)
                for future in done:
                    node_id = running.pop(future)
                    ok, output, error, duration_ms = self._future_result(future)
                    if ok:
                        statuses[node_id] = "success"
                        state.node_states[node_id] = "success"
                        active_ports[node_id] = _active_ports_of(output)
                        ctx.emit_node(
                            node_id, "success", duration_ms=duration_ms, output=output
                        )
                    else:
                        statuses[node_id] = "failed"
                        state.node_states[node_id] = "failed"
                        ctx.emit_node(
                            node_id, "failed", duration_ms=duration_ms, error=error
                        )
                for node_id in not_done:
                    running.pop(node_id, None)
                    statuses[node_id] = "cancelled"
                    state.node_states[node_id] = "cancelled"
                    ctx.emit_node(node_id, "cancelled", error="运行已取消")

            for node_id in pending:
                statuses[node_id] = "cancelled" if state.cancel_event.is_set() else "skipped"
                state.node_states[node_id] = statuses[node_id]
                ctx.emit_node(
                    node_id,
                    statuses[node_id],
                    error="运行已取消" if statuses[node_id] == "cancelled" else "未执行",
                )
            pending.clear()

            leaves = [node_id for node_id in nodes if not succs[node_id]]
            result = {
                node_id: ctx.node_outputs.get(node_id)
                for node_id in leaves
                if node_id in ctx.node_outputs
            }
            state.result = json_safe(result, max_str=8000)

            if state.cancel_event.is_set():
                final_status = "failed" if failed_nodes and aborted else "cancelled"
                error = (
                    "节点失败，已中止：" + "，".join(failed_nodes)
                    if final_status == "failed"
                    else "运行已取消"
                )
            elif failed_nodes:
                final_status = "failed"
                error = "节点失败：" + "，".join(failed_nodes)
            else:
                final_status = "success"
                error = None
            return self._finish(state, final_status, error, ctx)
        except BaseException as exc:
            log.exception("执行器异常")
            return self._fail(state, f"{type(exc).__name__}: {exc}")
        finally:
            ctx.broadcast_bus.close_all()
            pool.shutdown(wait=False, cancel_futures=True)

    # ------------------------------------------------------------------
    @staticmethod
    def _build_inputs(
        node_id: str,
        pred_edges: dict[str, list[dict[str, Any]]],
        ctx: RunContext,
        active_edges: set[str],
    ) -> dict[str, Any]:
        inputs: dict[str, Any] = {}
        edges = [
            edge
            for edge in (pred_edges.get(node_id) or [])
            if str(edge.get("id") or f"{edge['source']}->{edge['target']}") in active_edges
        ]
        for edge in edges:
            source = edge["source"]
            output = ctx.node_outputs.get(source, {})
            inputs[source] = output
            source_port = edge.get("source_port")
            if source_port:
                # 端口名不一定出现在输出字典里（例如开始节点的 trigger 端口
                # 承载整份 payload）；此时把整个输出传给目标端口。
                if isinstance(output, dict):
                    value = output.get(source_port, output)
                else:
                    value = output
                target_port = str(edge.get("target_port") or source_port)
                # 文件/历史这类端口允许一条边连一个对象；同一端口有多条边时
                # 聚合成数组，模型节点就能一次收到多个附件。
                if target_port in {"files", "history"} and target_port in inputs:
                    current = inputs[target_port]
                    if isinstance(current, list):
                        current.append(value)
                    else:
                        inputs[target_port] = [current, value]
                else:
                    inputs[target_port] = value
                inputs[str(source_port)] = value
        if len(edges) == 1:
            inputs["input"] = ctx.node_outputs.get(edges[0]["source"], {})
        return inputs

    def _execute_node(
        self, node: dict[str, Any], inputs: dict[str, Any], ctx: RunContext
    ) -> tuple[bool, Any, str | None, int]:
        start = time.perf_counter()
        cls = self.resolve(node["type"])
        if cls is None:
            return False, None, f"未注册的节点类型：{node['type']}", 0
        if node.get("bypassed"):
            ports = list(getattr(cls, "output_ports", ()) or ())
            value = inputs.get("input")
            if value is None:
                value = next(
                    (item for key, item in inputs.items() if not str(key).startswith("_")),
                    None,
                )
            output = {
                (getattr(port, "name", None) or "output"): value for port in ports
            } or {"output": value}
            return True, output, None, 0
        instance: BaseNode | None = None
        finished = threading.Event()
        try:
            params = _interpolate(node.get("params") or {}, ctx.variables)
            cache_key_value: str | None = None
            if node.get("cache") and getattr(cls, "cacheable", False):
                cache_key_value = cache_key(node["type"], params, inputs)
                if cache_key_value:
                    hit = shared_cache().get(cache_key_value)
                    if hit is not None:
                        safe = ctx.set_output(node["id"], hit)
                        ctx.run_state.node_outputs[node["id"]] = safe
                        return True, safe, None, int((time.perf_counter() - start) * 1000)
            instance = cls(**params)
            # 节点实例只服务本次调用；把节点 ID 放在实例上，避免并发线程
            # 共享 context 时互相覆盖。侦测器用它排除“侦测自己”。
            instance._flow_node_id = node["id"]
            ctx.check_cancelled()
            if self.config.node_timeout > 0:
                box: dict[str, Any] = {}

                def target() -> None:
                    try:
                        box["value"] = instance.run(inputs, ctx)  # type: ignore[union-attr]
                    except BaseException as exc:  # 交给调用线程判断
                        box["error"] = exc
                    finally:
                        finished.set()

                thread = threading.Thread(
                    target=target,
                    name=f"flow-node-{node['id']}",
                    daemon=True,
                )
                thread.start()
                thread.join(self.config.node_timeout)
                if thread.is_alive():
                    raise NodeTimeoutError(
                        f"节点超过 {self.config.node_timeout:g} 秒未完成"
                    )
                if "error" in box:
                    raise box["error"]
                output = box.get("value", {})
            else:
                output = instance.run(inputs, ctx)
                finished.set()
            if output is None:
                output = {}
            if not isinstance(output, dict):
                output = {"result": output}
            safe = ctx.set_output(node["id"], output)
            ctx.run_state.node_outputs[node["id"]] = safe
            if cache_key_value:
                shared_cache().set(cache_key_value, safe)
            duration = int((time.perf_counter() - start) * 1000)
            return True, safe, None, duration
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            duration = int((time.perf_counter() - start) * 1000)
            message = f"{type(exc).__name__}: {exc}"
            return False, None, message, duration
        finally:
            if instance is not None and finished.is_set():
                try:
                    instance.teardown()
                except Exception:
                    log.exception("节点 %s 清理失败", node["id"])

    @staticmethod
    def _future_result(future: Any) -> tuple[bool, Any, str | None, int]:
        try:
            return future.result()
        except BaseException as exc:
            return False, None, f"{type(exc).__name__}: {exc}", 0

    # ------------------------------------------------------------------
    def _fail(self, state: WorkflowRunState, message: str) -> dict[str, Any]:
        state.log("error", message)
        state.mark_finished("failed", message)
        self.broadcaster.broadcast_threadsafe(
            {
                "type": "run_status",
                "run_id": state.run_id,
                "status": "failed",
                "error": message,
                "finished_at": state.finished_at,
                "duration_ms": state.duration_ms,
                "ts": now_iso(),
            }
        )
        return state.public()

    def _finish(
        self,
        state: WorkflowRunState,
        status: str,
        error: str | None,
        ctx: RunContext,
    ) -> dict[str, Any]:
        state.mark_finished(status, error)  # type: ignore[arg-type]
        if error:
            ctx.log("", error, "error" if status == "failed" else "warning")
        ctx.emit_run(
            status=status,
            error=error,
            finished_at=state.finished_at,
            duration_ms=state.duration_ms,
            node_states=dict(state.node_states),
        )
        log.info(
            "运行 %s 结束：%s（%s ms）",
            state.run_id,
            status,
            state.duration_ms,
        )
        return state.public()
