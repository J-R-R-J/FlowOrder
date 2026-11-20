"""键鼠计划：只生成受限动作，真实注入尚未启用。"""

from __future__ import annotations

from typing import Any

from .policy import DesktopDenied, DesktopPolicy

_ALLOWED_KEYS = {
    "ctrl", "shift", "alt", "win", "enter", "tab", "esc", "space", "backspace",
    "delete", "insert", "home", "end", "pageup", "pagedown", "up", "down",
    "left", "right", "capslock", "numlock", "printscreen", "pause",
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
}
_ALLOWED_KEYS.update(chr(code) for code in range(ord("a"), ord("z") + 1))
_ALLOWED_KEYS.update(str(number) for number in range(10))
_BUTTONS = {"left", "right", "middle"}


def plan_text(policy: DesktopPolicy, text: str) -> dict[str, Any]:
    policy.require("input")
    if not isinstance(text, str) or not text:
        raise DesktopDenied("输入文本为空")
    if len(text) > policy.max_text_chars:
        raise DesktopDenied(f"输入文本超过 {policy.max_text_chars} 字符上限")
    return {"action": "text", "chars": len(text), "text": text}


def plan_keys(policy: DesktopPolicy, keys: list[str] | str) -> dict[str, Any]:
    policy.require("input")
    items = [keys] if isinstance(keys, str) else list(keys)
    if not items or len(items) > policy.max_actions:
        raise DesktopDenied("按键数量为空或过多")
    normalized: list[str] = []
    for item in items:
        key = str(item).strip().lower()
        if key not in _ALLOWED_KEYS:
            raise DesktopDenied(f"不允许的按键：{item}")
        normalized.append(key)
    return {"action": "keys", "keys": normalized}


def plan_mouse(
    policy: DesktopPolicy,
    *,
    x: int,
    y: int,
    button: str = "left",
    clicks: int = 1,
) -> dict[str, Any]:
    policy.require("input")
    if button not in _BUTTONS:
        raise DesktopDenied(f"不支持的鼠标键：{button}")
    if not (1 <= int(clicks) <= 3):
        raise DesktopDenied("点击次数必须在 1-3 之间")
    if not (0 <= int(x) <= policy.max_coordinate and 0 <= int(y) <= policy.max_coordinate):
        raise DesktopDenied("鼠标坐标越界")
    return {
        "action": "mouse",
        "x": int(x),
        "y": int(y),
        "button": button,
        "clicks": int(clicks),
    }


def execute_plan(policy: DesktopPolicy, plan: dict[str, Any]) -> dict[str, Any]:
    policy.require("input")
    if policy.dry_run:
        return {"dry_run": True, "plan": plan}
    raise DesktopDenied("阶段五真实键鼠注入尚未启用（当前仅支持 dry-run）")
