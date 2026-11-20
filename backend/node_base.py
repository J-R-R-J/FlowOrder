"""节点插件契约：BaseNode、PortSpec 与 @register。

铁律：``self`` 只保存 manifest / 参数中的静态配置；
本次运行的变量、输入输出、取消状态全部走 ``RunContext``，
否则同一插件并发运行时会互相覆盖。
"""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

REGISTRY: dict[str, type["BaseNode"]] = {}
REGISTRY_LOCK = threading.RLock()

_RESERVED_ATTRS = {
    "type_name",
    "display_name",
    "description",
    "category",
    "icon",
    "version",
    "input_ports",
    "output_ports",
    "params_schema",
    "requires",
    "source",
    "params",
    "run",
    "on_load",
    "on_close",
    "teardown",
    "describe",
    "__init__",
    "__class__",
}


class NodeError(RuntimeError):
    """节点执行失败的基类。"""


class CancelledError(NodeError):
    """运行被用户取消或超时中止。"""


class NodeTimeoutError(NodeError):
    """节点超过配置的超时时间。"""


@dataclass(frozen=True)
class PortSpec:
    name: str
    type: str = "any"
    label: str = ""
    multiple: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.type,
            "label": self.label or self.name,
            "multiple": self.multiple,
        }


def _apply_defaults(schema: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    merged = dict(params or {})
    properties = (schema or {}).get("properties") or {}
    if isinstance(properties, dict):
        for key, spec in properties.items():
            if key not in merged and isinstance(spec, dict) and "default" in spec:
                merged[key] = copy.deepcopy(spec["default"])
    return merged


class BaseNode:
    """所有工作节点插件的基类。

    子类通常只需要声明类属性并实现 ``run``。
    """

    type_name: ClassVar[str] = ""
    display_name: ClassVar[str] = ""
    description: ClassVar[str] = ""
    category: ClassVar[str] = "其他"
    icon: ClassVar[str] = "◆"
    version: ClassVar[str] = "1.0.0"
    cacheable: ClassVar[bool] = False
    guide: ClassVar[str] = ""
    card: ClassVar[dict[str, Any]] = {}
    input_ports: ClassVar[list[PortSpec]] = []
    output_ports: ClassVar[list[PortSpec]] = []
    params_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {},
    }
    requires: ClassVar[dict[str, Any]] = {}
    source: ClassVar[str] = "builtin"
    # 插件安装目录；加载器会在导入后写入，节点可以用它定位自带的
    # .bat/.ps1/.dll/模板/数据文件等。内置节点为空字符串。
    plugin_dir: ClassVar[str] = ""
    # 广播接收端没有输入边，但仍要等待发送端；执行器会为这类节点
    # 预留额外工作线程，避免接收端把线程池占满导致发送端无法启动。
    deferred_start: ClassVar[bool] = False
    # 发送端用于执行器判断何时关闭尚未结束的广播频道。
    broadcast_sender: ClassVar[bool] = False

    def __init__(self, **params: Any) -> None:
        self.params = _apply_defaults(self.params_schema, params)
        for key, value in self.params.items():
            if (
                isinstance(key, str)
                and key.isidentifier()
                and not key.startswith("_")
                and key not in _RESERVED_ATTRS
                and not hasattr(type(self), key)
            ):
                setattr(self, key, value)
        self.on_load()

    # ---- 生命周期 -------------------------------------------------
    def on_load(self) -> None:
        """实例创建后调用；不要在这里保存运行数据。"""

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        raise NotImplementedError(f"{type(self).__name__} 未实现 run()")

    def on_close(self) -> None:
        """释放资源。基类为空，子类可覆盖。"""

    def teardown(self) -> None:
        """显式卸载入口；热重载与实例销毁时调用。"""
        self.on_close()

    @classmethod
    def plugin_file(cls, *parts: str) -> Path:
        """定位插件自带文件，例如 ``self.plugin_file("tools", "run.bat")``。

        路径始终限制在插件目录内；越界会抛 ``ValueError``，避免节点参数
        拼出 ``../..`` 读到应用其他文件。
        """
        if not cls.plugin_dir:
            raise ValueError(f"{cls.__name__} 没有插件目录（内置节点）")
        base = Path(cls.plugin_dir).resolve()
        target = base.joinpath(*[str(part) for part in parts]).resolve()
        try:
            target.relative_to(base)
        except ValueError as exc:
            raise ValueError(f"插件文件路径越界：{target}") from exc
        return target

    # ---- 元数据 ---------------------------------------------------
    @classmethod
    def describe(cls) -> dict[str, Any]:
        return {
            "id": cls.type_name,
            "name": cls.display_name or cls.type_name,
            "description": cls.description,
            "category": cls.category or "其他",
            "icon": cls.icon or "◆",
            "version": cls.version,
            "source": getattr(cls, "source", "builtin"),
            "guide": str(getattr(cls, "guide", "") or ""),
            "card": copy.deepcopy(getattr(cls, "card", {}) or {}),
            "input_ports": [port.to_dict() for port in cls.input_ports],
            "output_ports": [port.to_dict() for port in cls.output_ports],
            "params_schema": copy.deepcopy(cls.params_schema),
            "requires": copy.deepcopy(cls.requires),
        }


def register(cls: type[BaseNode]) -> type[BaseNode]:
    """把节点类登记进全局注册表；导入即注册。"""
    type_name = getattr(cls, "type_name", "")
    if not isinstance(type_name, str) or not type_name.strip():
        raise ValueError(f"{cls.__name__} 缺少 type_name")
    if not getattr(cls, "display_name", ""):
        cls.display_name = type_name
    with REGISTRY_LOCK:
        REGISTRY[type_name] = cls
    return cls


def unregister(type_name: str) -> None:
    with REGISTRY_LOCK:
        REGISTRY.pop(type_name, None)


def reset_registry() -> None:
    with REGISTRY_LOCK:
        REGISTRY.clear()
