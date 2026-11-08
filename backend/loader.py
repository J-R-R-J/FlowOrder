"""节点插件目录扫描与动态导入。

插件目录结构::

    nodes/my_node/
    ├── manifest.json     # 必填：id、name、input/output_ports、params_schema
    ├── main.py           # 必填：BaseNode 子类 + @register
    └── requirements.txt  # 可选，仅作说明；依赖需要用户自行安装

加载顺序：先内置，后用户目录；同 id 时用户覆盖内置。
任何单个插件失败都只禁用该插件，绝不打断整个发现循环。
"""

from __future__ import annotations

import importlib.util
import logging
import os
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

from .node_base import BaseNode, PortSpec, unregister
from .registry import NodeRegistry
from .util import is_valid_id, read_json

log = logging.getLogger("floworder.loader")

# PEP 594 在 Python 3.13 中移除/计划移除的标准库模块。
PEP594_REMOVED = {
    "aifc",
    "audioop",
    "cgi",
    "cgitb",
    "chunk",
    "crypt",
    "imghdr",
    "mailcap",
    "msilib",
    "nis",
    "nntplib",
    "ossaudiodev",
    "pipes",
    "sndhdr",
    "spwd",
    "sunau",
    "telnetlib",
    "uu",
    "xdrlib",
}


@dataclass
class PluginRecord:
    id: str
    path: Path
    source: str
    manifest: dict[str, Any] = field(default_factory=dict)
    module_name: str = ""
    loaded: bool = False
    error: str = ""
    missing: list[str] = field(default_factory=list)

    def public(self) -> dict[str, Any]:
        manifest = self.manifest or {}
        ports_in = manifest.get("input_ports") or []
        ports_out = manifest.get("output_ports") or []
        return {
            "id": self.id,
            "name": manifest.get("name") or self.id,
            "description": manifest.get("description", ""),
            "category": manifest.get("category", "其他"),
            "icon": manifest.get("icon", "◆"),
            "version": manifest.get("version", "1.0.0"),
            "source": self.source,
            "path": str(self.path),
            "loaded": self.loaded,
            "error": self.error,
            "missing": list(self.missing),
            "input_ports": ports_in,
            "output_ports": ports_out,
        }


def _read_guide(plugin_dir: Path, manifest: dict[str, Any]) -> str:
    """读取节点指南：manifest.guide 与同目录 guide.md 可以叠加。"""
    parts: list[str] = []
    inline = str(manifest.get("guide") or "").strip()
    if inline:
        parts.append(inline)
    path = plugin_dir / "guide.md"
    try:
        if path.is_file() and path.stat().st_size <= 256 * 1024:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
            if text:
                parts.append(text)
    except OSError as exc:
        log.warning("读取节点指南失败 %s：%s", path, exc)
    return "\n\n".join(parts)


