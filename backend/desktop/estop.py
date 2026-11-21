"""桌面自动化的全局急停开关（阶段五接口）。

真实键鼠注入尚未启用，但急停通道先固定下来：任何桌面能力在
``DesktopPolicy.require`` 之前都会检查本开关；触发后所有桌面计划/执行
立即拒绝，直到显式 reset。线程安全，进程内生效。
"""

from __future__ import annotations

import threading
from typing import Any

_lock = threading.Lock()
_active = False
_reason = ""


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
        return {"active": _active, "reason": _reason}
