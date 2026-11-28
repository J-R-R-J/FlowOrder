"""安全服务：把权限矩阵、审批门禁、自动审批与豁免模式粘在一起。

豁免模式只存在于当前进程（不落盘、不写配置），切换权限等级或重启
即失效；后端的白名单/AST 校验与 60 秒上限始终生效。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .approval import ApprovalGate
from .auto_approve import AutoApprover, Review
from .permissions import (
    ApprovalMode,
    Decision,
    PermissionLevel,
    evaluate,
    parse_level,
    parse_mode,
    permission_payload,
)

BYPASS_MAX_SECONDS = 60.0


@dataclass(frozen=True)
class SecuritySettings:
    level: PermissionLevel = PermissionLevel.READ_ONLY
    mode: ApprovalMode = ApprovalMode.HUMAN
    allowed_dirs: tuple[Path, ...] = ()
    auto_provider: str = "deepseek"
    auto_model: str = "deepseek-chat"


@dataclass
class BypassState:
    active: bool = False
    reason: str = ""
    confirmed_at: float = 0.0
    command_full: str = ""
    scope: str = "session"

    def public(self) -> dict[str, Any]:
        return {
            "active": self.active,
            "reason": self.reason,
            "confirmed_at": self.confirmed_at,
            "command_full": self.command_full,
            "scope": self.scope,
        }


def _settings_from(config: Any, workspace_root: Path) -> SecuritySettings:
    try:
        level = parse_level(getattr(config, "permission_level", "read_only"))
    except ValueError:
        level = PermissionLevel.READ_ONLY
    try:
        mode = parse_mode(getattr(config, "approval_mode", "human"))
    except ValueError:
        mode = ApprovalMode.HUMAN
    roots: list[Path] = []
    for raw in getattr(config, "allowed_write_dirs", []) or []:
        text = str(raw or "").strip()
        if not text:
            continue
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = workspace_root / path
        roots.append(path.resolve())
    return SecuritySettings(
        level=level,
        mode=mode,
        allowed_dirs=tuple(roots),
        auto_provider=str(getattr(config, "auto_provider", "deepseek") or "deepseek"),
        auto_model=str(getattr(config, "auto_model", "deepseek-chat") or "deepseek-chat"),
    )


class SecurityService:
    def __init__(
        self,
        gate: ApprovalGate,
        *,
        config_provider: Callable[[], Any],
        workspace_root: Path,
        approver: AutoApprover | None = None,
    ) -> None:
        self.gate = gate
        self._config_provider = config_provider
        self._workspace_root = Path(workspace_root)
        self._approver = approver
        self._bypass = BypassState()
        self._lock = threading.RLock()

    # ---- 状态 -----------------------------------------------------
    def settings(self) -> SecuritySettings:
        return _settings_from(self._config_provider(), self._workspace_root)

    def state(self) -> dict[str, Any]:
        settings = self.settings()
        with self._lock:
            bypass = self._bypass.public()
        return {
            "permission_level": settings.level.value,
            "approval_mode": settings.mode.value,
            "allowed_write_dirs": [str(item) for item in settings.allowed_dirs],
            "workspace_root": str(self._workspace_root),
            "auto": {
                "provider": settings.auto_provider,
                "model": settings.auto_model,
                "max_tokens": 50_000,
                "max_cost_usd": 1.0,
            },
            "bypass": bypass,
            "limits": {"command_seconds": BYPASS_MAX_SECONDS},
            "matrix": permission_payload(settings.level, settings.mode),
        }

    # ---- 判定 -----------------------------------------------------
    def evaluate(
        self, tool: str, args: dict[str, Any], resolve: Callable[[str], Path] | None
    ) -> Decision:
        settings = self.settings()
        return evaluate(
            tool,
            args,
            level=settings.level,
            mode=settings.mode,
            allowed_dirs=settings.allowed_dirs,
            resolve=resolve,
        )

    def review(self, tool: str, args: dict[str, Any], decision: Decision) -> Review:
        settings = self.settings()
        if self._approver is None:
            return Review(False, "自动审批未初始化", refused=True)
        return self._approver.review(
            tool,
            args,
            reason=decision.reason,
            model=settings.auto_model,
        )

    # ---- 豁免 -----------------------------------------------------
    def bypass_active(self) -> bool:
        with self._lock:
            return self._bypass.active

    def activate_bypass(self, reason: str, command_full: str = "") -> BypassState:
        if self.settings().level is not PermissionLevel.FULL:
            raise ValueError("只有「完全权限」等级可以提供豁免模式")
        with self._lock:
            self._bypass = BypassState(
                active=True,
                reason=str(reason or "用户坚持完全权限")[:300],
                confirmed_at=time.time(),
                command_full=str(command_full)[:2000],
            )
            return self._bypass

    def clear_bypass(self) -> None:
        with self._lock:
            self._bypass = BypassState()

    def bypass_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._bypass.public()


__all__ = [
    "BYPASS_MAX_SECONDS",
    "BypassState",
    "SecurityService",
    "SecuritySettings",
]
