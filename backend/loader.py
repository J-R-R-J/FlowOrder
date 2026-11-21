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
import threading
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

from . import import_audit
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


def _public_port(item: Any) -> dict[str, Any]:
    """清单里的端口既可能是字典，也可能被插件写成字符串。"""
    if isinstance(item, str):
        return {"name": item, "type": "any", "label": item, "multiple": True}
    if isinstance(item, dict):
        name = str(item.get("name") or "port")
        return {
            "name": name,
            "type": str(item.get("type") or "any"),
            "label": str(item.get("label") or name),
            "multiple": bool(item.get("multiple", True)),
        }
    return {"name": "port", "type": "any", "label": "port", "multiple": True}


@dataclass
class PluginRecord:
    id: str
    path: Path
    source: str
    manifest: dict[str, Any] = field(default_factory=dict)
    module_name: str = ""
    # loaded 表示“清单有效、可以出现在节点库”；imported 才表示模块已执行、
    # 类已注册。启动扫描只做前者，插件代码要到真正运行时才导入。
    loaded: bool = False
    imported: bool = False
    error: str = ""
    missing: list[str] = field(default_factory=list)
    guide: str = ""
    card: dict[str, Any] = field(default_factory=dict)
    audit: list[dict[str, Any]] = field(default_factory=list)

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
            "imported": self.imported,
            "error": self.error,
            "missing": bool(self.missing),
            "missing_dependencies": list(self.missing),
            "input_ports": ports_in,
            "output_ports": ports_out,
        }

    def describe(self) -> dict[str, Any]:
        """与 BaseNode.describe() 同构的静态清单，不导入插件即可生成。"""
        manifest = self.manifest or {}
        return {
            "id": self.id,
            "name": manifest.get("name") or self.id,
            "description": manifest.get("description", ""),
            "category": manifest.get("category") or "其他",
            "icon": manifest.get("icon") or "◆",
            "version": manifest.get("version") or "1.0.0",
            "source": self.source,
            "guide": self.guide,
            "card": dict(self.card),
            "input_ports": [_public_port(item) for item in manifest.get("input_ports") or []],
            "output_ports": [_public_port(item) for item in manifest.get("output_ports") or []],
            "params_schema": manifest.get("params_schema") or {"type": "object", "properties": {}},
            "requires": manifest.get("requires") or {},
            "loaded": self.loaded,
            "imported": self.imported,
            "missing": bool(self.missing),
            "missing_dependencies": list(self.missing),
            "error": self.error,
            "audit": list(self.audit),
        }


def _entry_path(plugin_dir: Path, manifest: dict[str, Any]) -> tuple[Path | None, str]:
    entry = str(manifest.get("entry") or "main.py")
    try:
        resolved = (plugin_dir / entry).resolve()
        resolved.relative_to(plugin_dir.resolve())
    except (OSError, ValueError):
        return None, f"入口文件越界：{entry}"
    if not resolved.exists():
        return None, f"入口文件不存在：{entry}"
    return resolved, ""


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


def _check_python(spec: Any) -> str | None:
    if spec and not _python_satisfied(str(spec)):
        return f"Python {spec}"
    return None


def _check_platform(platform: Any) -> str | None:
    if not platform:
        return None
    wanted = platform if isinstance(platform, list) else [platform]
    aliases = {"windows": "win32", "win": "win32", "win32": "win32"}
    accepted = {aliases.get(str(item).lower(), str(item).lower()) for item in wanted}
    if sys.platform in accepted:
        return None
    return f"platform:{sys.platform}（需要 {'/'.join(sorted(accepted))}）"


def _check_abi(abi: Any) -> str | None:
    if not abi:
        return None
    wanted = abi if isinstance(abi, list) else [abi]
    current = {
        str(getattr(sys.implementation, "cache_tag", "") or "").lower(),
        f"cp{sys.version_info.major}{sys.version_info.minor}",
    }
    current.discard("")
    accepted = {str(item).lower() for item in wanted}
    if accepted & current:
        return None
    return f"ABI:{'/'.join(sorted(accepted))}（当前 {sys.implementation.cache_tag}）"


