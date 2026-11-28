"""阶段五：桌面自动化沙箱（只读枚举 + 默认 dry-run 的计划接口）。

真实键鼠注入、窗口控制和截屏默认全部关闭；这里先固定策略、计划格式与
可读的窗口枚举，后续节点只能通过同一套策略调用，不允许直接碰 ctypes。
"""

from . import estop
from .inputs import plan_keys, plan_mouse, plan_text, execute_plan
from .policy import DesktopDenied, DesktopPolicy
from .screens import plan_capture
from .windows import (
    WindowInfo,
    describe_window,
    find_window,
    focus_window,
    list_windows,
    plan_focus,
)

__all__ = [
    "DesktopDenied",
    "DesktopPolicy",
    "estop",
    "WindowInfo",
    "describe_window",
    "execute_plan",
    "find_window",
    "focus_window",
    "list_windows",
    "plan_capture",
    "plan_focus",
    "plan_keys",
    "plan_mouse",
    "plan_text",
]
