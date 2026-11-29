"""DevSidecar 服务生命周期：转发器线程、系统代理接管、增强模式开关。

对齐的 Node 源码（只读参考 ``提示词/ds-core-.../core/src``）：

- ``modules/server/index.js``：``startup/close`` 管理代理子进程；配置未解锁增强模式时
  ``plugin.overwall.enabled`` 强制为 false；
- ``modules/proxy/index.js``：``setProxy`` 用 ``127.0.0.1:<server.port>`` 设置系统代理，
  ``unsetProxy`` 关闭；关闭失败只记录日志；
- ``expose.js`` / ``config-api.js``：``setting.load/save`` 以 ``setting.json`` 为准，
  ``overwall === true`` 表示解锁增强模式。

与上游的差异：

- 上游把 MITM 代理放在子进程里（``fork(mitmproxy)``）；这里把 asyncio 转发器放在
  一个独立事件循环线程里，``stop()`` 通过 ``run_coroutine_threadsafe`` 优雅关闭并 join；
- 上游 ``@starknt/sysproxy`` 会在退出钩子里恢复系统代理；这里由 :meth:`stop` /
  :meth:`set_system_proxy` 负责，且**先快照再修改**，任何失败都会恢复原值；
- 增强模式关闭时立即停掉转发器并恢复系统代理，避免「已上锁却还在代理」；
- ``set_enhanced`` 只改 ``setting.json`` 的顶层 ``overwall`` 字段（原子写），
  不会把默认配置整体落盘。
"""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from ..util import atomic_write_json
from .ca import DevSidecarCA
from .config import SETTING_FILE_NAME, enhanced_enabled, load_config, unlock_enhanced
from .dns import DohResolver
from .forwarder import HttpForwarder
from .rules import Rules, load_rules
from .system_proxy import SystemProxy

__all__ = ["DevSidecarService"]

#: 服务数据（CA 证书等）在数据目录下的子目录
CA_FOLDER = "devsidecar"

ConfigLoader = Callable[[Path], Mapping]
ForwarderFactory = Callable[[Rules, object], Any]
SystemProxyFactory = Callable[[], Any]
ResolverFactory = Callable[[Mapping], object]

START_TIMEOUT = 10.0
STOP_TIMEOUT = 5.0


@dataclass
class _Runtime:
    """一次运行中的转发器线程状态。"""

    forwarder: Any
    loop: asyncio.AbstractEventLoop
    rules: Rules | None = None
    thread: threading.Thread | None = None
    ready: threading.Event = field(default_factory=threading.Event)
    error: str | None = None
    port: int = 0


def _loop_main(runtime: _Runtime) -> None:
    """转发器线程入口：启动转发器、通知就绪，然后跑事件循环直到 stop。"""
    asyncio.set_event_loop(runtime.loop)
    try:
        runtime.loop.run_until_complete(runtime.forwarder.start())
    except Exception as exc:  # noqa: BLE001 - 启动失败要转成可读错误交给调用线程
        runtime.error = str(exc) or exc.__class__.__name__
        runtime.ready.set()
        runtime.loop.close()
        return
    runtime.port = int(getattr(runtime.forwarder, "port", 0))
    runtime.ready.set()
    try:
        runtime.loop.run_forever()
    finally:
        runtime.loop.close()


