"""DevSidecar 系统代理层：WinINET（HKCU 注册表）代理设置与环境变量代理。

对齐的 Node 源码（只读参考 ``提示词/ds-core-.../``）：

- ``core/src/shell/scripts/set-system-proxy/index.js``：Windows 上写
  ``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings`` 的
  ``ProxyEnable`` / ``ProxyServer``（格式 ``ip:port``）/ ``ProxyOverride``（``;`` 分隔）；
  关闭时只把 ``ProxyEnable`` 置 0；环境变量 ``HTTPS_PROXY`` / ``HTTP_PROXY`` 可选；
  写完后通过 ``wininet`` 的 ``InternetSetOption(REFRESH / SETTINGS_CHANGED)`` 通知系统；
- ``.../set-system-proxy/refresh-internet.js``：``InternetSetOption(0, 39, 0, 0)`` +
  ``InternetSetOption(0, 37, 0, 0)`` 的 P/Invoke 版本；
- 备份/恢复：上游用 ``proxy-env-backup.json`` 记录原环境变量，这里把「快照」交给调用方
  （:class:`backend.devsidecar.service.DevSidecarService`）保存并在关闭时恢复。

设计约定：

- 注册表读写藏在可注入的 ``backend`` 后面（``get/set/delete(name)`` 三个字符串操作 +
  ``available`` 属性）；测试注入假 backend，因此**不会碰真实系统代理**；
- 非 Windows 或缺少 ``winreg`` 时默认 backend 是空实现：所有操作返回 False、不抛异常；
- 环境变量函数接收 ``environ`` 映射（默认 :data:`os.environ`），测试传 dict 即可，
  不污染测试进程环境。
"""

from __future__ import annotations

import os
import sys
from typing import Mapping, Sequence

__all__ = [
    "ENV_KEYS",
    "SETTINGS_KEY",
    "VALUE_NAMES",
    "SystemProxy",
    "default_backend",
    "refresh_wininet",
]

#: WinINET 代理设置所在的 HKCU 注册表路径
SETTINGS_KEY = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"

#: 需要快照/恢复的 WinINET 值
VALUE_NAMES: tuple[str, str, str, str] = (
    "ProxyEnable",
    "ProxyServer",
    "ProxyOverride",
    "AutoConfigURL",
)

#: 需要快照/恢复的环境变量
ENV_KEYS: tuple[str, str, str] = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY")

#: 需要以 REG_DWORD 写入的值（其余按 REG_SZ 字符串写）
_DWORD_VALUES = frozenset({"ProxyEnable"})

INTERNET_OPTION_REFRESH = 37
INTERNET_OPTION_SETTINGS_CHANGED = 39