def _check_packages(requires: dict[str, Any]) -> list[str]:
    missing: list[str] = []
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
    return missing


def _check_requires(requires: dict[str, Any]) -> tuple[bool, list[str]]:
    if not isinstance(requires, dict):
        return True, []
    missing = [
        message
        for message in (
            _check_python(requires.get("python")),
            _check_platform(requires.get("platform")),
            _check_abi(requires.get("abi")),
        )
        if message
    ]
    missing.extend(_check_packages(requires))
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
        self._import_lock = threading.RLock()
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

    # ---- 发现（只读清单，不执行插件代码） -------------------------
    @staticmethod
    def _package_entries(data: Any) -> list[Any]:
        entries = data.get("packages") if isinstance(data, dict) else data
        if not isinstance(entries, list):
            log.warning("packages.json 的 packages 必须是数组")
            return []
        return entries

    @staticmethod
    def _resolve_package(entry: Any, user_dir: Path) -> Path | None:
        if isinstance(entry, str):
            raw, enabled = entry, True
        elif isinstance(entry, dict):
            raw = str(entry.get("path") or "").strip()
            enabled = entry.get("enabled", True) is not False
        else:
            return None
        if not raw or not enabled:
            return None
        root = Path(raw).expanduser()
        if not root.is_absolute():
            root = user_dir / root
        try:
            root = root.resolve()
        except OSError:
            return None
        if root.is_dir():
            return root
        log.warning("插件导入目录不存在，已跳过：%s", root)
        return None

    def ensure_layout(self) -> None:
        """首次启动准备 ``nodes/packages/`` 与 packages.json，降低添加插件成本。"""
        try:
            self.user_dir.mkdir(parents=True, exist_ok=True)
            (self.user_dir / "packages").mkdir(exist_ok=True)
            path = self.user_dir / "packages.json"
            if not path.exists():
                path.write_text('{"packages": ["packages"]}', encoding="utf-8")
        except OSError as exc:
            log.warning("插件目录初始化失败：%s", exc)

    def package_roots(self) -> list[Path]:
        """读取 ``nodes/packages.json`` 的导入目录。

        格式兼容两种：
        ``["C:/plugins", "my-pack"]``
        ``{"packages": [{"path": "my-pack", "enabled": true}]}``
        相对路径按用户节点目录解析；文件不存在时返回空列表。
        """
        path = self.user_dir / "packages.json"
        if not path.is_file():
            return []
        try:
            data = read_json(path)
        except (OSError, ValueError) as exc:
            log.warning("packages.json 读取失败：%s", exc)
            return []
        roots: list[Path] = []
        for entry in self._package_entries(data):
            root = self._resolve_package(entry, self.user_dir)
            if root is not None:
                roots.append(root)
        return roots

    @staticmethod
    def _plugin_dirs(root: Path) -> list[Path]:
        if (root / "manifest.json").is_file():
            return [root]
        return sorted(
            (
                child
                for child in root.iterdir()
                if child.is_dir()
                and not child.name.startswith((".", "_"))
                and (child / "manifest.json").exists()
            ),
            key=lambda item: item.name.lower(),
        )

    def scan_all(self) -> list[PluginRecord]:
        """启动扫描：只读 manifest.json / guide.md / 卡片声明，绝不 import。

        插件来源：内置目录、用户节点目录，以及 ``packages.json`` 声明的
        导入目录。插件模块的顶层代码、网络请求、重型依赖都推迟到第一次
        真正执行该节点时（``resolve``），因此节点数量不会拖慢应用启动。
        """
        for record in self.records.values():
            unregister(record.id)
        self.records.clear()
        self._failed.clear()
        self.ensure_layout()

        available: list[PluginRecord] = []
        seen_dirs: set[str] = set()
        roots = [(self.builtin_dir, "builtin"), (self.user_dir, "user")]
        roots.extend((root, "package") for root in self.package_roots())
        for directory, source in roots:
            if not directory.exists():
                continue
            try:
                plugin_dirs = self._plugin_dirs(directory)
            except OSError as exc:
                log.warning("扫描插件目录失败 %s：%s", directory, exc)
                continue
            for plugin_dir in plugin_dirs:
                key = str(plugin_dir.resolve()).lower()
                if key in seen_dirs:
                    continue
                seen_dirs.add(key)
                record = self._scan_plugin(plugin_dir, source)
                if record.loaded:
                    available.append(record)
                else:
                    self._failed.append(record)
        # 同 id 后扫描者覆盖先扫描者（用户/导入目录可覆盖内置节点）。
        return [item for item in available if self.records.get(item.id) is item]

    def load_all(self) -> list[PluginRecord]:
        """兼容入口：扫描并立即导入全部插件（测试与旧调用方使用）。

        应用启动路径请用 ``scan_all``；这里会执行插件顶层代码。
        """
        self.scan_all()
        available: list[PluginRecord] = []
        for plugin_id in list(self.records):
            record = self.records[plugin_id]
            if not record.loaded:
                continue
            if self.resolve(plugin_id) is not None:
                available.append(record)
            elif record not in self._failed:
                self._failed.append(record)
        return available

    def _scan_plugin(self, plugin_dir: Path, source: str) -> PluginRecord:
        """只读清单与静态文件；任何插件代码都不在这里执行。"""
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

        # 依赖检查需要看到插件自带 lib；DLL 目录仍延迟到首次导入。
        lib_dir = plugin_dir / "lib"
        if lib_dir.is_dir() and str(lib_dir) not in sys.path:
            sys.path.insert(0, str(lib_dir))

        ok, missing = _check_requires(manifest.get("requires") or {})
        if not ok:
            record.error = "依赖不满足，已禁用：" + "，".join(missing)
            record.missing = missing
            self.records[plugin_id] = record
            log.warning("跳过插件 %s：%s", plugin_id, record.error)
            return record

        entry_path, entry_error = _entry_path(plugin_dir, manifest)
        if entry_path is None:
            record.error = entry_error
            self.records[plugin_id] = record
            return record

        record.guide = _read_guide(plugin_dir, manifest)
        card = manifest.get("card")
        if isinstance(card, dict):
            record.card = card
        record.loaded = True
        self.records[plugin_id] = record
        return record

    def resolve(self, plugin_id: str) -> type[BaseNode] | None:
        """按需导入插件并返回节点类；已导入时直接命中注册表。"""
        record = self.records.get(plugin_id)
        if record is None or not record.loaded:
            return None
        cls = self.registry.get(plugin_id)
        if record.imported and cls is not None:
            return cls
        with self._import_lock:
            cls = self.registry.get(plugin_id)
            if record.imported and cls is not None:
                return cls
            try:
                self._prepare_plugin(record)
                cls = self._import_record(record)
            except BaseException as exc:  # 插件代码可能抛 SystemExit 等
                if isinstance(exc, KeyboardInterrupt):
                    raise
                record.error = f"{type(exc).__name__}: {exc}"
                detail = "".join(
                    traceback.format_exception_only(type(exc), exc)
                ).strip()
                log.error("插件 %s 导入失败：%s", plugin_id, detail)
                if record not in self._failed:
                    self._failed.append(record)
                return None
            log.info("已导入节点插件 %s（%s）", plugin_id, record.source)
            return cls

    def _prepare_plugin(self, record: PluginRecord) -> None:
        """首次运行前才加入 lib/DLL 路径并做顶层导入审计，避免拖慢启动。"""
        lib_dir = record.path / "lib"
        if lib_dir.is_dir() and str(lib_dir) not in sys.path:
            sys.path.insert(0, str(lib_dir))
        self._add_dll_directory(record.path)
        self._add_dll_directory(lib_dir)
        entry_path, entry_error = _entry_path(record.path, record.manifest)
        if entry_path is None:
            return
        issues = import_audit.audit_file(entry_path)
        if not issues:
            return
        record.audit = [issue.to_dict() for issue in issues]
        log.warning(
            "插件 %s 顶层存在重型导入（应移入 run()/按需加载）：%s",
            record.id,
            "，".join(
                f"{issue.module}@{issue.line}（{issue.scope}）" for issue in issues
            ),
        )

    def _import_record(self, record: PluginRecord) -> type[BaseNode] | None:
        manifest = record.manifest
        entry_path, entry_error = _entry_path(record.path, manifest)
        if entry_path is None:
            raise FileNotFoundError(entry_error)
        module_name = f"floworder_plugin_{record.id}_{record.source}"
        record.module_name = module_name
        module = self._import_module(module_name, entry_path)
        cls = self._resolve_class(module, manifest, record.id)
        if cls is None:
            raise LookupError(
                f"未找到已注册的节点类（entry_class="
                f"{manifest.get('entry_class', '') or '未指定'}）"
            )
        if getattr(cls, "type_name", "") != record.id:
            raise ValueError(
                f"类 type_name={getattr(cls, 'type_name', '')!r} 与 manifest id 不一致"
            )
        cls.source = record.source
        cls.plugin_dir = str(record.path.resolve())
        cls.version = str(manifest.get("version") or getattr(cls, "version", "1.0.0"))
        if manifest.get("category"):
            cls.category = str(manifest["category"])
        if manifest.get("icon"):
            cls.icon = str(manifest["icon"])
        if record.guide:
            cls.guide = record.guide
        if record.card:
            cls.card = record.card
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
        record.imported = True
        record.error = ""
        return cls

    def _import_module(self, module_name: str, entry_path: Path) -> ModuleType:
        for key in [key for key in sys.modules if key == module_name or key.startswith(module_name + ".")]:
            sys.modules.pop(key, None)
        # 插件目录加入 sys.path，允许 main.py 导入同目录的辅助模块。
        plugin_dir = str(entry_path.parent)
        if plugin_dir not in sys.path:
            sys.path.append(plugin_dir)
        # 直接编译源码而不是走 importlib 的 .pyc 缓存：同一秒内保存、文件大小
        # 不变时，mtime+size 校验会让热重载读到旧字节码。
        module = ModuleType(module_name)
        module.__file__ = str(entry_path)
        module.__package__ = ""
        sys.modules[module_name] = module
        try:
            source = entry_path.read_bytes()
            exec(compile(source, str(entry_path), "exec"), module.__dict__)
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
        new_record = self._scan_plugin(path, source)
        if not new_record.loaded:
            return {"ok": False, "error": new_record.error, "id": plugin_id}
        cls = self.resolve(plugin_id)
        if cls is None:
            return {
                "ok": False,
                "error": new_record.error or "插件导入失败",
                "id": plugin_id,
            }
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
    def manifests(self) -> list[dict[str, Any]]:
        """节点库清单：完全来自 manifest 静态扫描，不触发插件导入。"""
        result = [
            record.describe()
            for record in self.records.values()
            if record.loaded
        ]
        result.sort(key=lambda item: (item.get("category", ""), item.get("name", "")))
        return result

    def count(self) -> int:
        return sum(1 for record in self.records.values() if record.loaded)

    def describe(self) -> list[dict[str, Any]]:
        seen: set[str] = set()
        result: list[dict[str, Any]] = []
        for plugin_id, record in sorted(self.records.items()):
            seen.add(plugin_id)
            result.append(record.public())
        return result

    def failures(self) -> list[dict[str, Any]]:
        return [record.public() for record in self._failed]
