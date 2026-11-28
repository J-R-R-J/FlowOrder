"""把单个节点放到独立 Worker 进程执行。

当前用于 `http_request`：主进程只做参数序列化/结果解析，真正的网络
请求在 Worker 中完成；Worker 由 `run_sandboxed` 挂 Job Object，超时或
输出超限会终止整棵进程树。`code` 节点有自己的脚本进程，不经过这里。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from .sandbox import SandboxLimits, run_sandboxed

MAX_WORKER_OUTPUT = 4 * 1024 * 1024


def _worker_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--worker"]
    root = Path(__file__).resolve().parents[1]
    return [sys.executable, str(root / "main.py"), "--worker"]


def run_node_isolated(
    node_type: str,
    params: dict[str, Any],
    inputs: dict[str, Any],
    *,
    timeout: float = 60.0,
    data_dir: str | Path | None = None,
    max_memory_mb: int = 512,
    plugin_dir: str | Path | None = None,
    entry: str = "",
) -> Any:
    payload = json.dumps(
        {
            "node_type": node_type,
            "params": params,
            "inputs": inputs,
            "data_dir": str(data_dir) if data_dir else "",
            "plugin_dir": str(plugin_dir) if plugin_dir else "",
            "entry": str(entry or ""),
        },
        ensure_ascii=False,
        default=str,
    )
    result = run_sandboxed(
        _worker_command(),
        cwd=Path(__file__).resolve().parents[1],
        timeout=max(1.0, float(timeout)),
        stdin_text=payload,
        limits=SandboxLimits(
            max_memory_mb=max_memory_mb,
            max_processes=8,
            max_output_bytes=MAX_WORKER_OUTPUT,
            max_input_bytes=4 * 1024 * 1024,
            cpu_seconds=max(1.0, float(timeout)) + 5,
            extra_env={"FLOWORDER_IN_WORKER": "1"},
        ),
    )
    if result.timed_out:
        raise TimeoutError(f"节点 {node_type} 在 {timeout:g} 秒内未完成")
    if result.output_truncated:
        raise RuntimeError(f"节点 {node_type} 输出超过 4MB，已终止")
    text = (result.stdout or "").strip()
    if not text:
        detail = (result.stderr or "").strip()[-1000:]
        raise RuntimeError(f"Worker 没有返回结果（退出码 {result.returncode}）：{detail}")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise RuntimeError(f"Worker 返回的不是 JSON：{text[:500]}") from exc
    if result.returncode != 0 or not data.get("ok"):
        raise RuntimeError(str(data.get("error") or f"Worker 退出码 {result.returncode}"))
    return data.get("output")
