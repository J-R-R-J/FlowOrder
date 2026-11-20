"""节点级结果缓存（仅纯节点、显式开启、进程内 LRU）。

缓存键包含节点类型、插值后的参数和输入；值必须是 JSON 安全输出。
缓存不跨进程持久化，插件重载或进程退出即失效。
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections import OrderedDict
from threading import RLock
from typing import Any

MAX_ENTRIES = 128


class NodeCache:
    def __init__(self, max_entries: int = MAX_ENTRIES) -> None:
        self.max_entries = max(1, int(max_entries))
        self._items: OrderedDict[str, Any] = OrderedDict()
        self._lock = RLock()

    def get(self, key: str) -> Any | None:
        with self._lock:
            if key not in self._items:
                return None
            self._items.move_to_end(key)
            return copy.deepcopy(self._items[key])

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self._items[key] = copy.deepcopy(value)
            self._items.move_to_end(key)
            while len(self._items) > self.max_entries:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


def cache_key(node_type: str, params: Any, inputs: Any) -> str | None:
    try:
        raw = json.dumps(
            {"node": node_type, "params": params, "inputs": inputs},
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        ).encode("utf-8")
    except (TypeError, ValueError):
        return None
    if len(raw) > 2 * 1024 * 1024:
        return None
    return hashlib.sha256(raw).hexdigest()


_cache = NodeCache()


def shared_cache() -> NodeCache:
    return _cache
