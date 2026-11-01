"""自动化触发器的状态与立即检查。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ..context import AppContext


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(tags=["automation"])

    @router.get("/api/automation")
    def automation_status() -> dict:
        if ctx.triggers is None:
            return {"enabled": False, "triggers": [], "error": "触发器服务未启动"}
        return ctx.triggers.public_state()

    @router.post("/api/automation/check")
    async def automation_check() -> dict:
        if ctx.triggers is None:
            raise HTTPException(status_code=503, detail="触发器服务未启动")
        await ctx.triggers.tick()
        return {"ok": True, **ctx.triggers.public_state()}

    return router