def _version_tuple(text: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in str(text).split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        if digits:
            parts.append(int(digits))
    return tuple(parts)


def _python_satisfied(spec: str) -> bool:
    current = sys.version_info[:3]
    spec = spec.strip()
    for operator in (">=", "<=", "==", ">", "<", "!="):
        if spec.startswith(operator):
            target = _version_tuple(spec[len(operator) :])
            if not target:
                return True
            # 统一补零到三段，避免 3.13 与 3.13.0 比较出错
            left = tuple(list(current) + [0, 0, 0])[:3]
            right = tuple(list(target) + [0, 0, 0])[:3]
            return {
                ">=": left >= right,
                "<=": left <= right,
                "==": left == right,
                ">": left > right,
                "<": left < right,
                "!=": left != right,
            }[operator]
    return True


def _check_requires(requires: dict[str, Any]) -> tuple[bool, list[str]]:
    missing: list[str] = []
    if not isinstance(requires, dict):
        return True, missing
    python_spec = requires.get("python")
    if python_spec and not _python_satisfied(str(python_spec)):
        missing.append(f"Python {python_spec}")
    platform = requires.get("platform")
    if platform:
        wanted = platform if isinstance(platform, list) else [platform]
        aliases = {"windows": "win32", "win": "win32", "win32": "win32"}
        accepted = {aliases.get(str(item).lower(), str(item).lower()) for item in wanted}
        if sys.platform not in accepted:
            missing.append(f"platform:{sys.platform}（需要 {'/'.join(sorted(accepted))}）")
    abi = requires.get("abi")
    if abi:
        wanted_abi = abi if isinstance(abi, list) else [abi]
        current = {
            str(getattr(sys.implementation, "cache_tag", "") or "").lower(),
            f"cp{sys.version_info.major}{sys.version_info.minor}",
        }
        current.discard("")
        accepted = {str(item).lower() for item in wanted_abi}
        if not (accepted & current):
            missing.append(
                f"ABI:{'/'.join(sorted(accepted))}（当前 {sys.implementation.cache_tag}）"
            )
    for package in requires.get("pip", []) or []:
        name = str(package).split(";")[0]
        for operator in (">=", "<=", "==", ">", "<", "!=", "~="):
            name = name.split(operator)[0]
        module = name.strip().replace("-", "_")
        if module and importlib.util.find_spec(module) is None:
            missing.append(f"pip:{name.strip()}")
    for module in requires.get("modules", []) or []:
        name = str(module).strip()
        if name and importlib.util.find_spec(name) is None:
            suffix = "（PEP 594 已移除）" if name in PEP594_REMOVED else ""
            missing.append(f"module:{name}{suffix}")
    return not missing, missing


def _ports(raw: Any, fallback: list[PortSpec]) -> list[PortSpec]:
    if not isinstance(raw, list) or not raw:
        return list(fallback)
    ports: list[PortSpec] = []
    for index, item in enumerate(raw):
        if isinstance(item, PortSpec):
            ports.append(item)
        elif isinstance(item, dict):
            name = str(item.get("name") or f"port{index + 1}")
            ports.append(
                PortSpec(
                    name=name,
                    type=str(item.get("type", "any")),
                    label=str(item.get("label", name)),
                    multiple=bool(item.get("multiple", True)),
                )
            )
        elif isinstance(item, str):
            ports.append(PortSpec(name=item))
    return ports or list(fallback)


class PluginLoader:
    def __init__(
        self,
        registry: NodeRegistry,
        builtin_dir: Path,
        user_dir: Path,
    ) -> None:
        self.registry = registry
        self.builtin_dir = Path(builtin_dir)
        self.user_dir = Path(user_dir)
        self.records: dict[str, PluginRecord] = {}
        self._failed: list[PluginRecord] = []
        # os.add_dll_directory 返回的句柄必须一直持有，否则目录会立刻失效。
        self._dll_handles: list[Any] = []
        self._dll_dirs: set[str] = set()

    def _add_dll_directory(self, path: Path) -> None:
        """让插件自带 .pyd/.dll 的依赖能在 Windows 上被找到。"""
        if os.name != "nt" or not hasattr(os, "add_dll_directory"):
            return
        try:
            resolved = str(Path(path).resolve())
        except OSError:
            return
        if resolved in self._dll_dirs or not Path(resolved).is_dir():
            return
        try:
            handle = os.add_dll_directory(resolved)
        except OSError as exc:
            log.warning("无法加入 DLL 搜索目录 %s：%s", resolved, exc)
            return
        self._dll_dirs.add(resolved)
        self._dll_handles.append(handle)

    # ---- 发现 -----------------------------------------------------
    def load_all(self) -> list[PluginRecord]:
        for record in self.records.values():
            unregister(record.id)
        self.records.clear()
        self._failed.clear()

        loaded: list[PluginRecord] = []
        for directory, source in (
            (self.builtin_dir, "builtin"),
            (self.user_dir, "user"),
        ):
            if not directory.exists():
                continue
            for plugin_dir in sorted(
                (
                    child
                    for child in directory.iterdir()
                    if child.is_dir()
                    and not child.name.startswith((".", "_"))
                    and (child / "manifest.json").exists()
                ),
                key=lambda item: item.name.lower(),
            ):
                record = self._load_plugin(plugin_dir, source)
                if record.loaded:
                    loaded.append(record)
                else:
                    self._failed.append(record)
        return loaded

    def _load_plugin(self, plugin_dir: Path, source: str) -> PluginRecord:
        manifest_path = plugin_dir / "manifest.json"
        guess_id = plugin_dir.name
        try:
            manifest = read_json(manifest_path)
            if not isinstance(manifest, dict):
                raise ValueError("manifest.json 必须是对象")
        except (OSError, ValueError) as exc:
            record = PluginRecord(
                id=guess_id,
                path=plugin_dir,
                source=source,
                error=f"manifest.json 读取失败：{exc}",
            )
            self.records[guess_id] = record
            log.error("插件 %s 读取失败：%s", guess_id, exc)
            return record

        plugin_id = str(manifest.get("id") or guess_id).strip()
        if not is_valid_id(plugin_id):
            record = PluginRecord(
                id=guess_id,
                path=plugin_dir,
                source=source,
                manifest=manifest,
                error=f"插件 id 不合法：{plugin_id}",
            )
            self.records[guess_id] = record
            log.error("插件 %s id 不合法：%s", guess_id, plugin_id)
            return record

        record = PluginRecord(
            id=plugin_id,
            path=plugin_dir,
            source=source,
            manifest=manifest,
        )

        # 插件自带 vendored 依赖：<插件目录>/lib 先于全局 plugin_libs 进入 sys.path。
        # 这样插件作者可以直接把 cp313 的纯 Python/二进制包随插件分发，终端用户
        # 不需要安装 Python，也不需要执行 pip。
        lib_dir = plugin_dir / "lib"
        if lib_dir.is_dir() and str(lib_dir) not in sys.path:
            sys.path.insert(0, str(lib_dir))
        self._add_dll_directory(plugin_dir)
        self._add_dll_directory(lib_dir)

        ok, missing = _check_requires(manifest.get("requires") or {})
        if not ok:
            record.error = "依赖不满足，已禁用：" + "，".join(missing)
            record.missing = missing
            self.records[plugin_id] = record
            log.warning("跳过插件 %s：%s", plugin_id, record.error)
            return record

        entry = str(manifest.get("entry") or "main.py")
        entry_path = (plugin_dir / entry).resolve()
        try:
            entry_path.relative_to(plugin_dir.resolve())
        except ValueError:
            record.error = f"入口文件越界：{entry}"
            self.records[plugin_id] = record
            return record
        if not entry_path.exists():
            record.error = f"入口文件不存在：{entry}"
            self.records[plugin_id] = record
            return record

        module_name = f"floworder_plugin_{plugin_id}_{source}"
        record.module_name = module_name
        try:
            module = self._import_module(module_name, entry_path)
            cls = self._resolve_class(module, manifest, plugin_id)
            if cls is None:
                raise LookupError(
                    f"未找到已注册的节点类（entry_class="
                    f"{manifest.get('entry_class', '') or '未指定'}）"
                )
            if getattr(cls, "type_name", "") != plugin_id:
                raise ValueError(
                    f"类 type_name={getattr(cls, 'type_name', '')!r} 与 manifest id 不一致"
                )
            cls.source = source
            cls.plugin_dir = str(plugin_dir.resolve())
            cls.version = str(manifest.get("version") or getattr(cls, "version", "1.0.0"))
            if manifest.get("category"):
                cls.category = str(manifest["category"])
            if manifest.get("icon"):
                cls.icon = str(manifest["icon"])
            guide_text = _read_guide(plugin_dir, manifest)
            if guide_text:
                cls.guide = guide_text
            card = manifest.get("card")
            if isinstance(card, dict):
                cls.card = card
            if isinstance(manifest.get("params_schema"), dict):
                cls.params_schema = manifest["params_schema"]
            if "input_ports" in manifest:
                cls.input_ports = _ports(
                    manifest.get("input_ports"), getattr(cls, "input_ports", [])
                )
            if "output_ports" in manifest:
                cls.output_ports = _ports(
                    manifest.get("output_ports"), getattr(cls, "output_ports", [])
                )
            if isinstance(manifest.get("requires"), dict):
                cls.requires = manifest["requires"]
            record.loaded = True
            self.records[plugin_id] = record
            log.info("已加载节点插件 %s（%s）", plugin_id, source)
            return record
        except BaseException as exc:  # 插件代码可能抛 SystemExit 等
            if isinstance(exc, (KeyboardInterrupt,)):
                raise
            record.error = f"{type(exc).__name__}: {exc}"
            detail = "".join(traceback.format_exception_only(type(exc), exc)).strip()
            log.error("插件 %s 加载失败：%s", plugin_id, detail)
            self.records[plugin_id] = record
            return record

    def _import_module(self, module_name: str, entry_path: Path) -> ModuleType:
        for key in [key for key in sys.modules if key == module_name or key.startswith(module_name + ".")]:
            sys.modules.pop(key, None)
        # 插件目录加入 sys.path，允许 main.py 导入同目录的辅助模块。
        plugin_dir = str(entry_path.parent)
        if plugin_dir not in sys.path:
            sys.path.append(plugin_dir)
        spec = importlib.util.spec_from_file_location(module_name, entry_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"无法为 {entry_path} 创建模块规格")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(module_name, None)
            raise
        return module

    def _resolve_class(
        self, module: ModuleType, manifest: dict[str, Any], plugin_id: str
    ) -> type[BaseNode] | None:
        entry_class = str(manifest.get("entry_class") or "").strip()
        if entry_class:
            cls = getattr(module, entry_class, None)
            if isinstance(cls, type) and issubclass(cls, BaseNode):
                return cls
        cls = self.registry.get(plugin_id)
        if cls is not None:
            return cls
        for value in vars(module).values():
            if (
                isinstance(value, type)
                and issubclass(value, BaseNode)
                and getattr(value, "type_name", "") == plugin_id
            ):
                return value
        return None

    # ---- 热重载 ---------------------------------------------------
    def reload(self, plugin_id: str) -> dict[str, Any]:
        record = self.records.get(plugin_id)
        if record is None:
            return {"ok": False, "error": f"未知插件：{plugin_id}"}
        path = record.path
        source = record.source
        old_module = record.module_name
        unregister(plugin_id)
        if old_module:
            for key in [
                key
                for key in sys.modules
                if key == old_module or key.startswith(old_module + ".")
            ]:
                sys.modules.pop(key, None)
        # 插件目录里的辅助模块也要一起卸载，否则热重载后仍是旧代码。
        try:
            base = Path(path).resolve()
        except OSError:
            base = None
        if base is not None:
            for name, module in list(sys.modules.items()):
                file_name = getattr(module, "__file__", None)
                if not file_name:
                    continue
                try:
                    Path(file_name).resolve().relative_to(base)
                except (OSError, ValueError):
                    continue
                sys.modules.pop(name, None)
        importlib.invalidate_caches()
        new_record = self._load_plugin(path, source)
        if not new_record.loaded:
            return {"ok": False, "error": new_record.error, "id": plugin_id}
        return {"ok": True, "id": plugin_id, "plugin": new_record.public()}

    def close(self) -> None:
        for key in [
            key for key in sys.modules if key.startswith("floworder_plugin_")
        ]:
            sys.modules.pop(key, None)
        for handle in self._dll_handles:
            try:
                handle.close()
            except Exception:
                pass
        self._dll_handles.clear()
        self._dll_dirs.clear()

    # ---- 查询 -----------------------------------------------------
    def describe(self) -> list[dict[str, Any]]:
        seen: set[str] = set()
        result: list[dict[str, Any]] = []
        for plugin_id, record in sorted(self.records.items()):
            seen.add(plugin_id)
            result.append(record.public())
        return result

    def failures(self) -> list[dict[str, Any]]:
        return [record.public() for record in self._failed]
