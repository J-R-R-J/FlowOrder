"""配置读写与元信息。"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException
from pydantic import ValidationError

from ..config import AppConfig, save_config
from ..context import AppContext


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["config"])

    @router.get("/api/config")
    def get_config() -> dict:
        return {
            "config": ctx.config.model_dump(),
            "config_path": str(ctx.paths.config_path),
        }

    @router.post("/api/config")
    def update_config(payload: dict = Body(...)) -> dict:
        try:
            candidate = AppConfig.model_validate(payload)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=f"配置校验失败：{exc}") from exc
        candidate.server.host = "127.0.0.1"
        try:
            save_config(ctx.paths, candidate)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"配置写入失败：{exc}") from exc
        # 存储清理策略可以立即生效；端口/窗口等仍需要重启。
        ctx.config.storage = candidate.storage
        return {
            "ok": True,
            "restart_required": True,
            "storage_applied": True,
            "config": candidate.model_dump(),
            "config_path": str(ctx.paths.config_path),
        }

    @router.get("/api/meta")
    def get_meta() -> dict:
        return ctx.meta()

    @router.get("/api/health")
    def health() -> dict:
        return {
            "ok": True,
            "app": "FlowOrder",
            "version": ctx.version,
            "ws_clients": ctx.manager.count,
            "runs": ctx.runs.count(),
        }

    return router
