"""隔离 Worker 入口：从 stdin 读 JSON，在子进程内执行一个内置节点。

stdout 只输出一行结果 JSON；节点/插件的 print 被重定向到 stderr，
避免污染协议。Worker 由 `backend.isolate.run_node_isolated` 启动，
外层再用 Job Object 限制内存/进程数/超时。
"""

from __future__ import annotations

import contextlib
import json
import sys
import traceback
from pathlib import Path
from typing import Any

from . import loader as _loader  # noqa: F401  确保包已初始化
from .config import AppPaths, builtin_nodes_dir
from .node_base import REGISTRY

MAX_STDIN_BYTES = 4 * 1024 * 1024


class WorkerContext:
    def __init__(self, paths: AppPaths | None) -> None:
        self.services = {"paths": paths} if paths is not None else {}
        self.cancel_event = None

    def log(self, node_id: str, message: str, level: str = "info") -> None:
        sys.stderr.write(f"[{level}] {message}\n")
        sys.stderr.flush()

    def check_cancelled(self) -> None:
        return None


def _plugin_entry(plugin_dir: str, entry: str) -> Path:
    base = Path(plugin_dir).resolve()
    relative = str(entry or "main.py").strip() or "main.py"
    target = (base / relative).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise ValueError(f"插件入口越出插件目录：{relative}") from exc
    if not target.is_file():
        raise FileNotFoundError(f"找不到插件入口：{target}")
    return target


def _plugin_classes(module: dict[str, Any], node_type: str) -> type | None:
    for value in module.values():
        if isinstance(value, type) and getattr(value, "type_name", "") == node_type:
            return value
    return REGISTRY.get(node_type)


def _load_node_class(node_type: str, plugin_dir: str = "", entry: str = ""):
    if plugin_dir:
        path = _plugin_entry(plugin_dir, entry)
    else:
        path = builtin_nodes_dir() / node_type / "main.py"
        if not path.is_file():
            raise FileNotFoundError(f"找不到节点入口：{path}")
    module_name = f"floworder_worker_{node_type}"
    module: dict[str, Any] = {
        "__name__": module_name,
        "__file__": str(path),
        "__package__": "",
    }
    source = path.read_bytes()
    with contextlib.redirect_stdout(sys.stderr):
        exec(compile(source, str(path), "exec"), module)
    cls = _plugin_classes(module, node_type) if plugin_dir else REGISTRY.get(node_type)
    if cls is None:
        raise LookupError(f"节点 {node_type} 未注册")
    if plugin_dir:
        cls.plugin_dir = str(Path(plugin_dir).resolve())
    return cls


def _read_payload() -> dict[str, Any]:
    raw = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
    if len(raw) > MAX_STDIN_BYTES:
        raise ValueError("输入超过 4MB 上限")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"输入不是合法 JSON：{exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("输入必须是 JSON 对象")
    return payload


def _execute(payload: dict[str, Any]) -> Any:
    node_type = str(payload.get("node_type") or "").strip()
    if not node_type:
        raise ValueError("缺少 node_type")
    data_dir = str(payload.get("data_dir") or "").strip()
    plugin_dir = str(payload.get("plugin_dir") or "").strip()
    entry = str(payload.get("entry") or "").strip()
    paths = AppPaths(root=Path(data_dir)) if data_dir else None
    cls = _load_node_class(node_type, plugin_dir, entry)
    instance = cls(**(payload.get("params") or {}))
    with contextlib.redirect_stdout(sys.stderr):
        return instance.run(payload.get("inputs") or {}, WorkerContext(paths))


def run_worker() -> int:
    try:
        payload = _read_payload()
    except ValueError as exc:
        _emit_error(str(exc))
        return 2
    try:
        output = _execute(payload)
        body = json.dumps(
            {"ok": True, "output": output}, ensure_ascii=False, default=str
        )
        sys.stdout.write(body)
        sys.stdout.flush()
        return 0
    except BaseException as exc:  # 子进程内任何异常都转成 JSON
        if isinstance(exc, KeyboardInterrupt):
            raise
        traceback.print_exc(file=sys.stderr)
        _emit_error(f"{type(exc).__name__}: {exc}")
        return 1


def _emit_error(message: str) -> None:
    sys.stdout.write(
        json.dumps({"ok": False, "error": message[:2000]}, ensure_ascii=False)
    )
    sys.stdout.flush()


if __name__ == "__main__":
    raise SystemExit(run_worker())
