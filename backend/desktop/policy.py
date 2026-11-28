"""桌面自动化策略：默认只读、默认 dry-run。"""

from __future__ import annotations

from dataclasses import dataclass

from .estop import is_active, reason


class DesktopDenied(RuntimeError):
    """桌面操作被策略拒绝。"""


@dataclass(frozen=True)
class DesktopPolicy:
    enabled: bool = False
    allow_input: bool = False
    allow_window_control: bool = False
    allow_capture: bool = False
    dry_run: bool = True
    allowed_titles: tuple[str, ...] = ()
    allowed_processes: tuple[str, ...] = ()
    current_session_only: bool = True
    max_text_chars: int = 2000
    max_actions: int = 20
    max_coordinate: int = 10000

    def require(self, capability: str) -> None:
        if is_active():
            raise DesktopDenied(f"紧急停止已触发：{reason()}")
        if not self.enabled:
            raise DesktopDenied("桌面自动化未启用（阶段五默认关闭）")
        flags = {
            "input": self.allow_input,
            "window_control": self.allow_window_control,
            "capture": self.allow_capture,
        }
        if capability not in flags:
            raise DesktopDenied(f"未知桌面能力：{capability}")
        if not flags[capability]:
            raise DesktopDenied(f"桌面能力未授权：{capability}")

    def title_allowed(self, title: str) -> bool:
        if not self.allowed_titles:
            return True
        lowered = str(title).lower()
        return any(item.lower() in lowered for item in self.allowed_titles)

    def process_allowed(self, path: str) -> bool:
        if not self.allowed_processes:
            return False
        text = str(path or "").replace("/", "\\").lower()
        if not text:
            return False
        return any(
            text == str(item).replace("/", "\\").lower()
            or text.endswith("\\" + str(item).replace("/", "\\").lower())
            for item in self.allowed_processes
            if str(item).strip()
        )
