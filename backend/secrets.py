"""本地密钥库：Windows DPAPI 加密，进程内注入了环境变量。

设计约束：

- **绝不**把 API Key 写入 ``config.json``、模板或日志；
- 默认用 Windows DPAPI（当前用户作用域）加密保存到 ``secrets.bin``；
- 同时把密钥注入当前进程的环境变量，节点与第三方库可按环境变量读取；
- 接口只返回“是否已配置”和掩码，不返回明文；
- 非 Windows 平台没有等同的系统密钥保护时，拒绝落盘，改用外部环境变量。
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import sys
import threading
from ctypes import wintypes
from pathlib import Path
from typing import Any

log = logging.getLogger("floworder.secrets")

VAULT_NAME = "secrets.bin"
MAX_SECRET_LEN = 8192
_MASK = "••••••••"


class SecretError(RuntimeError):
    """密钥保存/读取失败。"""


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _blob(data: bytes) -> _DataBlob:
    buffer = ctypes.create_string_buffer(data, len(data))
    return _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))


def _dpapi_available() -> bool:
    return sys.platform == "win32"


def _protect(data: bytes) -> bytes:
    if not _dpapi_available():
        raise SecretError("当前平台没有可用的系统密钥保护，请改用环境变量")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    input_blob = _blob(data)
    output_blob = _DataBlob()
    flags = 0x1  # CRYPTPROTECT_UI_FORBIDDEN
    if not crypt32.CryptProtectData(
        ctypes.byref(input_blob),
        "FlowOrder secret",
        None,
        None,
        None,
        flags,
        ctypes.byref(output_blob),
    ):
        raise SecretError(f"DPAPI 加密失败：{ctypes.GetLastError()}")
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        kernel32.LocalFree(output_blob.pbData)


def _unprotect(data: bytes) -> bytes:
    if not _dpapi_available():
        raise SecretError("当前平台没有可用的系统密钥保护，请改用环境变量")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    input_blob = _blob(data)
    output_blob = _DataBlob()
    flags = 0x1
    if not crypt32.CryptUnprotectData(
        ctypes.byref(input_blob),
        None,
        None,
        None,
        None,
        flags,
        ctypes.byref(output_blob),
    ):
        raise SecretError(f"DPAPI 解密失败：{ctypes.GetLastError()}")
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        kernel32.LocalFree(output_blob.pbData)


class SecretStore:
    """加密密钥库；名称到明文的映射只在内存中短暂存在。"""

    def __init__(self, root: Path) -> None:
        self.path = Path(root) / VAULT_NAME
        self._lock = threading.RLock()
        self._cache: dict[str, str] = {}
        self._load()

    # ---- 文件 -----------------------------------------------------
    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = self.path.read_bytes()
            if not raw:
                return
            decrypted = _unprotect(raw)
            data = json.loads(decrypted.decode("utf-8"))
            if isinstance(data, dict):
                self._cache = {
                    str(key): str(value)
                    for key, value in data.items()
                    if isinstance(value, str) and value
                }
        except (OSError, ValueError, SecretError) as exc:
            log.warning("密钥库读取失败，已忽略：%s", exc)
            self._cache = {}

    def _save(self) -> None:
        if not self._cache:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass
            return
        payload = json.dumps(self._cache, ensure_ascii=False).encode("utf-8")
        encrypted = _protect(payload)
        temp = self.path.with_suffix(".tmp")
        try:
            temp.write_bytes(encrypted)
            os.replace(temp, self.path)
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def load_into_env(self, mapping: dict[str, tuple[str, ...]]) -> None:
        """把已配置的密钥注入进程环境变量；外部环境变量优先。"""
        with self._lock:
            for name, env_names in mapping.items():
                value = self._cache.get(name)
                if not value:
                    continue
                for env_name in env_names:
                    if not os.environ.get(env_name):
                        os.environ[env_name] = value

    # ---- 读写 -----------------------------------------------------
    def get(self, name: str) -> str:
        with self._lock:
            return self._cache.get(name, "")

    def has(self, name: str) -> bool:
        with self._lock:
            return bool(self._cache.get(name))

    def set(self, name: str, value: str, env_names: tuple[str, ...] = ()) -> str:
        value = (value or "").strip()
        if not value:
            raise SecretError("密钥不能为空")
        if len(value) > MAX_SECRET_LEN:
            raise SecretError(f"密钥长度超过 {MAX_SECRET_LEN} 字符")
        if any(ch in value for ch in "\r\n\t\0"):
            raise SecretError("密钥不能包含换行或控制字符")
        with self._lock:
            self._cache[name] = value
            try:
                self._save()
            except SecretError:
                self._cache.pop(name, None)
                raise
            for env_name in env_names:
                os.environ[env_name] = value
        return _MASK

    def delete(self, name: str, env_names: tuple[str, ...] = ()) -> None:
        with self._lock:
            old = self._cache.pop(name, None)
            self._save()
            for env_name in env_names:
                if old and os.environ.get(env_name) == old:
                    os.environ.pop(env_name, None)


def masked(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return _MASK
    return f"{value[:3]}{_MASK}{value[-4:]}"


def public_secret_state(store: SecretStore, name: str, env_names: tuple[str, ...]) -> dict[str, Any]:
    env_hit = next((env for env in env_names if os.environ.get(env)), "")
    vault = store.get(name)
    value = os.environ.get(env_hit) if env_hit else vault
    return {
        "configured": bool(value),
        "masked": masked(value or ""),
        "source": "env" if env_hit else ("vault" if vault else "none"),
        "env_name": env_hit or (env_names[0] if env_names else ""),
    }
