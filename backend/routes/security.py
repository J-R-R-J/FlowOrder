"""安全设置接口：权限矩阵、审批方式与豁免模式。

豁免模式只影响当前进程：不写配置、不持久化，切换权限等级或重启即
失效。所有高危动作仍由 ``ToolRuntime`` 做白名单与 60 秒上限兜底。
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..config import SecurityConfig, save_config
from ..context import AppContext


class SettingsPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    permission_level: Literal["read_only", "scoped_write", "full"] | None = None
    approval_mode: Literal["human", "auto_ai"] | None = None
    allowed_write_dirs: list[str] | None = Field(default=None, max_length=32)


class BypassPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    reason: str = Field(default="用户坚持完全权限", max_length=300)
    command_full: str = Field(default="", max_length=2000)
    confirm: bool = False


def _service(ctx: AppContext):
    service = ctx.security
    if service is None:
        raise HTTPException(status_code=503, detail="安全服务未初始化")
    return service


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["security"])

    @router.get("/api/security")
    def get_security() -> dict:
        return _service(ctx).state()

    @router.post("/api/security/settings")
    def update_settings(payload: SettingsPayload = Body(...)) -> dict:
        current = ctx.config.security.model_dump()
        candidate = SecurityConfig.model_validate(
            {
                **current,
                **payload.model_dump(exclude_none=True),
            }
        )
        ctx.config.security = candidate
        try:
            save_config(ctx.paths, ctx.config)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"配置写入失败：{exc}") from exc
        if candidate.permission_level != "full":
            _service(ctx).clear_bypass()
        return {"ok": True, "state": _service(ctx).state()}

    @router.post("/api/security/bypass")
    def activate_bypass(payload: BypassPayload = Body(...)) -> dict:
        if not payload.confirm:
            raise HTTPException(
                status_code=400,
                detail="豁免模式会跳过人工审批，必须二次确认（confirm=true）",
            )
        service = _service(ctx)
        try:
            service.activate_bypass(payload.reason, payload.command_full)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "state": service.state()}

    @router.delete("/api/security/bypass")
    def clear_bypass() -> dict:
        service = _service(ctx)
        service.clear_bypass()
        return {"ok": True, "state": service.state()}

    return router
