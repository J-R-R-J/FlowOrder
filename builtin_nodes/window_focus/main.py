from __future__ import annotations

from typing import Any

from backend.desktop import DesktopPolicy, find_window, focus_window, plan_focus
from backend.node_base import BaseNode, PortSpec, register


def _split(value: Any) -> tuple[str, ...]:
    if isinstance(value, (list, tuple)):
        items = [str(item).strip() for item in value]
    else:
        items = [part.strip() for part in str(value or "").replace(";", ",").split(",")]
    return tuple(item for item in items if item)


@register
class WindowFocusNode(BaseNode):
    type_name = "window_focus"
    display_name = "窗口聚焦"
    description = "按标题与进程路径白名单聚焦当前会话窗口；默认只生成计划，真实执行只调用 SetForegroundWindow。"
    category = "工具"
    icon = "◎"
    input_ports = [PortSpec("input", "any", "触发")]
    output_ports = [
        PortSpec("window", "dict", "窗口"),
        PortSpec("plan", "dict", "执行计划"),
        PortSpec("status", "boolean", "是否成功"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "title": "窗口标题包含", "default": ""},
            "process": {
                "type": "string",
                "title": "允许的进程路径（逗号分隔）",
                "default": "",
                "description": "例如 notepad.exe 或 C:/Windows/System32/notepad.exe；留空则拒绝执行。",
            },
            "enabled": {"type": "boolean", "title": "显式启用（默认关闭）", "default": False},
            "dry_run": {"type": "boolean", "title": "只生成计划", "default": True},
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        title = str(self.params.get("title") or "").strip()
        if not title:
            raise ValueError("请填写窗口标题")
        window = find_window(title)
        if window is None:
            return {"window": {}, "plan": {}, "status": False}
        enabled = bool(self.params.get("enabled", False))
        dry_run = bool(self.params.get("dry_run", True))
        policy = DesktopPolicy(
            enabled=enabled,
            allow_window_control=enabled,
            dry_run=dry_run,
            allowed_titles=(title,),
            allowed_processes=_split(self.params.get("process")),
        )
        paths = (getattr(context, "services", {}) or {}).get("paths")
        if dry_run:
            plan = plan_focus(policy, window)
        else:
            plan = focus_window(policy, window, paths=paths)
        context.log("", f"窗口聚焦{'计划' if dry_run else '执行'}：{window.title}", "info")
        return {
            "window": {
                "title": window.title,
                "pid": window.pid,
                "handle": window.handle,
                "rect": list(window.rect),
                "session_id": window.session_id,
                "process_path": window.process_path,
            },
            "plan": plan,
            "status": True,
        }