def refresh_wininet() -> bool:
    """通知 WinINET 设置已变化；非 Windows 或调用失败返回 False。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        wininet = ctypes.windll.wininet
        wininet.InternetSetOptionW(0, INTERNET_OPTION_SETTINGS_CHANGED, 0, 0)
        wininet.InternetSetOptionW(0, INTERNET_OPTION_REFRESH, 0, 0)
    except (AttributeError, OSError):
        return False
    return True


def _import_winreg() -> object | None:
    """Windows 专用模块；非 Windows 上 ImportError 时返回 None。"""
    try:
        import winreg
    except ImportError:
        return None
    return winreg


class _NullBackend:
    """非 Windows / 无注册表权限时的空实现：全部 no-op。"""

    available = False

    def get(self, name: str) -> str | None:
        return None

    def set(self, name: str, value: str) -> bool:  # noqa: ARG002 - 接口占位
        return False

    def delete(self, name: str) -> bool:  # noqa: ARG002 - 接口占位
        return False


class _RegistryBackend:
    """真实 WinINET 读写：只操作 HKCU，不需要管理员权限。

    ``registry`` 是 ``winreg`` 模块（或其同形测试替身）；``available`` 恒为 True，
    具体操作失败时返回 False/None，由调用方决定降级行为。
    """

    available = True

    def __init__(self, registry: object, key: str = SETTINGS_KEY) -> None:
        self._registry = registry
        self.key = key

    def _open(self, access: int):
        registry = self._registry
        return registry.OpenKey(registry.HKEY_CURRENT_USER, self.key, 0, access)

    def get(self, name: str) -> str | None:
        registry = self._registry
        try:
            with self._open(registry.KEY_READ) as handle:
                value, _kind = registry.QueryValueEx(handle, name)
        except OSError:
            return None
        return str(value)

    def set(self, name: str, value: str) -> bool:
        registry = self._registry
        try:
            if name in _DWORD_VALUES:
                with self._open(registry.KEY_WRITE) as handle:
                    registry.SetValueEx(handle, name, 0, registry.REG_DWORD, int(value))
            else:
                with self._open(registry.KEY_WRITE) as handle:
                    registry.SetValueEx(handle, name, 0, registry.REG_SZ, str(value))
        except (OSError, ValueError):
            return False
        return True

    def delete(self, name: str) -> bool:
        registry = self._registry
        try:
            with self._open(registry.KEY_WRITE) as handle:
                registry.DeleteValue(handle, name)
        except OSError:
            return False
        return True


def default_backend(platform: str | None = None) -> object:
    """按平台选择 backend：Windows + winreg 可用时读写 HKCU，否则空实现。"""
    target = sys.platform if platform is None else platform
    if target != "win32":
        return _NullBackend()
    registry = _import_winreg()
    if registry is None:
        return _NullBackend()
    return _RegistryBackend(registry)


def _valid_port(port: object) -> bool:
    """端口必须是 1-65535 的整数。"""
    try:
        value = int(port)
    except (TypeError, ValueError):
        return False
    return 1 <= value <= 65535


class SystemProxy:
    """系统代理开关：可注入 backend / 刷新函数 / 环境变量映射，便于离线测试。"""

    def __init__(
        self,
        *,
        backend: object | None = None,
        refresher: object | None = None,
        environ: Mapping[str, str] | None = None,
        platform: str | None = None,
    ) -> None:
        self._backend = backend if backend is not None else default_backend(platform)
        refresh = refresher if refresher is not None else refresh_wininet
        self._refresher = refresh
        self._environ = environ

    @property
    def available(self) -> bool:
        """真实系统代理能力是否可用（测试替身默认视为可用）。"""
        return bool(getattr(self._backend, "available", True))

    @property
    def enabled(self) -> bool:
        """当前是否启用了手工代理（``ProxyEnable`` 非 0）。"""
        value = self._read("ProxyEnable")
        return value is not None and value.strip() not in {"", "0", "false", "False"}

    # ---- 注册表快照/写入 ----

    def snapshot(self) -> dict[str, str | None]:
        """记录当前四个值的原始字符串（None 表示该值不存在）。"""
        return {name: self._read(name) for name in VALUE_NAMES}

    def _read(self, name: str) -> str | None:
        try:
            value = self._backend.get(name)
        except OSError:
            return None
        return None if value is None else str(value)

    def _write(self, name: str, value: str) -> bool:
        try:
            return bool(self._backend.set(name, str(value)))
        except OSError:
            return False

    def _delete(self, name: str) -> bool:
        try:
            return bool(self._backend.delete(name))
        except OSError:
            return False

    def _refresh(self) -> None:
        """刷新 WinINET；失败不影响注册表里已经写入的值。"""
        try:
            self._refresher()
        except (OSError, RuntimeError):
            return

    def enable(self, host: str, port: int, bypass: Sequence[str] = ()) -> bool:
        """把系统代理指向 ``host:port``，并把 bypass 写入 ``ProxyOverride``。"""
        if not self.available or not host or not _valid_port(port):
            return False
        server = f"{str(host).strip()}:{int(port)}"
        self._write("ProxyServer", server)
        self._write("ProxyEnable", "1")
        self._write("ProxyOverride", ";".join(str(item) for item in bypass if item))
        self._delete("AutoConfigURL")
        self._refresh()
        return self.enabled

    def disable(self) -> bool:
        """关闭手工代理并清掉本模块写入的值（AutoConfigURL 不在 disable 时恢复）。"""
        if not self.available:
            return False
        self._write("ProxyEnable", "0")
        self._delete("ProxyServer")
        self._delete("ProxyOverride")
        self._delete("AutoConfigURL")
        self._refresh()
        return not self.enabled

    def restore(self, snapshot: Mapping[str, str | None]) -> bool:
        """把快照里的值写回（None 表示删除该值）。"""
        if not self.available:
            return False
        for name, value in snapshot.items():
            if value is None:
                self._delete(name)
            else:
                self._write(name, str(value))
        self._refresh()
        return True

    # ---- 环境变量代理 ----

    def _env(self) -> Mapping[str, str]:
        return self._environ if self._environ is not None else os.environ

    def env_snapshot(self) -> dict[str, str | None]:
        """记录 HTTP_PROXY / HTTPS_PROXY / NO_PROXY 的原始值。"""
        env = self._env()
        return {key: env.get(key) for key in ENV_KEYS}

    def env_apply(self, proxy_url: str, *, bypass: Sequence[str] = ()) -> bool:
        """把 HTTP(S)_PROXY 指向 ``proxy_url``；给了 bypass 时同时写 NO_PROXY。"""
        if not proxy_url:
            return False
        env = self._env()
        env["HTTP_PROXY"] = proxy_url
        env["HTTPS_PROXY"] = proxy_url
        if bypass:
            env["NO_PROXY"] = ",".join(str(item) for item in bypass if item)
        return True

    def env_restore(self, snapshot: Mapping[str, str | None]) -> bool:
        """按快照恢复环境变量（None 表示删除）。"""
        env = self._env()
        for key, value in snapshot.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        return True
