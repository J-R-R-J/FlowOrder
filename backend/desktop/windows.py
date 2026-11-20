"""窗口枚举（只读）与聚焦计划。"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass

from .policy import DesktopDenied, DesktopPolicy

_MAX_TITLE = 512


@dataclass(frozen=True)
class WindowInfo:
    handle: int
    pid: int
    title: str
    rect: tuple[int, int, int, int]


def list_windows(limit: int = 200) -> list[WindowInfo]:
    if sys.platform != "win32":
        return []
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    items: list[WindowInfo] = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd, _lparam):
        if len(items) >= max(1, min(int(limit), 1000)):
            return False
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0 or length > _MAX_TITLE:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        title = buffer.value.strip()
        if not title:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        items.append(
            WindowInfo(
                handle=int(hwnd),
                pid=int(pid.value),
                title=title,
                rect=(rect.left, rect.top, rect.right, rect.bottom),
            )
        )
        return True

    callback = callback_type(visit)
    user32.EnumWindows(callback, 0)
    return items


def find_window(title: str, limit: int = 200) -> WindowInfo | None:
    lowered = str(title or "").lower()
    if not lowered:
        return None
    return next((item for item in list_windows(limit) if lowered in item.title.lower()), None)


def plan_focus(policy: DesktopPolicy, window: WindowInfo) -> dict[str, object]:
    policy.require("window_control")
    if not policy.title_allowed(window.title):
        raise DesktopDenied("窗口标题不在允许列表")
    if policy.dry_run:
        return {"action": "focus", "title": window.title, "pid": window.pid, "dry_run": True}
    raise DesktopDenied("阶段五真实窗口聚焦尚未启用（当前仅支持 dry-run）")