class DevSidecarService:
    """增强模式代理服务：线程安全的 start/stop/status 与系统代理开关。"""

    def __init__(
        self,
        data_dir: str | Path,
        *,
        config_loader: ConfigLoader = load_config,
        forwarder_factory: ForwarderFactory | None = None,
        system_proxy_factory: SystemProxyFactory | None = None,
        resolver_factory: ResolverFactory | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self._config_loader = config_loader
        self._forwarder_factory = forwarder_factory or _default_forwarder
        self._system_proxy_factory = system_proxy_factory or SystemProxy
        self._resolver_factory = resolver_factory or _default_resolver
        self._lock = threading.RLock()
        self._runtime: _Runtime | None = None
        self._proxy: Any = None
        self._proxy_snapshot: dict[str, str | None] | None = None

    # ---- 查询 ----

    def status(self) -> dict[str, object]:
        """当前状态：是否运行、端口、系统代理、增强模式、配置错误、CA 是否就绪。"""
        with self._lock:
            return self._status_locked(self._load_config())

    def _status_locked(self, config: Mapping) -> dict[str, object]:
        runtime = self._runtime
        return {
            "running": runtime is not None,
            "host": "127.0.0.1",
            "port": runtime.port if runtime is not None else 0,
            "system_proxy_enabled": self._proxy_snapshot is not None,
            "enhanced_enabled": enhanced_enabled(config),
            "errors": list(getattr(config, "errors", []) or []),
            "ca_installed": self._ca().exists(),
            "upstream_configured": bool(
                runtime and getattr(runtime.forwarder, "upstream", None)
            ),
        }

    def rules_summary(self, limit: int = 20) -> dict[str, object]:
        """规则摘要（数量 + 前 N 个主机名），用于 GET /api/devsidecar/rules。"""
        with self._lock:
            return load_rules(self._load_config()).summary(limit)

    def _load_config(self) -> Mapping:
        return self._config_loader(self.data_dir)

    def _ca(self) -> DevSidecarCA:
        return DevSidecarCA(self.data_dir / CA_FOLDER)

    def _setting_path(self) -> Path:
        return self.data_dir / SETTING_FILE_NAME

    def _read_user_setting(self) -> dict[str, Any]:
        """只读用户 ``setting.json`` 本身（不合并默认值），解析失败按空对象处理。"""
        try:
            data = json.loads(self._setting_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    # ---- 启停 ----

    def start(self, *, enable_system_proxy: bool = False) -> dict[str, object]:
        """启动转发器；增强模式未解锁时抛 RuntimeError（文案含「需要先解锁增强模式」）。"""
        with self._lock:
            config = self._load_config()
            if not enhanced_enabled(config):
                raise RuntimeError("需要先解锁增强模式：请在 setting.json 中把 overwall 设为 true")
            if self._runtime is None:
                self._runtime = self._spawn(config)
            if enable_system_proxy:
                self._enable_system_proxy()
            return self._status_locked(config)

    def stop(self) -> dict[str, object]:
        """停止转发器并恢复系统代理；幂等，重复调用安全。"""
        with self._lock:
            self._restore_system_proxy()
            runtime, self._runtime = self._runtime, None
            if runtime is not None:
                self._shutdown(runtime)
            return self._status_locked(self._load_config())

    def set_enhanced(self, enabled: bool) -> dict[str, object]:
        """写入/清除 ``setting.json`` 的增强模式解锁键；关闭时顺带停止代理。"""
        with self._lock:
            setting = self._read_user_setting()
            atomic_write_json(self._setting_path(), unlock_enhanced(setting, enabled))
            if not enabled:
                self._restore_system_proxy()
                runtime, self._runtime = self._runtime, None
                if runtime is not None:
                    self._shutdown(runtime)
            return self._status_locked(self._load_config())

    # ---- 系统代理 ----

    def set_system_proxy(self, enabled: bool) -> dict[str, object]:
        """切换系统代理（需要已启动）；失败抛 RuntimeError，不留下半开启状态。"""
        with self._lock:
            if enabled:
                self._enable_system_proxy()
            else:
                self._restore_system_proxy()
            return self._status_locked(self._load_config())

    def _enable_system_proxy(self) -> None:
        runtime = self._runtime
        if runtime is None:
            raise RuntimeError("DevSidecar 代理未启动，不能设置系统代理")
        proxy = self._system_proxy_factory()
        snapshot = proxy.snapshot()
        rules = runtime.rules
        bypass = rules.exclude if rules is not None else ()
        if not proxy.enable("127.0.0.1", runtime.port, bypass=bypass):
            raise RuntimeError("当前系统不支持设置系统代理（或没有权限）")
        self._proxy = proxy
        self._proxy_snapshot = snapshot

    def _restore_system_proxy(self) -> None:
        """恢复快照；没有快照（未接管过系统代理）时什么都不做。"""
        proxy, self._proxy = self._proxy, None
        snapshot, self._proxy_snapshot = self._proxy_snapshot, None
        if proxy is None or snapshot is None:
            return
        proxy.restore(snapshot)

    # ---- 线程管理 ----

    def _spawn(self, config: Mapping) -> _Runtime:
        rules = load_rules(config)
        forwarder = self._forwarder_factory(rules, self._resolver_factory(config))
        runtime = _Runtime(forwarder=forwarder, loop=asyncio.new_event_loop(), rules=rules)
        runtime.thread = threading.Thread(
            target=_loop_main,
            args=(runtime,),
            name="devsidecar-forwarder",
            daemon=True,
        )
        runtime.thread.start()
        if not runtime.ready.wait(START_TIMEOUT):
            raise RuntimeError("DevSidecar 代理启动超时")
        if runtime.error:
            raise RuntimeError(f"DevSidecar 代理启动失败：{runtime.error}")
        return runtime

    def _shutdown(self, runtime: _Runtime) -> None:
        """停止转发器并结束事件循环线程；关闭过程中的异常只记录不抛出。"""
        loop, thread = runtime.loop, runtime.thread
        try:
            future = asyncio.run_coroutine_threadsafe(runtime.forwarder.stop(), loop)
            future.result(timeout=STOP_TIMEOUT)
        except Exception:  # noqa: BLE001 - 停止失败也要把线程收尾，不能卡住进程退出
            pass
        finally:
            _stop_loop(loop)
            if thread is not None:
                thread.join(timeout=STOP_TIMEOUT)


def _stop_loop(loop: asyncio.AbstractEventLoop) -> None:
    """请求事件循环停止；循环已关闭时静默忽略。"""
    try:
        loop.call_soon_threadsafe(loop.stop)
    except RuntimeError:
        return


def _default_forwarder(rules: Rules, resolver: object) -> HttpForwarder:
    return HttpForwarder(rules, resolver)


def _default_resolver(config: Mapping) -> DohResolver:
    return DohResolver(config)
