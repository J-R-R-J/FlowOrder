"""节点注册表：按 type_name 查询与列出 manifest。"""

from __future__ import annotations

import copy
import threading
from typing import Any

from .node_base import BaseNode, REGISTRY, REGISTRY_LOCK, register as _register


class NodeRegistry:
    def __init__(self) -> None:
        self._lock = REGISTRY_LOCK

    def register(self, cls: type[BaseNode]) -> type[BaseNode]:
        return _register(cls)

    def unregister(self, type_name: str) -> None:
        with self._lock:
            REGISTRY.pop(type_name, None)

    def get(self, type_name: str) -> type[BaseNode] | None:
        with self._lock:
            return REGISTRY.get(type_name)

    def has(self, type_name: str) -> bool:
        return self.get(type_name) is not None

    def snapshot(self) -> dict[str, type[BaseNode]]:
        with self._lock:
            return dict(REGISTRY)

    def manifests(self) -> list[dict[str, Any]]:
        with self._lock:
            classes = list(REGISTRY.values())
        result = [cls.describe() for cls in classes]
        result.sort(key=lambda item: (item.get("category", ""), item.get("name", "")))
        return copy.deepcopy(result)

    def count(self) -> int:
        with self._lock:
            return len(REGISTRY)


registry = NodeRegistry()
