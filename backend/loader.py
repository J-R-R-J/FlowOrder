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
import json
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
from .node_base import BaseNode, PortSpec, register, unregister
from .registry import NodeRegistry
from .util import atomic_write_json, is_valid_id, now_iso, read_json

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


def _shorten(text: str, limit: int = 2000) -> str:
    """错误信息落 API/日志前的硬截断，避免一个坏 manifest 撑爆响应。"""
    if len(text) <= limit:
        return text
    return text[:limit] + "…（已截断）"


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
    # enabled 是配置层状态（内置恒为 True，第三方需显式启用）；
    # quarantined 表示已发现但当前不可用（清单损坏/缺依赖/导入失败）。
    enabled: bool = True
    quarantined: bool = False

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
            "enabled": self.enabled,
            "quarantined": self.quarantined,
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


@dataclass(frozen=True)
class PackageEntry:
    """``nodes/packages.json`` 中的一个导入目录声明（发现阶段只读路径）。

    ``raw`` 是配置文件里的原始写法，写回时优先保持它；
    ``enabled`` 只表达这个目录的配置状态，单个插件的启停还可以被
    顶层 ``plugins`` 覆盖表进一步覆盖。
    """

    raw: str
    path: Path
    enabled: bool
    exists: bool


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
        self._missing: list[dict[str, Any]] = []
        self._scanned = False
        self._scan_lock = threading.RLock()
        self._import_lock = threading.RLock()
        # 导入结果按插件目录缓存：重复扫描/重扫不会再次执行插件顶层代码。
        self._class_cache: dict[str, type[BaseNode]] = {}
        # 导入失败也缓存，隔离后的插件重扫不会反复重试（reload 会清掉它）。
        self._import_failures: dict[str, str] = {}
        self._log_lock = threading.Lock()
        self._logged_events: set[tuple[str, str, str]] = set()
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
        """兼容旧调用：只返回已启用且存在的导入目录。"""
        if isinstance(entry, str):
            raw, enabled = entry.strip(), True
        elif isinstance(entry, dict):
            raw = str(entry.get("path") or "").strip()
            enabled = entry.get("enabled") is True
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

    @staticmethod
    def _entry_candidate(entry: Any) -> tuple[str, Path] | None:
        """从字符串/对象两种写法里取出原始路径，供解析与写回复用。"""
        if isinstance(entry, str):
            raw = entry.strip()
        elif isinstance(entry, dict):
            raw = str(entry.get("path") or "").strip()
        else:
            return None
        return (raw, Path(raw).expanduser()) if raw else None

    def _resolve_entry(self, entry: Any) -> PackageEntry | None:
        candidate = self._entry_candidate(entry)
        if candidate is None:
            return None
        raw, path = candidate
        try:
            if not path.is_absolute():
                path = self.user_dir / path
            path = path.resolve()
        except OSError:
            return None
        # 字符串写法是旧格式，列出即视为启用；对象写法必须显式 enabled:true。
        enabled = True if isinstance(entry, str) else entry.get("enabled") is True
        return PackageEntry(raw=raw, path=path, enabled=enabled, exists=path.is_dir())

    def _packages_path(self) -> Path:
        return self.user_dir / "packages.json"

    def _parse_entries(self, data: Any) -> list[PackageEntry]:
        entries: list[PackageEntry] = []
        for item in self._package_entries(data):
            entry = self._resolve_entry(item)
            if entry is not None:
                entries.append(entry)
        return entries

    @staticmethod
    def _parse_overrides(data: Any) -> dict[str, bool]:
        """读取顶层 ``plugins`` 覆盖表：``{"<id>": {"enabled": false}}``。"""
        raw = data.get("plugins") if isinstance(data, dict) else None
        if not isinstance(raw, dict):
            return {}
        overrides: dict[str, bool] = {}
        for key, value in raw.items():
            if not is_valid_id(str(key)):
                continue
            enabled = value if isinstance(value, bool) else None
            if isinstance(value, dict) and isinstance(value.get("enabled"), bool):
                enabled = value["enabled"]
            if isinstance(enabled, bool):
                overrides[str(key)] = enabled
        return overrides

    def _load_packages_config(self) -> tuple[list[PackageEntry], dict[str, bool]]:
        path = self._packages_path()
        if not path.is_file():
            return [], {}
        try:
            data = read_json(path)
        except (OSError, ValueError) as exc:
            log.warning("packages.json 读取失败：%s", exc)
            return [], {}
        return self._parse_entries(data), self._parse_overrides(data)

    def package_entries(self) -> list[PackageEntry]:
        """所有导入目录声明（含停用/不存在），供三方比对与启停使用。"""
        return self._load_packages_config()[0]

    def package_roots(self) -> list[Path]:
        """返回已启用且存在的导入目录。

        格式兼容两种：
        ``["C:/plugins", "my-pack"]``（列出即启用）
        ``{"packages": [{"path": "my-pack", "enabled": true}]}``
        相对路径按用户节点目录解析；文件不存在时返回空列表。
        """
        return [
            entry.path
            for entry in self.package_entries()
            if entry.enabled and entry.exists
        ]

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

        插件来源：内置目录、用户节点目录，以及 ``nodes/packages.json`` 声明的
        导入目录（停用目录也会被发现，停用只影响可用性，不影响三方比对）。
        插件模块的顶层代码、网络请求、重型依赖都推迟到第一次真正执行该节点时
        （``resolve``），因此节点数量不会拖慢应用启动。
        """
        with self._scan_lock:
            return self._scan_locked()

    def _scan_locked(self) -> list[PluginRecord]:
        entries, overrides = self._load_packages_config()
        # 与 resolve 的导入互斥：扫描换掉记录/注册表时不允许插件正在导入。
        with self._import_lock:
            return self._scan_apply(entries, overrides)

    def _scan_apply(
        self, entries: list[PackageEntry], overrides: dict[str, bool]
    ) -> list[PluginRecord]:
        for record in self.records.values():
            unregister(record.id)
        for cls in self._class_cache.values():
            unregister(getattr(cls, "type_name", ""))
        self.records.clear()
        self._failed.clear()
        self._missing = []
        self.ensure_layout()

        roots: list[tuple[Path, str, PackageEntry | None]] = [
            (self.builtin_dir, "builtin", None),
            (self.user_dir, "user", None),
        ]
        for entry in entries:
            if entry.exists:
                roots.append((entry.path, "package", entry))
            else:
                self._missing.append(self._missing_item(entry))
                log.warning("插件导入目录不存在，已跳过：%s", entry.path)

        available: list[PluginRecord] = []
        seen_dirs: set[str] = set()
        for directory, source, entry in roots:
            for plugin_dir in self._safe_plugin_dirs(directory):
                key = self._path_key(plugin_dir)
                if key in seen_dirs:
                    continue
                seen_dirs.add(key)
                record = self._scan_plugin(plugin_dir, source, entry, overrides)
                self.records[record.id] = record
                if not record.enabled:
                    continue
                if record.quarantined:
                    self._failed.append(record)
                elif record.loaded:
                    available.append(record)
        self._failed = [
            item for item in self._failed if self.records.get(item.id) is item
        ]
        self._scanned = True
        # 同 id 后扫描者覆盖先扫描者（用户/导入目录可覆盖内置节点）。
        return [item for item in available if self.records.get(item.id) is item]

    def _safe_plugin_dirs(self, directory: Path) -> list[Path]:
        if not directory.exists():
            return []
        try:
            return self._plugin_dirs(directory)
        except OSError as exc:
            log.warning("扫描插件目录失败 %s：%s", directory, exc)
            return []

    @staticmethod
    def _missing_item(entry: PackageEntry) -> dict[str, Any]:
        return {
            "id": "",
            "name": entry.path.name,
            "path": str(entry.path),
            "source": "package",
            "enabled": entry.enabled,
            "error": "导入目录不存在",
        }

    @staticmethod
    def _path_key(path: Path) -> str:
        try:
            return os.path.normcase(str(Path(path).resolve()))
        except OSError:
            return os.path.normcase(str(path))

    @staticmethod
    def _config_enabled(
        plugin_id: str,
        source: str,
        entry: PackageEntry | None,
        overrides: dict[str, bool],
    ) -> bool:
        if source == "builtin":
            return True
        if plugin_id in overrides:
            return overrides[plugin_id]
        if source == "user":
            # 兼容旧版：直接放在 nodes/<id>/ 的用户节点默认可用。
            return True
        return bool(entry is not None and entry.enabled)

    def load_all(self) -> list[PluginRecord]:
        """兼容入口：扫描并立即导入全部插件（测试与旧调用方使用）。

        应用启动路径请用 ``scan_all``；这里会执行插件顶层代码。
        """
        self.scan_all()
        available: list[PluginRecord] = []
        for plugin_id in list(self.records):
            record = self.records[plugin_id]
            if not record.enabled or not record.loaded:
                continue
            if self.resolve(plugin_id) is not None:
                available.append(record)
        return available

    def _scan_plugin(
        self,
        plugin_dir: Path,
        source: str,
        entry: PackageEntry | None = None,
        overrides: dict[str, bool] | None = None,
    ) -> PluginRecord:
        """只读清单与静态文件；任何插件代码都不在这里执行。"""
        overrides = overrides or {}
        guess_id = plugin_dir.name
        try:
            manifest = read_json(plugin_dir / "manifest.json")
            if not isinstance(manifest, dict):
                raise ValueError("manifest.json 必须是对象")
        except (OSError, ValueError) as exc:
            record = PluginRecord(
                id=guess_id,
                path=plugin_dir,
                source=source,
                error=_shorten(f"manifest.json 读取失败：{exc}"),
            )
            log.error("插件 %s 读取失败：%s", guess_id, exc)
            return self._finish_scan(record, entry, overrides)

        plugin_id = str(manifest.get("id") or guess_id).strip()
        if not is_valid_id(plugin_id):
            record = PluginRecord(
                id=guess_id,
                path=plugin_dir,
                source=source,
                manifest=manifest,
                error=_shorten(f"插件 id 不合法：{plugin_id}", 300),
            )
            log.error("插件 %s id 不合法：%s", guess_id, _shorten(plugin_id, 120))
            return self._finish_scan(record, entry, overrides)

        record = PluginRecord(
            id=plugin_id,
            path=plugin_dir,
            source=source,
            manifest=manifest,
        )
        record.enabled = self._config_enabled(plugin_id, source, entry, overrides)
        if not record.enabled:
            return record
        cached_error = self._import_failures.get(self._path_key(plugin_dir))
        if cached_error is not None:
            record.error = cached_error
            record.quarantined = True
            self._log_quarantine(record)
            return record
        # 依赖检查需要看到插件自带 lib；DLL 目录仍延迟到首次导入。
        lib_dir = plugin_dir / "lib"
        if lib_dir.is_dir() and str(lib_dir) not in sys.path:
            sys.path.insert(0, str(lib_dir))
        ok, missing = _check_requires(manifest.get("requires") or {})
        if not ok:
            record.error = "依赖不满足，已禁用：" + _shorten("，".join(missing), 1000)
            record.missing = missing
            record.quarantined = True
            self._log_quarantine(record)
            log.warning("隔离插件 %s：%s", plugin_id, record.error)
            return record
        entry_path, entry_error = _entry_path(plugin_dir, manifest)
        if entry_path is None:
            record.error = entry_error
            record.quarantined = True
            self._log_quarantine(record)
            return record
        record.guide = _read_guide(plugin_dir, manifest)
        card = manifest.get("card")
        if isinstance(card, dict):
            record.card = card
        self._restore_imported(record, plugin_dir)
        record.loaded = True
        return record

    def _finish_scan(
        self,
        record: PluginRecord,
        entry: PackageEntry | None,
        overrides: dict[str, bool],
    ) -> PluginRecord:
        record.enabled = self._config_enabled(record.id, record.source, entry, overrides)
        if record.enabled:
            record.quarantined = True
            self._log_quarantine(record)
        return record

    def _restore_imported(self, record: PluginRecord, plugin_dir: Path) -> None:
        """重扫时复用已导入的类，避免重复执行插件顶层代码。"""
        cached = self._class_cache.get(self._path_key(plugin_dir))
        if cached is None:
            return
        try:
            register(cached)
        except ValueError as exc:
            log.warning("插件 %s 的缓存类无法重新注册：%s", record.id, exc)
            return
        record.imported = True

    def _usable(self, plugin_id: str) -> PluginRecord | None:
        record = self.records.get(str(plugin_id))
        if record is None or record.quarantined or not record.enabled or not record.loaded:
            return None
        return record

    def resolve(self, plugin_id: str) -> type[BaseNode] | None:
        """按需导入插件并返回节点类；已导入时直接命中注册表。

        第三方插件必须处于启用状态才会导入；导入失败的插件会被隔离，
        重复扫描/解析不会反复执行它的顶层代码。
        """
        record = self._usable(plugin_id)
        if record is None:
            return None
        cls = self.registry.get(plugin_id)
        if record.imported and cls is not None:
            return cls
        with self._import_lock:
            # 等待锁期间可能刚完成一次重扫，锁内必须重新读取最新记录。
            return self._resolve_locked(plugin_id)

    def _resolve_locked(self, plugin_id: str) -> type[BaseNode] | None:
        record = self._usable(plugin_id)
        if record is None:
            return None
        cls = self.registry.get(plugin_id)
        if record.imported and cls is not None:
            return cls
        key = self._path_key(record.path)
        cached_error = self._import_failures.get(key)
        if cached_error is not None:
            self._quarantine(record, cached_error)
            return None
        try:
            self._prepare_plugin(record)
            cls = self._import_record(record)
        except BaseException as exc:  # 插件代码可能抛 SystemExit 等
            return self._import_error(plugin_id, record, key, exc)
        if cls is None:
            self._quarantine(record, "未找到可注册的节点类")
            return None
        self._class_cache[key] = cls
        log.info("已导入节点插件 %s（%s）", plugin_id, record.source)
        return cls

    def _import_error(
        self, plugin_id: str, record: PluginRecord, key: str, exc: BaseException
    ) -> None:
        if isinstance(exc, KeyboardInterrupt):
            raise exc
        error = _shorten(f"{type(exc).__name__}: {exc}")
        detail = "".join(traceback.format_exception_only(type(exc), exc)).strip()
        self._import_failures[key] = error
        self._quarantine(record, error)
        log.error("插件 %s 导入失败：%s", plugin_id, detail)
        return None

    def _quarantine(self, record: PluginRecord, error: str) -> None:
        """把插件移出可用节点库并记一条隔离日志（不删除任何文件）。"""
        record.error = error
        record.loaded = False
        record.quarantined = True
        if all(item is not record for item in self._failed):
            self._failed.append(record)
        self._log_quarantine(record)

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
        with self._scan_lock:
            record = self.records.get(plugin_id)
            if record is None:
                return {"ok": False, "error": f"未知插件：{plugin_id}"}
            path = record.path
            source = record.source
            key = self._path_key(path)
            self._evict_modules(path, record.module_name)
            self._class_cache.pop(key, None)
            self._import_failures.pop(key, None)
            unregister(plugin_id)
            entries, overrides = self._load_packages_config()
            entry = self._entry_for(path, entries)
            new_record = self._scan_plugin(path, source, entry, overrides)
            self.records.pop(plugin_id, None)
            self.records[new_record.id] = new_record
            if not new_record.enabled:
                return {"ok": False, "error": "插件已禁用", "id": plugin_id}
            if not new_record.loaded:
                return {
                    "ok": False,
                    "error": new_record.error or "插件加载失败",
                    "id": plugin_id,
                }
            cls = self.resolve(new_record.id)
            if cls is None:
                return {
                    "ok": False,
                    "error": new_record.error or "插件导入失败",
                    "id": plugin_id,
                }
            return {"ok": True, "id": new_record.id, "plugin": new_record.public()}

    def _evict_modules(self, path: Path, module_name: str) -> None:
        if module_name:
            for key in [
                key
                for key in sys.modules
                if key == module_name or key.startswith(module_name + ".")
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

    def _entry_for(self, path: Path, entries: list[PackageEntry]) -> PackageEntry | None:
        target = self._path_key(path)
        existing = [entry for entry in entries if entry.exists]
        for entry in existing:
            if self._path_key(entry.path) == target:
                return entry
        for entry in existing:
            try:
                Path(path).resolve().relative_to(entry.path.resolve())
            except (OSError, ValueError):
                continue
            return entry
        return None

    # ---- 三方比对与显式启停 ---------------------------------------
    def plugin_spec(self, plugin_id: str) -> dict[str, Any] | None:
        """返回第三方插件的执行描述（不导入模块）；内置/未知返回 None。

        执行器据此把第三方节点放进 Worker，而不是在主进程里 import 或运行。
        """
        record = self.records.get(str(plugin_id))
        if record is None or record.source == "builtin":
            return None
        if not record.loaded or not record.enabled or record.quarantined:
            return None
        manifest = record.manifest or {}
        entry, error = _entry_path(record.path, manifest)
        if entry is None:
            return None
        return {
            "id": record.id,
            "source": record.source,
            "path": str(record.path.resolve()),
            "entry": str(entry.relative_to(record.path.resolve())).replace("\\", "/"),
            "input_ports": manifest.get("input_ports") or [],
            "output_ports": manifest.get("output_ports") or [],
            "error": error,
        }

    def plugins_report(self) -> dict[str, Any]:
        """发现 / 配置启用 / 实际可加载 三方比对。"""
        with self._scan_lock:
            if not self._scanned:
                self._scan_locked()
            records = list(self.records.values())
            report: dict[str, Any] = {
                "discovered": [],
                "enabled": [],
                "loaded": [],
                "disabled": [],
                "missing": [dict(item) for item in self._missing],
                "quarantined": [],
                "builtin_count": sum(
                    1 for record in records if record.source == "builtin"
                ),
            }
            for record in records:
                item = self._report_item(record)
                report["discovered"].append(item)
                if not record.enabled:
                    report["disabled"].append(item)
                    continue
                report["enabled"].append(item)
                if record.quarantined or not record.loaded:
                    report["quarantined"].append(item)
                else:
                    report["loaded"].append(item)
            for key in (
                "discovered",
                "enabled",
                "loaded",
                "disabled",
                "quarantined",
            ):
                report[key].sort(key=lambda item: item["id"])
            return report

    @staticmethod
    def _report_item(record: PluginRecord) -> dict[str, Any]:
        return {
            "id": record.id,
            "name": _shorten(str(record.manifest.get("name") or record.id), 200),
            "path": str(record.path),
            "source": record.source,
            "enabled": record.enabled,
            "error": record.error,
            "loaded": record.loaded,
            "imported": record.imported,
            "quarantined": record.quarantined,
            "missing_dependencies": list(record.missing),
        }

    def set_enabled(self, plugin_id: str, enabled: bool) -> dict[str, Any]:
        """显式启停：校验 id 来自 discovered，原子写回 packages.json 后重扫。"""
        with self._scan_lock:
            if not is_valid_id(plugin_id):
                return {"ok": False, "status": 400, "error": "插件 id 不合法"}
            record = self.records.get(plugin_id)
            if record is None:
                return {"ok": False, "status": 404, "error": f"未发现插件：{plugin_id}"}
            if record.source == "builtin":
                if enabled:
                    return self._set_result(plugin_id, True)
                return {
                    "ok": False,
                    "status": 400,
                    "error": "内置节点始终启用，不能禁用",
                }
            error = self._write_enabled(record, enabled)
            if error:
                return {"ok": False, "status": 500, "error": error}
            self.scan_all()
            return self._set_result(plugin_id, enabled)

    def _set_result(self, plugin_id: str, enabled: bool) -> dict[str, Any]:
        return {
            "ok": True,
            "id": plugin_id,
            "enabled": enabled,
            "report": self.plugins_report(),
        }

    def _write_enabled(self, record: PluginRecord, enabled: bool) -> str:
        document = self._load_document_for_write()
        if document is None:
            return "packages.json 解析失败，未写入任何改动"
        doc, packages, overrides, was_list = document
        index = self._entry_index(packages, record.path)
        if index is not None:
            packages[index] = self._set_entry_enabled(packages[index], enabled)
            overrides.pop(record.id, None)
        else:
            overrides[record.id] = {"enabled": bool(enabled)}
        doc["packages"] = packages
        if overrides:
            doc["plugins"] = dict(sorted(overrides.items()))
        else:
            doc.pop("plugins", None)
        payload: Any = packages if was_list and not overrides else doc
        try:
            atomic_write_json(self._packages_path(), payload)
        except OSError as exc:
            return f"写入 packages.json 失败：{exc}"
        return ""

    def _load_document_for_write(
        self,
    ) -> tuple[dict[str, Any], list[Any], dict[str, bool], bool] | None:
        path = self._packages_path()
        if not path.is_file():
            return {"packages": []}, [], {}, False
        try:
            data = read_json(path)
        except (OSError, ValueError) as exc:
            log.warning("packages.json 读取失败，拒绝写入：%s", exc)
            return None
        if isinstance(data, list):
            return {"packages": list(data)}, list(data), {}, True
        if not isinstance(data, dict):
            return None
        raw_packages = data.get("packages")
        packages = list(raw_packages) if isinstance(raw_packages, list) else []
        doc = dict(data)
        doc["packages"] = packages
        return doc, packages, self._parse_overrides(data), False

    def _entry_index(self, packages: list[Any], plugin_path: Path) -> int | None:
        target = self._path_key(plugin_path)
        for index, item in enumerate(packages):
            candidate = self._entry_candidate(item)
            if candidate is None:
                continue
            _, raw_path = candidate
            try:
                resolved = raw_path if raw_path.is_absolute() else self.user_dir / raw_path
                resolved = resolved.resolve()
            except OSError:
                continue
            if self._path_key(resolved) == target:
                return index
        return None

    @staticmethod
    def _set_entry_enabled(item: Any, enabled: bool) -> Any:
        """单插件目录的条目可以直接写 enabled；字符串旧格式降级为对象。"""
        if isinstance(item, dict):
            updated = dict(item)
            updated["enabled"] = bool(enabled)
            return updated
        return {"path": item, "enabled": bool(enabled)}

    # ---- 隔离日志 -------------------------------------------------
    @property
    def plugins_log_path(self) -> Path:
        return self.user_dir.parent / "logs" / "plugins.log"

    def _log_quarantine(self, record: PluginRecord) -> None:
        self._log_event("quarantine", record)

    def _log_event(self, event: str, record: PluginRecord) -> None:
        marker = (event, record.id, record.error)
        with self._log_lock:
            if marker in self._logged_events:
                return
            line = self._event_line(event, record)
            self._logged_events.add(marker)
            try:
                self.plugins_log_path.parent.mkdir(parents=True, exist_ok=True)
                with open(
                    self.plugins_log_path, "a", encoding="utf-8", newline="\n"
                ) as handle:
                    handle.write(line + "\n")
            except OSError as exc:
                log.warning("写入插件日志失败：%s", exc)

    @staticmethod
    def _event_line(event: str, record: PluginRecord) -> str:
        payload = {
            "ts": now_iso(),
            "event": event,
            "id": _shorten(record.id, 64),
            "name": _shorten(
                str(record.manifest.get("name") or record.id), 120
            ),
            "path": _shorten(str(record.path), 500),
            "source": record.source,
            "error": _shorten(record.error or "", 1200),
        }
        line = json.dumps(payload, ensure_ascii=False)
        if len(line.encode("utf-8")) <= 4096:
            return line
        # 兜底：所有可变字段都压到最短，保证单行 <=4KB 且仍是完整 JSON。
        payload["name"] = _shorten(payload["name"], 40)
        payload["path"] = _shorten(payload["path"], 120)
        payload["error"] = _shorten(payload["error"], 200)
        return json.dumps(payload, ensure_ascii=False)

    def close(self) -> None:
        for key in [
            key for key in sys.modules if key.startswith("floworder_plugin_")
        ]:
            sys.modules.pop(key, None)
        self._class_cache.clear()
        self._import_failures.clear()
        self._logged_events.clear()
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
        with self._scan_lock:
            result = [
                record.describe()
                for record in self.records.values()
                if record.enabled and record.loaded and not record.quarantined
            ]
        result.sort(key=lambda item: (item.get("category", ""), item.get("name", "")))
        return result

    def count(self) -> int:
        with self._scan_lock:
            return sum(
                1
                for record in self.records.values()
                if record.enabled and record.loaded and not record.quarantined
            )

    def describe(self) -> list[dict[str, Any]]:
        with self._scan_lock:
            return [
                record.public() for _, record in sorted(self.records.items())
            ]

    def failures(self) -> list[dict[str, Any]]:
        with self._scan_lock:
            return [record.public() for record in self._failed]
