"""窗口枚举（只读）、聚焦策略与真实 SetForegroundWindow。

安全边界：
- 只允许当前登录会话内的窗口；
- 标题与进程路径都必须命中白名单（白名单为空则拒绝，不再默认放行）；
- 默认 dry_run；只有显式关闭 dry_run 才调用 SetForegroundWindow；
- 这里绝不调用 SendInput/keybd_event/mouse_event。
"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

from .policy import DesktopDenied, DesktopPolicy

_MAX_TITLE = 512
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SW_RESTORE = 9


@dataclass(frozen=True)
class WindowInfo:
    handle: int
    pid: int
    title: str
    rect: tuple[int, int, int, int]
    session_id: int = 0
    process_path: str = ""


def _user32() -> Any:
    return ctypes.WinDLL("user32", use_last_error=True)


def _kernel32() -> Any:
    return ctypes.WinDLL("kernel32", use_last_error=True)


def _process_path(pid: int) -> str:
    handle = _kernel32().OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not _kernel32().QueryFullProcessImageNameW(
            handle, 0, buffer, ctypes.byref(size)
        ):
            return ""
        return buffer.value
    finally:
        _kernel32().CloseHandle(handle)


def session_of(pid: int) -> int:
    value = wintypes.DWORD()
    if not _kernel32().ProcessIdToSessionId(int(pid), ctypes.byref(value)):
        return -1
    return int(value.value)


def current_session() -> int:
    if sys.platform != "win32":
        return -1
    return session_of(os.getpid())


def list_windows(limit: int = 200) -> list[WindowInfo]:
    if sys.platform != "win32":
        return []
    user32 = _user32()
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
                session_id=session_of(int(pid.value)),
                process_path=_process_path(int(pid.value)),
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


def describe_window(window: WindowInfo) -> dict[str, Any]:
    return {
        "title": window.title,
        "pid": window.pid,
        "handle": window.handle,
        "rect": list(window.rect),
        "session_id": window.session_id,
        "process_path": window.process_path,
    }


def _check_target(policy: DesktopPolicy, window: WindowInfo) -> dict[str, Any]:
    """白名单与会话校验；通过后返回聚焦计划。"""
    policy.require("window_control")
    if not policy.title_allowed(window.title):
        raise DesktopDenied("窗口标题不在允许列表")
    process = window.process_path or _process_path(window.pid)
    if not policy.process_allowed(process):
        raise DesktopDenied(f"窗口进程不在允许列表：{process or window.pid}")
    session = window.session_id if window.session_id >= 0 else session_of(window.pid)
    if policy.current_session_only and session != current_session():
        raise DesktopDenied(f"只允许当前会话窗口（目标会话 {session}）")
    return {
        "action": "focus",
        "title": window.title,
        "pid": window.pid,
        "handle": window.handle,
        "process_path": process,
        "session_id": session,
    }


def plan_focus(policy: DesktopPolicy, window: WindowInfo) -> dict[str, Any]:
    plan = _check_target(policy, window)
    if policy.dry_run:
        return {**plan, "dry_run": True}
    return plan


def _prepare_foreground(user32: Any, handle: int) -> None:
    if not user32.IsWindowVisible(handle):
        raise DesktopDenied("目标窗口不可见")
    if user32.IsIconic(handle):
        user32.ShowWindow(handle, _SW_RESTORE)


def _audit_focus(paths: Any, window: WindowInfo, plan: dict[str, Any], ok: bool) -> None:
    from ..audit import record

    record(
        paths,
        "desktop.focus",
        action="focus",
        target=window.title[:200],
        outcome="ok" if ok else "failed",
        detail={
            "pid": window.pid,
            "handle": window.handle,
            "process_path": plan["process_path"],
            "session_id": plan["session_id"],
            "dry_run": False,
        },
    )


def focus_window(
    policy: DesktopPolicy,
    window: WindowInfo,
    *,
    paths: Any = None,
) -> dict[str, Any]:
    """真实聚焦：只调用 SetForegroundWindow（必要时先 ShowWindow 还原）。"""
    plan = _check_target(policy, window)
    if policy.dry_run:
        return {**plan, "executed": False, "dry_run": True}
    if sys.platform != "win32":
        raise DesktopDenied("窗口聚焦只在 Windows 上可用")
    user32 = _user32()
    _prepare_foreground(user32, window.handle)
    ok = bool(user32.SetForegroundWindow(window.handle))
    if paths is not None:
        _audit_focus(paths, window, plan, ok)
    if not ok:
        raise DesktopDenied("系统拒绝 SetForegroundWindow（前台窗口锁定）")
    return {**plan, "executed": True, "dry_run": False}


__all__ = [
    "WindowInfo",
    "current_session",
    "describe_window",
    "find_window",
    "focus_window",
    "list_windows",
    "plan_focus",
    "session_of",
]
