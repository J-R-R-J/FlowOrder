"""独立安全模式接口：与主程序互斥的维护动作。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..context import AppContext
from ..safe_mode import SafeModeError


class PortRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    port: int = Field(ge=1, le=65535)


class ConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    confirm: bool = False


class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    url: str = Field(min_length=8, max_length=2048)
    sha256: str = Field(default="", max_length=128)


class RestartRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    args: list[str] = Field(default_factory=list, max_length=32)


def _service(ctx: AppContext):
    service = ctx.safe_mode
    if service is None:
        raise HTTPException(status_code=503, detail="当前不是安全模式")
    return service


def _run(action, *args, **kwargs) -> dict[str, Any]:
    try:
        return action(*args, **kwargs)
    except SafeModeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["safe-mode"])

    @router.get("/api/safe-mode/status")
    def status() -> dict:
        return {"ok": True, **_service(ctx).status()}

    @router.post("/api/safe-mode/port")
    def change_port(payload: PortRequest = Body(...)) -> dict:
        return _run(_service(ctx).change_port, payload.port)

    @router.post("/api/safe-mode/plugins/disable")
    def disable_plugins() -> dict:
        return _run(_service(ctx).disable_plugins, ctx.loader)

    @router.post("/api/safe-mode/cache/clear")
    def clear_cache(payload: ConfirmRequest = Body(...)) -> dict:
        return _run(_service(ctx).clear_cache, confirm=payload.confirm)

    @router.post("/api/safe-mode/update/check")
    def check_update() -> dict:
        return _run(_service(ctx).check_update)

    @router.post("/api/safe-mode/update/download")
    def download_update(payload: DownloadRequest = Body(...)) -> dict:
        return _run(
            _service(ctx).download_update, payload.url, expected_sha256=payload.sha256
        )

    @router.post("/api/safe-mode/restart")
    def restart(payload: RestartRequest = Body(...)) -> dict:
        return _run(_service(ctx).restart, payload.args)

    @router.post("/api/safe-mode/exit")
    def exit_safe_mode() -> dict:
        return _run(_service(ctx).exit)

    return router
