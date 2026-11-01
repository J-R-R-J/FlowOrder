"""开发模式下的节点插件热重载（仅标准库轮询，不引入 watchdog）。

扫描 ``manifest.json`` 与插件目录内 ``.py`` 的 mtime/size；
检测到变化后防抖 0.6 秒，再调用 loader.reload。
生产模式默认不启动。
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Callable

from .loader import PluginLoader

log = logging.getLogger("floworder.watcher")


def _signature(plugin_dir: Path) -> tuple[tuple[str, int, int], ...]:
    items: list[tuple[str, int, int]] = []
    try:
        for path in sorted(plugin_dir.rglob("*")):
            if path.is_file() and path.suffix in {".py", ".json"}:
                stat = path.stat()
                items.append((str(path.relative_to(plugin_dir)), stat.st_mtime_ns, stat.st_size))
    except OSError:
        return tuple(items)
    return tuple(items)


class PluginWatcher:
    def __init__(
        self,
        loader: PluginLoader,
        on_reload: Callable[[str, dict], None] | None = None,
        *,
        interval: float = 1.0,
    ) -> None:
        self.loader = loader
        self.on_reload = on_reload
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._baseline: dict[str, tuple[tuple[str, int, int], ...]] = {}

    def _dirs(self) -> dict[str, Path]:
        result: dict[str, Path] = {}
        for plugin_id, record in self.loader.records.items():
            if record.path.exists():
                result[plugin_id] = record.path
        return result

    def _snapshot(self) -> dict[str, tuple[tuple[str, int, int], ...]]:
        return {
            plugin_id: _signature(path) for plugin_id, path in self._dirs().items()
        }

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._baseline = self._snapshot()
        self._thread = threading.Thread(
            target=self._loop, name="floworder-plugin-watcher", daemon=True
        )
        self._thread.start()
        log.info("插件热重载已启动，监听 %d 个插件目录", len(self._baseline))

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                current = self._snapshot()
            except Exception as exc:  # pragma: no cover - 文件系统抖动
                log.debug("热重载扫描失败：%s", exc)
                continue
            changed = [
                plugin_id
                for plugin_id, signature in current.items()
                if self._baseline.get(plugin_id) != signature
            ]
            removed = [pid for pid in self._baseline if pid not in current]
            if not changed and not removed:
                continue
            # 防抖：给编辑器保存/编译留出时间
            if self._stop.wait(0.6):
                return
            current = self._snapshot()
            for plugin_id in changed:
                if self._stop.is_set():
                    return
                log.info("检测到插件变更：%s", plugin_id)
                result = self.loader.reload(plugin_id)
                if self.on_reload is not None:
                    try:
                        self.on_reload(plugin_id, result)
                    except Exception:
                        log.exception("热重载回调失败")
            self._baseline = self._snapshot()
