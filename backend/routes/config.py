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
        # 保存后的配置立即成为“下次启动配置”；当前监听端口仍以 active_port 为准。
        # 存储/网络/自动化/模型默认值可以热更新；端口与窗口只影响下次启动。
        ctx.config.storage = candidate.storage
        ctx.config.network = candidate.network
        ctx.config.agent = candidate.agent
        ctx.config.automation = candidate.automation
        ctx.config.security = candidate.security
        ctx.config.desktop = candidate.desktop
        ctx.config.server = candidate.server
        ctx.config.ui = candidate.ui
        ctx.config.dev_mode = candidate.dev_mode
        ctx.run_service.executor.config = candidate.executor
        ctx.run_service.config = candidate.executor
        return {
            "ok": True,
            "restart_required": True,
            "storage_applied": True,
            "applied": ["storage", "network", "agent", "automation", "security"],
            "restart_fields": ["server.port", "server.port_mode", "ui.width", "ui.height", "dev_mode"],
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
