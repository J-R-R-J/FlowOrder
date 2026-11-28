"""桌面自动化的全局急停开关（阶段五接口）。

真实键鼠注入尚未启用，但急停通道先固定下来：任何桌面能力在
``DesktopPolicy.require`` 之前都会检查本开关；触发后所有桌面计划/执行
立即拒绝，直到显式 reset。线程安全，进程内生效。

全局热键默认 ``Ctrl+Alt+Shift+F12``，可在配置里改；注册失败不影响
程序启动，只返回错误信息。
"""

from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes
from typing import Any

_lock = threading.Lock()
_active = False
_reason = ""

DEFAULT_HOTKEY = "ctrl+alt+shift+f12"
_MOD = {"alt": 0x0001, "ctrl": 0x0002, "control": 0x0002, "shift": 0x0004, "win": 0x0008}
_MOD_NOREPEAT = 0x4000
_WM_HOTKEY = 0x0312
_WM_QUIT = 0x0012
_HOTKEY_ID = 0x464F
_hotkey_thread: threading.Thread | None = None
_hotkey_tid = 0
_hotkey_combo = ""
_hotkey_error = ""


def is_active() -> bool:
    with _lock:
        return _active


def reason() -> str:
    with _lock:
        return _reason


def trigger(text: str = "") -> dict[str, Any]:
    global _active, _reason
    with _lock:
        _active = True
        _reason = str(text or "手动急停")[:200]
        return {"active": True, "reason": _reason}


def reset() -> dict[str, Any]:
    global _active, _reason
    with _lock:
        _active = False
        _reason = ""
        return {"active": False, "reason": ""}


def status() -> dict[str, Any]:
    with _lock:
        return {
            "active": _active,
            "reason": _reason,
            "hotkey": _hotkey_combo or DEFAULT_HOTKEY,
            "hotkey_registered": bool(_hotkey_thread and _hotkey_thread.is_alive()),
            "hotkey_error": _hotkey_error,
        }


def _virtual_key(key: str) -> int:
    text = key.strip().lower()
    if len(text) == 1 and text.isalnum():
        return ord(text.upper()) if text.isalpha() else ord(text)
    if text.startswith("f") and text[1:].isdigit():
        number = int(text[1:])
        if 1 <= number <= 24:
            return 0x70 + number - 1
    raise ValueError(f"不支持的按键：{key}")


def parse_hotkey(combo: str) -> tuple[int, int]:
    """把 ctrl+alt+shift+f12 解析成 (modifiers, virtual_key)。"""
    parts = [item.strip() for item in str(combo or "").split("+") if item.strip()]
    if not parts:
        raise ValueError("热键为空")
    modifiers = 0
    for part in parts[:-1]:
        code = _MOD.get(part.lower())
        if code is None:
            raise ValueError(f"不支持的修饰键：{part}")
        modifiers |= code
    if not modifiers:
        raise ValueError("热键至少需要一个修饰键")
    return modifiers | _MOD_NOREPEAT, _virtual_key(parts[-1])


def _is_estop_message(message: Any) -> bool:
    return message.message == _WM_HOTKEY and message.wParam == _HOTKEY_ID


def _pump_hotkeys(user32: Any) -> None:
    message = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
        if _is_estop_message(message):
            trigger("全局急停热键")


def _hotkey_loop(modifiers: int, key: int) -> None:
    global _hotkey_tid, _hotkey_error
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    _hotkey_tid = ctypes.windll.kernel32.GetCurrentThreadId()
    if not user32.RegisterHotKey(None, _HOTKEY_ID, modifiers, key):
        _hotkey_error = f"RegisterHotKey 失败（错误码 {ctypes.get_last_error()}）"
        return
    try:
        _pump_hotkeys(user32)
    finally:
        user32.UnregisterHotKey(None, _HOTKEY_ID)


def install_hotkey(combo: str = DEFAULT_HOTKEY) -> dict[str, Any]:
    """注册全局急停热键；失败时返回 ok=False 与原因，不影响主程序。"""
    global _hotkey_thread, _hotkey_combo, _hotkey_error
    if sys.platform != "win32":
        return {"ok": False, "error": "热键注册只在 Windows 上可用", "hotkey": combo}
    uninstall_hotkey()
    try:
        modifiers, key = parse_hotkey(combo)
    except ValueError as exc:
        _hotkey_error = str(exc)
        return {"ok": False, "error": str(exc), "hotkey": combo}
    _hotkey_error = ""
    _hotkey_combo = str(combo)
    thread = threading.Thread(
        target=_hotkey_loop,
        args=(modifiers, key),
        name="floworder-estop-hotkey",
        daemon=True,
    )
    _hotkey_thread = thread
    thread.start()
    thread.join(1.0)
    ok = thread.is_alive() and not _hotkey_error
    return {
        "ok": ok,
        "hotkey": str(combo),
        "error": _hotkey_error if not ok else "",
    }


def uninstall_hotkey() -> None:
    global _hotkey_thread, _hotkey_tid
    thread = _hotkey_thread
    if thread is None or not thread.is_alive():
        _hotkey_thread = None
        return
    if _hotkey_tid:
        ctypes.windll.user32.PostThreadMessageW(_hotkey_tid, _WM_QUIT, 0, 0)
    thread.join(1.0)
    _hotkey_thread = None
    _hotkey_tid = 0
