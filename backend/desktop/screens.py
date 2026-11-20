"""截屏计划：默认关闭，真实截图尚未启用。"""

from __future__ import annotations

from .policy import DesktopDenied, DesktopPolicy


def plan_capture(policy: DesktopPolicy) -> dict[str, object]:
    policy.require("capture")
    if policy.dry_run:
        return {"action": "screenshot", "dry_run": True}
    raise DesktopDenied("阶段五真实截屏尚未启用（当前仅支持 dry-run）")
